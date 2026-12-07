"""Mapbox Geocoding v6 for the CRM's city and country fields."""
import hashlib
import json
import re
from collections import defaultdict
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import Customer, GeocodeCache
from app.services.country_language_map import get_language_info


class MapboxError(Exception):
    """An upstream failure with a message safe to show to the user."""

    def __init__(self, message, status_code=502, soft_rate_limit=False):
        super().__init__(message)
        self.status_code = status_code
        # softRateLimit + 429 means the account is not entitled to the requested
        # product (e.g. permanent geocoding); retrying without it still works.
        self.soft_rate_limit = soft_rate_limit


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request(path, token, params=None, body=None):
    # Keep the access token out of client HTTP logs and do not forward it on redirects.
    query = urlencode({**(params or {}), "access_token": token})
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = Request(f"https://api.mapbox.com{path}?{query}", data=data,
                      headers={"Content-Type": "application/json"} if data is not None else {})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=8) as response:
            return response.read(), response.headers
    except HTTPError as exc:
        code = exc.code
        try:
            error_body = exc.read() or b""
        except Exception:
            error_body = b""
        finally:
            exc.close()
        if code == 401:
            raise MapboxError("Mapbox Token 无效，请在 AI 设置中检查。") from None
        if code == 403:
            raise MapboxError("Mapbox 拒绝请求，请检查 Token 的 URL 限制、账户账单及永久地理编码权限。") from None
        if code == 429:
            raise MapboxError("Mapbox 请求达到限额，请稍后重试。", 429,
                              soft_rate_limit=b"softRateLimit" in error_body) from None
        raise MapboxError(f"Mapbox 请求失败（HTTP {code}）。") from None
    except (URLError, OSError):
        raise MapboxError("无法连接 Mapbox 或请求超时，请检查服务器网络后重试。") from None


def _geocode_request(path, token, params, body=None):
    raw, _ = _request(f"/search/geocode/v6/{path}", token, params, body)
    try:
        result = json.loads(raw)
        if isinstance(result, dict):
            return result
    except ValueError:
        pass
    raise MapboxError("Mapbox 地理编码响应格式异常。")


def mapbox_tile(token, theme, zoom, x, y):
    style = {"light": "light-v11", "dark": "dark-v11"}[theme]
    content, headers = _request(f"/styles/v1/mapbox/{style}/tiles/512/{zoom}/{x}/{y}.png", token)
    if headers.get_content_type() != "image/png":
        raise MapboxError("Mapbox 底图响应格式异常。")
    return content


def _location(city, country):
    city = " ".join((city or "").split())
    country = " ".join((country or "").split())
    query = ", ".join(filter(None, (city, country)))
    if not query or ";" in query or len(query) > 256 or len(re.findall(r"\w+", query)) > 20:
        return None

    params = {"q": query, "types": "place,locality" if city else "country",
              "autocomplete": False, "limit": 1}
    country_info = get_language_info(country, exact=True)
    country_code = country_info["gl"] if country_info else ""
    if country_code:
        params["country"] = country_code
        if country_code == "jp":
            params["language"] = "ja"
    cache_input = json.dumps([city.casefold(), country.casefold(), params], sort_keys=True)
    # Case differences in the same imported place should share a lookup.
    key = hashlib.sha256(cache_input.casefold().encode("utf-8")).hexdigest()
    return f"mapbox:v6:{key}", params


def _coordinates(payload, params):
    try:
        features = payload["features"]
        if not isinstance(features, list):
            raise TypeError
        if not features:
            return None
        feature = features[0]
        props = feature["properties"]
        if props["feature_type"] not in params["types"].split(","):
            return None
        country_code = (props.get("context") or {}).get("country", {}).get("country_code")
        if params.get("country") and country_code and country_code.lower() != params["country"]:
            return None
        geometry = feature["geometry"]
        lng, lat = geometry["coordinates"]
        if geometry["type"] != "Point" or any(type(n) not in (int, float) for n in (lat, lng)):
            raise ValueError
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            raise ValueError
        return lat, lng
    except (AttributeError, KeyError, TypeError, ValueError):
        raise MapboxError("Mapbox 地理编码响应格式异常。") from None


# Permanent geocoding is a separately entitled Mapbox product: accounts without
# it answer 429 with "softRateLimit". In that case the same queries are served
# in temporary mode instead of failing the whole batch.
_permanent_mode = True


def _call_geocode(request_fn, params, validate=None):
    """Run request_fn(params) in permanent mode, degrading to temporary mode
    when the account is not entitled to permanent geocoding.

    ``validate`` may raise MapboxError(soft_rate_limit=True) when a 200 response
    still reports a per-query entitlement error (batch endpoint).

    Returns (payload, permanent_mode_used).
    """
    global _permanent_mode
    if _permanent_mode:
        try:
            payload = request_fn({**params, "permanent": "true"})
            if validate is not None:
                validate(payload)
            return payload, True
        except MapboxError as exc:
            if not exc.soft_rate_limit:
                raise
            _permanent_mode = False
    payload = request_fn(params)
    if validate is not None:
        validate(payload)
    return payload, False


