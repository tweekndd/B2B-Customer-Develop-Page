"""
客户发现 API 路由
包含搜索任务管理、关键词扩展、相似客户扩展、SSE 实时流
从 routes.py 拆分（V2.8 重构）
V3.1.1 新增 SSE 端点取代轮询
"""
import json
import datetime
import asyncio
from typing import Optional, List

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Body
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from sqlalchemy import func

from app.database import get_db, Customer, SearchTask, SessionLocal
from app.services.search_task_service import run_search_task, request_task_stop, get_paused_tasks, resume_paused_task
from app.services.keyword_expander import expand_keywords
from app.services.deduplication import find_existing_customer
from app.services.customer_search import apply_customer_search
from app.services.google_discovery import set_search_engine, get_search_engine_info
from app.services.url_normalizer import normalize_url
from app.auth import consume_search_quota, get_search_depth_limit, require_user, User

router = APIRouter(tags=["discovery"])


async def _run_task_wrapper(task_id: int):
    """异步包装器，确保任务异常不影响主进程"""
    try:
        await run_search_task(task_id)
    except Exception as e:
        print(f"搜索任务 {task_id} 异常退出: {str(e)[:200]}")


# ═══════════════════════════════════════════
# 关键词扩展
# ═══════════════════════════════════════════

@router.post("/discovery/expand-keywords")
async def api_expand_keywords(
    keyword: str = Query(..., description="需要扩展的基础关键词"),
    country: str = Query("", description="目标国家（可选，传入后AI会用该国家的本地语言扩展关键词）"),
    user=Depends(require_user),
):
    """AI扩展关键词（支持多语言：传入 country 会自动使用该国语言）

    Round 3：使用当前用户配置的 LLM API Key（未配置时回退环境变量）。
    """
    expanded = await expand_keywords(keyword, country=country, user_id=user.id)
    if not expanded:
        expanded = [keyword]
    return {"original_keyword": keyword, "expanded_keywords": expanded, "country": country}


# ═══════════════════════════════════════════
# 搜索引擎切换（V3.2 新增）
# ═══════════════════════════════════════════

