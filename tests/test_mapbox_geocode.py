from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import router
from app.api import geocode as geo_api
from app.auth import require_user
from app.database import Base, Customer, GeocodeCache, User, get_db
from app.services import geocoding_service as geo


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'map.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False)
    with sessions() as db:
        db.add_all([User(id=i, username=str(i), password_hash="unused") for i in (1, 2)])
        db.commit()

    def open_db():
        with sessions() as db:
            yield db

    user = SimpleNamespace(id=1)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = open_db
    app.dependency_overrides[require_user] = lambda: user
    monkeypatch.setattr(geo_api, "SessionLocal", sessions)
    monkeypatch.setattr(geo_api, "_batch_tasks", {})
    monkeypatch.delenv("MAPBOX_ACCESS_TOKEN", raising=False)
    with TestClient(app) as client:
        yield client, sessions, user
    engine.dispose()


def _result(feature_type, longitude, latitude):
    return {"features": [{
        "geometry": {"type": "Point", "coordinates": [longitude, latitude]},
        "properties": {"feature_type": feature_type, "context": {"country": {"country_code": "DE"}}},
    }]}


def test_config_and_batch_use_initiators_token_and_group_locations(app_client, monkeypatch):
    client, sessions, user = app_client
    with sessions() as db:
        db.add_all([
            Customer(company_name="Alpha", city="Berlin", country="Germany"),
            Customer(company_name="Beta", city="berlin", country="Germany"),
            Customer(company_name="Gamma", country="Germany"),
            Customer(company_name="Delta", city="Missing", country="Germany"),
        ])
        db.commit()
    assert client.post("/api/customers/geocode/batch").status_code == 400
    token = "pk.example-mapbox-token"
    saved = client.post("/api/user-config/mapbox", json={"api_key": token})
    assert saved.status_code == 200
    assert token not in saved.text
    with sessions() as db:
        from app.services.user_config import get_user_api_config

        assert get_user_api_config(db, user.id, "mapbox").api_key != token

    def fake_request(path, access_token, params, body):
        assert path == "batch"
        assert access_token == token
        assert params == {"permanent": "true"}
        assert len(body) == 3
        assert all(query["autocomplete"] is False and query["country"] == "de" for query in body)
        return {"batch": [_result("place", 13.4, 52.5), _result("country", 10.4, 51.1), {"features": []}]}

    monkeypatch.setattr(geo, "_geocode_request", fake_request)
    response = client.post("/api/customers/geocode/batch")
    assert response.status_code == 200
    url = "/api/customers/geocode/status/" + response.json()["task_id"]
    assert client.get(url).json()["stats"] == {"total": 4, "succeeded": 3, "failed": 1, "skipped": 0}
    with sessions() as db:
        assert db.query(GeocodeCache).count() == 2
        alpha, beta, gamma, delta = db.query(Customer).order_by(Customer.id).all()
        assert (alpha.latitude, alpha.longitude) == (beta.latitude, beta.longitude) == (52.5, 13.4)
        assert (gamma.latitude, gamma.longitude) == (51.1, 10.4)
        assert delta.latitude is None
    user.id = 2
    assert client.get(url).status_code == 404
    assert client.get("/api/customers/map").json()["mapbox_configured"] is False


def test_single_and_tiles_use_server_token_and_report_errors(app_client, monkeypatch):
    client, sessions, _ = app_client
    monkeypatch.setenv("MAPBOX_ACCESS_TOKEN", "pk.server-token")
    with sessions() as db:
        db.add(Customer(id=1, company_name="Alpha", city="Berlin", country="Germany"))
        db.commit()

    def fake_request(path, token, params):
        assert path == "forward"
        assert token == "pk.server-token"
        assert params["permanent"] == "true"
        assert params["q"] == "Berlin, Germany"
        return _result("place", 13.4, 52.5)

    def fake_tile(token, theme, zoom, x, y):
        assert (token, theme, zoom, x, y) == ("pk.server-token", "light", 1, 0, 0)
        return b"mock PNG"

    monkeypatch.setattr(geo, "_geocode_request", fake_request)
    monkeypatch.setattr(geo_api, "mapbox_tile", fake_tile)
    assert client.post("/api/customers/1/geocode").json()["latitude"] == 52.5
    assert client.get("/api/customers/map/tiles/light/1/2/0.png").status_code == 404
    tile = client.get("/api/customers/map/tiles/light/1/0/0.png")
    assert tile.content == b"mock PNG"
    assert tile.headers["content-type"] == "image/png"

    def unavailable(token):
        raise geo.MapboxError("Mapbox 请求达到限额，请稍后重试。", 429)

    monkeypatch.setattr(geo_api, "test_mapbox_connection", unavailable)
    error = client.post("/api/user-config/mapbox/test")
    assert error.status_code == 429
    assert "pk.server-token" not in error.text
