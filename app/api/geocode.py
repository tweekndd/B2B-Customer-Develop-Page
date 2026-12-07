"""
Geocoding 地理编码 API 路由（V3.2.4 新增）
提供批量/单个客户地理编码触发器，以及地图数据获取接口。
"""
import logging
import uuid
from typing import Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.database import SessionLocal, get_db, Customer
from app.auth import require_user
from app.services.geocoding_service import (
    MapboxError, batch_geocode, geocode_customer, mapbox_tile, test_mapbox_connection,
)
from app.services.user_config import SERVICE_MAPBOX, get_effective_api_key

logger = logging.getLogger(__name__)

router = APIRouter(tags=["geocode"])

# 后台任务状态存储
_batch_tasks: Dict[str, dict] = {}


def _mapbox_token(db, user_id):
    token = get_effective_api_key(db, user_id, SERVICE_MAPBOX)
    if not token:
        raise HTTPException(status_code=400, detail="请先在 AI 设置中配置 Mapbox Access Token。")
    return token


def _run_batch_geocode(task_id: str, user_id: int):
    """后台执行批量地理编码"""
    task = _batch_tasks[task_id]
    task["status"] = "running"
    try:
        with SessionLocal() as db:
            stats = batch_geocode(db, _mapbox_token(db, user_id))
        task.update(status="completed", stats=stats)
    except (MapboxError, HTTPException) as exc:
        task.update(status="failed", error=exc.detail if isinstance(exc, HTTPException) else str(exc))
    except Exception:
        logger.error("批量地理编码后台任务失败", exc_info=True)
        task.update(status="failed", error="批量地理编码未完成，请稍后重试。")


@router.post("/user-config/mapbox/test")
def test_saved_mapbox_config(db: Session = Depends(get_db), current_user=Depends(require_user)):
    token = _mapbox_token(db, current_user.id)
    db.close()
    try:
        permanent = test_mapbox_connection(token)
    except MapboxError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    if permanent:
        return {"message": "Mapbox 永久地理编码和底图连接成功。"}
    return {"message": "Mapbox 地理编码和底图连接成功。当前账户未开通永久地理编码，已自动使用临时模式。"}


@router.get("/customers/map/tiles/{theme}/{zoom}/{x}/{y}.png")
def get_map_tile(theme: str, zoom: int, x: int, y: int,
                 db: Session = Depends(get_db), current_user=Depends(require_user)):
    if theme not in {"light", "dark"} or not 0 <= zoom <= 19 or not (0 <= x < 2**zoom and 0 <= y < 2**zoom):
        raise HTTPException(status_code=404, detail="无效的地图瓦片。")
    token = _mapbox_token(db, current_user.id)
    db.close()
    try:
        tile = mapbox_tile(token, theme, zoom, x, y)
    except MapboxError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    return Response(tile, media_type="image/png", headers={"Cache-Control": "private, max-age=3600", "Vary": "Cookie"})


@router.post("/customers/geocode/batch")
def trigger_batch_geocode(
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user=Depends(require_user),
):
    """
    触发批量地理编码任务（异步后台执行）。
    返回 task_id 供前端轮询查询进度。
    """
    _mapbox_token(db, current_user.id)
    task_id = str(uuid.uuid4())
    _batch_tasks[task_id] = {"user_id": current_user.id, "status": "pending", "stats": None, "error": None}
    background_tasks.add_task(_run_batch_geocode, task_id, current_user.id)
    return {"status": "accepted", "task_id": task_id, "message": "批量地理编码任务已提交，请稍后查看结果"}


@router.get("/customers/geocode/status/{task_id}")
def get_geocode_status(task_id: str, current_user=Depends(require_user)):
    """查询批量地理编码任务状态"""
    task = _batch_tasks.get(task_id)
    if not task or task["user_id"] != current_user.id:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"task_id": task_id, **{key: task[key] for key in ("status", "stats", "error")}}


@router.post("/customers/{customer_id}/geocode")
def trigger_single_geocode(
    customer_id: int,
    db: Session = Depends(get_db),
    current_user=Depends(require_user),
):
    """
    对单个客户进行地理编码。
    """
    customer = db.query(Customer).filter(Customer.id == customer_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="客户不存在")

    if customer.geocode_status == "done" and customer.latitude is not None and customer.longitude is not None:
        return {"status": "skipped", "customer_id": customer_id, "message": "该客户已完成地理编码"}

    try:
        result = geocode_customer(db, customer, _mapbox_token(db, current_user.id))
    except MapboxError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None

    if result:
        return {
            "status": "ok",
            "customer_id": customer_id,
            "latitude": customer.latitude,
            "longitude": customer.longitude,
        }
    return {"status": "failed", "customer_id": customer_id, "message": "地址缺失、格式无效或 Mapbox 未找到匹配地点。"}


@router.get("/customers/map")
def get_map_data(
    country: Optional[str] = Query(None, description="按国家精确过滤（URL解码后）"),
    limit: int = Query(5000, ge=1, le=50000),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user=Depends(require_user),
):
    """
    获取地图可视化数据（支持分页）。
    只返回 geocode_status="done" 且经纬度不为空的客户。
    支持按国家过滤。
    """
    query = db.query(Customer).filter(
        Customer.geocode_status == "done",
        Customer.latitude.isnot(None),
        Customer.longitude.isnot(None),
    )

    countries = [row[0] for row in query.with_entities(Customer.country)
                 .filter(Customer.country.isnot(None), Customer.country != "")
                 .distinct().order_by(Customer.country).all()]
    geocoded_count = query.count()

    if country:
        query = query.filter(Customer.country == country)

    total_filtered = query.count()
    # Phase0：地图数据只需少量列，不加载 website_text/ai_raw_json 等大字段
    customers = (
        query.with_entities(
            Customer.id,
            Customer.company_name,
            Customer.country,
            Customer.city,
            Customer.latitude,
            Customer.longitude,
            Customer.total_score,
            Customer.status,
            Customer.priority,
        )
        .order_by(Customer.id)
        .offset(offset)
        .limit(limit)
        .all()
    )

    results = []
    for c in customers:
        results.append({
            "id": c.id,
            "name": c.company_name,
            "country": c.country,
            "city": c.city or "",
            "latitude": c.latitude,
            "longitude": c.longitude,
            "total_score": c.total_score,
            "status": c.status,
            "priority": c.priority,
        })

    total_all = db.query(Customer).count()
    pending_count = total_all - geocoded_count

    return {
        "total": total_filtered,
        "customers": results,
        "countries": countries,
        "mapbox_configured": bool(get_effective_api_key(db, current_user.id, SERVICE_MAPBOX)),
        "stats": {
            "total": total_all,
            "geocoded": geocoded_count,
            "pending": pending_count,
            "countries": len(countries),
        },
    }