def _reject_entitlement_errors(payload):
    """Batch replies use HTTP 200 with per-query error objects for 429s."""
    responses = payload.get("batch") if isinstance(payload, dict) else None
    if not isinstance(responses, list):
        return
    for response in responses:
        if (isinstance(response, dict)
                and response.get("error_code") == "RATE_LIMIT_EXCEEDED"
                and response.get("softRateLimit")):
            raise MapboxError("Mapbox 请求达到限额，请稍后重试。", 429, soft_rate_limit=True)


def _forward(token, params):
    payload, permanent = _call_geocode(lambda p: _geocode_request("forward", token, p), params)
    return _coordinates(payload, params), permanent


def test_mapbox_connection(token):
    # Check the same mode that the CRM uses; no test coordinate is stored.
    _, params = _location("Berlin", "Germany")
    coordinates, permanent = _forward(token, params)
    if not coordinates:
        raise MapboxError("Mapbox 连接测试未返回柏林坐标。")
    mapbox_tile(token, "light", 0, 0, 0)
    return permanent


def _cache_result(db, key, coordinates):
    try:
        with db.begin_nested():
            db.add(GeocodeCache(query_key=key, latitude=coordinates[0], longitude=coordinates[1]))
            db.flush()
    except IntegrityError:
        if db.query(GeocodeCache.id).filter_by(query_key=key).first() is None:
            raise


def _apply(customer, coordinates):
    if coordinates is not None:
        customer.latitude, customer.longitude = coordinates
        customer.geocode_status = "done"
    else:
        customer.latitude = customer.longitude = None
        customer.geocode_status = "failed"


def geocode_customer(db: Session, customer: Customer, token: str) -> bool:
    if customer.geocode_status == "done" and customer.latitude is not None and customer.longitude is not None:
        return False

    location = _location(customer.city, customer.country)
    if location is None:
        _apply(customer, None)
        db.commit()
        return False

    key, params = location
    cached = db.query(GeocodeCache.latitude, GeocodeCache.longitude).filter_by(query_key=key).first()
    if cached is None:
        db.rollback()
        coordinates, permanent = _forward(token, params)
        db.refresh(customer)
        current = _location(customer.city, customer.country)
        if current is None or current[0] != key:
            raise MapboxError("客户地点已修改，请重新执行地理编码。", 409)
        if coordinates is not None and permanent:
            _cache_result(db, key, coordinates)
    else:
        coordinates = cached
    _apply(customer, coordinates)
    db.commit()
    return coordinates is not None


def batch_geocode(db: Session, token: str) -> dict:
    rows = db.query(Customer.id, Customer.city, Customer.country).filter(or_(
        Customer.geocode_status.is_(None), Customer.geocode_status != "done",
        Customer.latitude.is_(None), Customer.longitude.is_(None),
    )).all()
    stats: dict = {"total": len(rows), "succeeded": 0, "failed": 0, "skipped": 0}
    grouped = defaultdict(list)
    queries = {}
    for row in rows:
        location = _location(row.city, row.country)
        if location is None:
            stats["skipped"] += 1
            continue
        key, params = location
        grouped[key].append(row.id)
        queries[key] = params
    db.rollback()

    keys = list(queries)
    for start in range(0, len(keys), 50):
        chunk = keys[start:start + 50]
        results = {key: (lat, lng) for key, lat, lng in db.query(
            GeocodeCache.query_key, GeocodeCache.latitude, GeocodeCache.longitude,
        ).filter(GeocodeCache.query_key.in_(chunk)).all()}
        db.rollback()  # Do not hold a DB transaction while waiting for Mapbox.
        uncached = [key for key in chunk if key not in results]
        if uncached:
            queries_body = [queries[key] for key in uncached]
            payload, permanent = _call_geocode(
                lambda p: _geocode_request("batch", token, p, queries_body), {},
                validate=_reject_entitlement_errors)
            responses = payload.get("batch")
            if not isinstance(responses, list) or len(responses) != len(uncached):
                raise MapboxError("Mapbox 批量响应数量与查询数量不一致。")
            fresh = {key: _coordinates(response, queries[key]) for key, response in zip(uncached, responses)}
            if permanent:
                for key, coordinates in fresh.items():
                    if coordinates is not None:
                        _cache_result(db, key, coordinates)
            results.update(fresh)

        for key in chunk:
            coordinates = results[key]
            for customer_id in grouped[key]:
                customer = db.get(Customer, customer_id)
                current = _location(customer.city, customer.country) if customer else None
                if current is None or current[0] != key:
                    stats["skipped"] += 1
                elif customer.geocode_status == "done" and customer.latitude is not None and customer.longitude is not None:
                    stats["skipped"] += 1
                else:
                    _apply(customer, coordinates)
                    stats["succeeded" if coordinates is not None else "failed"] += 1
        db.commit()
    if not _permanent_mode:
        # Lets the UI explain why results were not stored in the geocode cache.
        stats["mode"] = "temporary"
    return stats