@router.get("/discovery/search-engine")
def api_get_search_engine(
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    """获取当前搜索引擎配置状态（当前引擎、可用引擎，按用户解析）"""
    return get_search_engine_info(db=db, user_id=user.id)


@router.post("/discovery/search-engine")
def api_set_search_engine(
    engine: str = Query(..., description="搜索引擎: tavily / serpapi / searxng"),
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    """运行时切换搜索引擎（保存为当前用户的首选引擎）"""
    if engine not in ("tavily", "serpapi", "searxng"):
        raise HTTPException(status_code=400, detail=f"无效的搜索引擎: {engine}，仅支持 tavily / serpapi / searxng")
    info = get_search_engine_info(db=db, user_id=user.id)
    available = info.get("available", {})
    if not available.get(engine, False):
        detail_map = {
            "tavily": "未配置 TAVILY_API_KEY",
            "serpapi": "未配置 SERPAPI_API_KEY",
            "searxng": "未配置 SEARXNG_URL（需要先部署 SearXNG 服务）",
        }
        raise HTTPException(status_code=400, detail=f"{engine} {detail_map.get(engine, '不可用')}，无法切换")
    result = set_search_engine(engine, user_id=user.id, db=db)
    if result != engine:
        raise HTTPException(status_code=500, detail="切换失败")
    return {"message": f"已切换到 {engine}", "current": engine}


# ═══════════════════════════════════════════
# 搜索任务管理
# ═══════════════════════════════════════════

@router.post("/discovery/search-task")
async def create_search_task(
    country: str = Query(..., description="搜索国家"),
    keyword: str = Query(..., description="搜索关键词"),
    depth: int = Query(50, ge=1, le=200, description="单个查询的候选结果预算（受搜索引擎限制）"),
    db: Session = Depends(get_db),
    user: User = Depends(consume_search_quota),
):
    """创建新的搜索发现任务（V4.1 按用户限制搜索深度和配额）

    权限控制：
    - 管理员：消耗 1 次配额，深度不限
    - 普通用户：消耗 1 次配额，深度受 search_depth_limit 限制
    - 配额不足时返回 403
    """
    # 非管理员受搜索深度限制
    max_depth = get_search_depth_limit(user)
    if depth > max_depth:
        depth = max_depth

    task = SearchTask(
        country=country,
        keyword=keyword,
        search_depth=depth,
        status="Pending",
        user_id=user.id,
        created_at=datetime.datetime.utcnow(),
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    # 异步启动任务
    loop = asyncio.get_event_loop()
    loop.create_task(_run_task_wrapper(task.id))

    return {"message": "搜索任务已创建", "task_id": task.id, "effective_depth": depth}


@router.get("/discovery/tasks")
def list_search_tasks(db: Session = Depends(get_db)):
    """获取所有搜索任务列表"""
    tasks = db.query(SearchTask).order_by(SearchTask.created_at.desc()).all()
    result = []
    for t in tasks:
        expanded = []
        if t.expanded_keywords:
            try:
                expanded = json.loads(t.expanded_keywords)
            except (json.JSONDecodeError, TypeError):
                pass
        result.append({
            "id": t.id,
            "country": t.country,
            "keyword": t.keyword,
            "expanded_keywords": expanded,
            "search_depth": t.search_depth,
            "status": t.status,
            "found_websites": t.found_websites or 0,
            "analyzed_companies": t.analyzed_companies or 0,
            "new_companies": t.new_companies or 0,
            "current_keyword_index": t.current_keyword_index or 0,
            "error_message": t.error_message,
            "created_at": t.created_at.isoformat() if t.created_at else None,
            "finished_at": t.finished_at.isoformat() if t.finished_at else None,
            "task_log": t.task_log or "",
        })

    # 标记当前活跃任务（优先 Running，其次 Pending）
    active_task_id = None
    for t in tasks:
        if t.status == "Running":
            active_task_id = t.id
            break
    if active_task_id is None:
        for t in tasks:
            if t.status == "Pending":
                active_task_id = t.id
                break

    return {"tasks": result, "total": len(result), "active_task_id": active_task_id}


@router.post("/discovery/tasks/{task_id}/pause")
def pause_task(task_id: int, db: Session = Depends(get_db)):
    """暂停指定的搜索任务"""
    request_task_stop(task_id)
    return {"message": f"正在停止搜索任务 #{task_id}"}


@router.post("/discovery/tasks/{task_id}/resume")
async def resume_task(task_id: int):
    """恢复暂停的搜索任务（断点续跑）"""
    success = resume_paused_task(task_id)
    if not success:
        raise HTTPException(status_code=400, detail="任务不存在或无法恢复")
    # 重新启动
    asyncio.create_task(_run_task_wrapper(task_id))
    return {"message": "任务已恢复", "task_id": task_id}


@router.delete("/discovery/tasks/{task_id}")
def delete_task(task_id: int, db: Session = Depends(get_db)):
    """删除搜索任务"""
    task = db.query(SearchTask).filter(SearchTask.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    db.delete(task)
    db.commit()
    return {"message": "删除成功"}


@router.get("/discovery/paused-tasks")
def list_paused_tasks(db: Session = Depends(get_db)):
    """获取所有暂停的任务（用于断点续跑）"""
    tasks = get_paused_tasks(db)
    result = []
    for t in tasks:
        result.append({
            "id": t.id,
            "country": t.country,
            "keyword": t.keyword,
            "status": t.status,
            "current_keyword_index": t.current_keyword_index or 0,
        })
    return {"paused_tasks": result}


# ═══════════════════════════════════════════
# SSE 实时任务状态流（V3.1.1 新增，替代轮询）
# ═══════════════════════════════════════════

@router.get("/discovery/task-stream/{task_id}")
async def task_stream(task_id: int, request: Request, db: Session = Depends(get_db)):
    """SSE 端点：推送搜索任务实时进度，任务结束时自动发送 done 事件后关闭连接。"""
    task = db.query(SearchTask).filter(SearchTask.id == task_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")

    async def _stream_events():
        last_status = None
        last_kw_index = -1
        try:
            while True:
                # 检查客户端是否断开
                if await request.is_disconnected():
                    break

                db = SessionLocal()
                try:
                    task = db.query(SearchTask).filter(SearchTask.id == task_id).first()
                    if not task:
                        yield f"event: error\ndata: {json.dumps({'detail':'任务不存在'})}\n\n"
                        break

                    # 构建精简状态数据
                    expanded = []
                    if task.expanded_keywords:
                        try:
                            expanded = json.loads(task.expanded_keywords)
                        except (json.JSONDecodeError, TypeError):
                            pass

                    status = task.status
                    kw_index = task.current_keyword_index or 0

                    # 状态有变化才推送
                    changed = (status != last_status) or (kw_index != last_kw_index)

                    if changed:
                        payload = {
                            "id": task.id,
                            "status": status,
                            "found_websites": task.found_websites or 0,
                            "analyzed_companies": task.analyzed_companies or 0,
                            "new_companies": task.new_companies or 0,
                            "current_keyword_index": kw_index,
                            "expanded_keywords": expanded,
                            "error_message": task.error_message,
                            "finished_at": task.finished_at.isoformat() if task.finished_at else None,
                            "keyword": task.keyword,
                            "country": task.country,
                            "search_depth": task.search_depth,
                        }
                        last_status = status
                        last_kw_index = kw_index

                        yield f"event: progress\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

                    # 终端状态 - 发送 done 后退出
                    if status in ("Completed", "Failed", "Paused"):
                        yield f"event: done\ndata: {json.dumps({'id': task.id, 'status': status}, ensure_ascii=False)}\n\n"
                        break
                finally:
                    db.close()

                await asyncio.sleep(1)

        except asyncio.CancelledError:
            pass

    return StreamingResponse(
        _stream_events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ═══════════════════════════════════════════
# 发现结果列表
# ═══════════════════════════════════════════

@router.get("/discovery/discovered-customers")
def list_discovered_customers(
    search: Optional[str] = Query(None, description="模糊搜索关键词（支持公司名/网址/邮箱等字段的片段匹配）"),
    country: Optional[str] = Query(None),
    priority: Optional[str] = Query(None),
    keyword: Optional[str] = Query(None, description="按发现关键词筛选"),
    sort_by_score: Optional[str] = Query("desc"),
    page: int = Query(1, ge=1, description="页码，从1开始"),
    page_size: int = Query(50, ge=10, le=200, description="每页条数（10-200）"),
    db: Session = Depends(get_db),
):
    """获取通过Google发现的公司列表（支持分页）"""
    query = db.query(Customer).filter(Customer.discovery_source == "Google")
    if search:
        query = apply_customer_search(query, search)
    if country:
        query = query.filter(Customer.country == country)
    if priority:
        query = query.filter(Customer.priority == priority.upper())
    if keyword:
        query = query.filter(Customer.discovery_keyword.ilike(f"%{keyword}%"))
    if sort_by_score == "asc":
        query = query.order_by(Customer.total_score.asc().nullslast())
    else:
        query = query.order_by(Customer.total_score.desc().nullslast())

    total_count = query.count()
    offset_val = (page - 1) * page_size
    # Phase0：列表只加载所需列，避免加载 website_text / ai_raw_json / emails JSON 等大字段
    customers = (
        query.with_entities(
            Customer.id,
            Customer.company_name,
            Customer.website,
            Customer.country,
            Customer.total_score,
            Customer.priority,
            Customer.discovery_keyword,
            Customer.ai_summary,
            Customer.created_at,
            # V6.0 Robotics Lead Qualification
            Customer.customer_type,
            Customer.industry,
            Customer.lead_grade,
            Customer.recommended_action,
            Customer.confidence,
        )
        .offset(offset_val)
        .limit(page_size)
        .all()
    )

    all_countries = db.query(Customer.country).distinct().filter(
        Customer.country.isnot(None), Customer.country != "",
        Customer.discovery_source == "Google",
    ).order_by(Customer.country).all()
    country_list = [c[0] for c in all_countries if c[0]]

    all_keywords = db.query(Customer.discovery_keyword).distinct().filter(
        Customer.discovery_keyword.isnot(None), Customer.discovery_keyword != "",
        Customer.discovery_source == "Google",
    ).all()
    keyword_list = list(set(k[0] for k in all_keywords if k[0]))

    # Phase0：邮箱数量从 customer_emails 表一次聚合（避免逐行解析大字段 JSON）
    page_ids = [c.id for c in customers]
    email_counts: dict = {}
    if page_ids:
        from app.database import CustomerEmail
        rows = (
            db.query(CustomerEmail.customer_id, func.count(CustomerEmail.id))
            .filter(CustomerEmail.customer_id.in_(page_ids))
            .group_by(CustomerEmail.customer_id)
            .all()
        )
        email_counts = dict(rows)

    result = []
    for c in customers:
        result.append({
            "id": c.id,
            "company_name": c.company_name,
            "website": c.website or "",
            "country": c.country or "",
            "email_count": email_counts.get(c.id, 0),
            "total_score": c.total_score,
            "priority": c.priority or "-",
            "discovery_keyword": c.discovery_keyword or "",
            "ai_summary": c.ai_summary or "",
            "created_at": c.created_at.isoformat() if c.created_at else None,
            # V6.0 Robotics Lead Qualification
            "customer_type": c.customer_type or "",
            "industry": c.industry or "",
            "lead_grade": c.lead_grade or c.priority or "",
            "recommended_action": c.recommended_action or "",
            "confidence": c.confidence,
        })

    return {
        "customers": result,
        "total": total_count,
        "page": page,
        "page_size": page_size,
        "total_pages": max(1, (total_count + page_size - 1) // page_size),
        "countries": country_list,
        "keywords": keyword_list,
    }


# ═══════════════════════════════════════════
# V2.5：相似客户扩展（种子客户）
# ═══════════════════════════════════════════

@router.post("/discovery/similar-companies")
async def api_find_similar_companies(
    company_url: str = Query(..., description="目标公司网址"),
    target_country: str = Query(..., description="目标国家"),
    top_n: int = Query(50, ge=10, le=100, description="返回结果数量"),
    user=Depends(require_user),
):
    """基于公司网址寻找相似客户

    Round 3：使用当前用户配置的 LLM / 搜索 API Key（未配置时回退环境变量）。
    """
    from app.services.similar_company_finder import find_similar_companies

    result = await find_similar_companies(company_url, target_country, top_n=top_n, user_id=user.id)
    return result


@router.post("/discovery/save-similar-companies")
def save_similar_companies(
    companies: List[dict] = Body(...),
    db: Session = Depends(get_db),
):
    """
    批量保存相似客户结果到客户列表
    接收 [{company_name, website, country, similarity_score}, ...]
    按域名去重；搜索标题不作为客户名称
    """
    imported = 0
    skipped = 0
    errors = []
    seen_domains = set()

    for c in companies:
        domain = normalize_url(c.get("website") or "")
        country = (c.get("country") or "").strip()

        if not domain or domain in seen_domains:
            skipped += 1
            continue

        # 去重检查
        existing = find_existing_customer(db, domain, "")
        if existing:
            skipped += 1
            continue

        customer = Customer(
            company_name=domain[:255],
            website=domain,
            country=country or "",
            discovery_source="Similar",
            discovery_keyword="",
            created_at=datetime.datetime.utcnow(),
        )
        db.add(customer)
        seen_domains.add(domain)
        imported += 1

    db.commit()
    return {
        "message": f"成功保存 {imported} 个客户，{skipped} 个已跳过",
        "imported": imported,
        "skipped": skipped,
        "errors": errors,
    }
