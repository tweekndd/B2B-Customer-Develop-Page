"""
搜索任务管理服务（V2.0 新增）
管理客户发现任务的整个生命周期：
关键词扩展 -> 缓存检查 -> Google搜索 -> 过滤 -> 标准化 -> 去重 -> 自动分析 -> 保存
支持断点续跑、失败重试
V5.0：添加并发处理（Semaphore 限制并发数，加速分析流程）
"""
import json
import datetime
import asyncio
import logging
import os
import hashlib
from typing import Optional, List, Dict
from sqlalchemy.orm import Session

from app.database import SessionLocal, Customer, SearchTask
from app.services.url_normalizer import normalize_url
from app.services.company_filter import filter_search_results, is_blacklisted
from app.services.cache_manager import (
    get_search_cache,
    save_search_cache,
    get_website_cache,
    save_website_cache,
    get_analysis_cache,
    save_analysis_cache,
)
from app.services.retry_manager import retry_async
from app.services.keyword_expander import build_buyer_queries, expand_keywords
from app.services.google_discovery import get_search_config, search_google
from app.services.website_scraper import scrape_website
from app.services.email_extractor import extract_emails_from_text
from app.services.keyword_analyzer import analyze_keywords
from app.services.glm_analyzer import analyze_company, generate_summary, verified_company_name
from app.services.scoring_engine import calculate_scores
from app.services.lead_persistence import (
    apply_ai_lead_fields,
    apply_score_fields,
    build_run_ai_result,
)
from app.services.customer_email_service import bulk_upsert_customer_emails
from app.services.intelligence_service import (
    save_website_snapshot,
    save_analysis_run,
    save_score_snapshot,
)

logger = logging.getLogger("search_task")


def _record_discovery_keyword(customer: Customer, keyword: str) -> None:
    existing = customer.discovery_keyword or ""
    combined = f"{existing}, {keyword}" if existing else keyword
    if keyword and keyword not in existing.split(", ") and len(combined) <= 200:
        customer.discovery_keyword = combined


def _get_llm_provider_name() -> str:
    """读取当前 LLM Provider 名称（分析运行记录用，失败返回 None）"""
    try:
        from app.llm.config import resolve_config
        cfg = resolve_config()
        return cfg.provider or None
    except Exception:
        return None

# ── 并发控制 ──
# 每个关键词内同时处理的公司数量（避免 API 限流和内存暴涨）
_CONCURRENCY_LIMIT = int(os.environ.get("SEARCH_CONCURRENCY_LIMIT", "5"))
_LOW_YIELD_THRESHOLD = 30
# ── 任务停止控制 ──
# _task_stop_flags: 按 search_task.id 独立控制每个搜索任务的停止
# _batch_stop_flag: 控制客户列表页的「停止分析」（批量 AI 分析）
_task_stop_flags: Dict[int, bool] = {}
_batch_stop_flag: bool = False


def request_stop():
    """请求停止批量客户分析（stop_analysis端点）"""
    global _batch_stop_flag
    _batch_stop_flag = True


def request_task_stop(task_id: int):
    """请求停止指定搜索任务"""
    _task_stop_flags[task_id] = True


def reset_stop_flag():
    """重置所有停止标记（兼容旧接口，新代码请直接调用具体函数）"""
    global _batch_stop_flag
    _batch_stop_flag = False
    _task_stop_flags.clear()


def should_stop(task_id: Optional[int] = None) -> bool:
    """检查是否应该停止

    Args:
        task_id: 搜索任务ID。传入则检查该任务是否被单独停止；
                 不传入则检查全局批量停止标记。
    """
    if task_id is not None and _task_stop_flags.get(task_id):
        return True
    return _batch_stop_flag


async def run_search_task(task_id: int):
    """
    执行搜索任务（包含完整的发现+分析流程，支持断点续跑）

    完整流程：
    1. 更新任务状态为Running
    2. AI扩展关键词（如果还没扩展）
    3. 遍历扩展关键词：
       a. 检查搜索缓存（30天内有效）
       b. Google搜索
       c. 过滤非企业官网
       d. 网址标准化
       e. 去重（检查是否已存在）
       f. 自动进入V1分析流程（官网抓取 -> 邮箱提取 -> 关键词分析 -> AI分析 -> 规则评分）
       g. 保存到数据库
    4. 更新任务状态为Completed
    """
    # 初始化本任务的停止标记（清理旧标记）
    _task_stop_flags.pop(task_id, None)

    db = SessionLocal()
    try:
        task = db.query(SearchTask).filter(SearchTask.id == task_id).first()
        if not task:
            logger.error(f"任务 {task_id} 不存在")
            return

        # 更新状态为Running
        task.status = "Running"

        # Round 3：读取任务所属用户，用于解析该用户自有 API Key
        user_id = task.user_id
        country = task.country

        logger.info(f"开始执行搜索任务 {task_id}: {task.country} / {task.keyword}")
        _append_task_log(task, "info", f"搜索任务开始: {task.country} / {task.keyword}")
        db.commit()

        # 步骤1：AI扩展关键词（如果还未扩展）
        expanded_keywords = []
        if task.expanded_keywords:
            try:
                expanded_keywords = json.loads(task.expanded_keywords)
                if not isinstance(expanded_keywords, list):
                    expanded_keywords = []
            except (json.JSONDecodeError, TypeError):
                logger.warning(f"任务 {task_id} 的 expanded_keywords 数据损坏，重新扩展")
                task.expanded_keywords = None
        if not expanded_keywords:
            logger.info(f"正在扩展关键词: {task.keyword}")
            expanded = await expand_keywords(task.keyword, country=task.country, user_id=user_id)
            if expanded and len(expanded) > 0:
                expanded_keywords = expanded
            else:
                expanded_keywords = [task.keyword]

            task.expanded_keywords = json.dumps(expanded_keywords, ensure_ascii=False)
            _append_task_log(task, "success", f"AI扩展关键词完成，共 {len(expanded_keywords)} 个")
            db.commit()

        # 步骤2：从断点处继续
        start_index = task.current_keyword_index

        search_config = get_search_config(db, user_id)
        depth = max(1, min(task.search_depth or 50, 200))
        seen_domains = set()
        used_queries = {keyword.casefold() for keyword in expanded_keywords}
        fallback_queries = [
            query for query in build_buyer_queries(task.keyword, task.country)
            if query.casefold() not in used_queries
        ]

        for idx, keyword in enumerate(expanded_keywords):
            if idx < start_index:
                continue
            # 检查停止标记（关键词级别）
            if should_stop(task_id):
                logger.info(f"任务 {task_id} 被用户停止")
                _append_task_log(task, "warning", f"用户停止任务（已处理 {idx}/{len(expanded_keywords)} 个关键词）")
                task.status = "Paused"
                task.current_keyword_index = idx
                db.commit()
                return

            # 每次处理新关键词前重置状态（如果之前被暂停过）
            if task.status != "Running":
                task.status = "Running"
                db.commit()

            logger.info(f"[{idx+1}/{len(expanded_keywords)}] 搜索关键词: {keyword}")
            _append_task_log(task, "info", f"[{idx+1}/{len(expanded_keywords)}] 搜索: {keyword}")

            # 更新当前进度（合并提交）
            task.current_keyword_index = idx
            task.status = "Running"
            db.commit()

            # 步骤3：检查搜索缓存
            # Older entries lack engine/depth and may contain only a shallow search.
            engine = search_config["engine"]
            engine_url = search_config.get("searxng_url") if engine == "searxng" else None
            cache_scope = json.dumps([engine, engine_url, user_id, depth, keyword])
            cache_key = "discovery:v2:" + hashlib.sha256(cache_scope.encode()).hexdigest()
            cached_results = get_search_cache(db, cache_key, country)
            if cached_results:
                logger.info(f"使用搜索缓存: {keyword} ({len(cached_results)}条)")
                search_results = cached_results
                _append_task_log(task, "info", f"缓存命中: 「{keyword}」({len(cached_results)}条)")
                db.commit()
            else:
                # 步骤4：Google搜索
                db.rollback()
                search_results = await retry_async(
                    search_google,
                    keyword=keyword,
                    country=country,
                    max_results=depth,
                    user_id=user_id,
                    db=db,
                    search_config=search_config,
                    max_retries=2,
                    retry_delay=3.0,
                    task_name=f"Google搜索[{keyword}]",
                )
                if not search_results:
                    search_results = []

                # 保存到搜索缓存
                save_search_cache(db, cache_key, country, search_results)
                _append_task_log(task, "success", f"搜索完成: 「{keyword}」({len(search_results)}条)")
                db.commit()

            # 步骤5：过滤非企业官网
            filtered_results = filter_search_results(search_results)
            remaining = len(filtered_results)
            total = len(search_results)
            if remaining < total:
                _append_task_log(task, "info", f"过滤非企业官网: {total} → {remaining}条有效")
            else:
                _append_task_log(task, "info", f"搜索结果: {remaining}条有效")
            logger.info(f"过滤后剩余: {remaining}/{total}条")

            candidates = set()
            for result in filtered_results:
                domain = normalize_url(result["website"])
                if domain and domain not in seen_domains:
                    candidates.add(domain)
            task.found_websites = (task.found_websites or 0) + len(candidates)
            _append_task_log(task, "info", f"去除重复官网: {remaining} 条 → {len(candidates)} 个候选域名")

            # 步骤6：并发遍历每个搜索结果
            semaphore = asyncio.Semaphore(_CONCURRENCY_LIMIT)
            async def _process_result(domain: str, sem: asyncio.Semaphore):
                """并发处理单个搜索结果（去重 + 分析）"""
                async with sem:
                    # 检查停止标记
                    if should_stop(task_id):
                        return None

                    # 二次检查黑名单
                    if is_blacklisted(domain):
                        return None

                    # 每个并发任务使用独立的 DB session
                    task_db = SessionLocal()
                    try:
                        # 自动进入V1分析流程（返回实际创建状态，避免内部去重仍被计为新增）
                        save_status = await _auto_analyze_and_save(
                            db=task_db,
                            domain=domain,
                            country=country,
                            discovery_keyword=keyword,
                            task_id=task_id,
                            user_id=user_id,
                        )
                        if save_status == "skipped":
                            return {"type": "duplicate", "domain": domain}
                        if save_status == "paused":
                            return None
                        return {"type": "new", "domain": domain}
                    except Exception as e:
                        logger.error(f"分析失败 {domain}: {str(e)[:100]}")
                        return {"type": "error", "domain": domain, "error": str(e)[:80]}
                    finally:
                        task_db.close()

            # 并发执行所有结果处理
            tasks = [_process_result(domain, semaphore) for domain in candidates]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            seen_domains.update(r["domain"] for r in results if isinstance(r, dict) and r["type"] != "error")

            # 汇总统计
            new_count = sum(1 for r in results if isinstance(r, dict) and r.get("type") == "new")
            dup_count = sum(1 for r in results if isinstance(r, dict) and r.get("type") == "duplicate")
            error_count = sum(1 for r in results if isinstance(r, dict) and r.get("type") == "error")
            exception_count = sum(1 for r in results if isinstance(r, Exception))

            task.new_companies = (task.new_companies or 0) + new_count
            task.analyzed_companies = (task.analyzed_companies or 0) + sum(isinstance(r, dict) for r in results)

            if error_count > 0 or exception_count > 0:
                _append_task_log(task, "warning",
                    f"关键词「{keyword}」完成: {new_count}新增, {dup_count}重复, {error_count + exception_count}失败")
            else:
                _append_task_log(task, "success",
                    f"关键词「{keyword}」完成: {new_count}新增, {dup_count}重复")
            if should_stop(task_id):
                task.status = "Paused"
                db.commit()
                return
            task.current_keyword_index = idx + 1
            finished_initial_queries = idx + 1 == len(expanded_keywords)
            low_yield = (task.new_companies or 0) < _LOW_YIELD_THRESHOLD
            if finished_initial_queries and low_yield and fallback_queries:
                expanded_keywords.extend(fallback_queries)
                task.expanded_keywords = json.dumps(expanded_keywords, ensure_ascii=False)
                _append_task_log(task, "info", f"新增不足 {_LOW_YIELD_THRESHOLD} 家，补搜 {len(fallback_queries)} 个采购角色查询")
                fallback_queries = []
            db.commit()

        # 任务完成
        task.status = "Completed"
        task.finished_at = datetime.datetime.utcnow()
        _append_task_log(task, "success",
            f"搜索任务完成！共处理 {len(expanded_keywords)} 个关键词，"
            f"发现 {task.found_websites} 个网站，新增 {task.new_companies} 个公司")
        db.commit()
        logger.info(f"搜索任务 {task_id} 完成，新增 {task.new_companies} 个公司")

    except Exception as e:
        logger.error(f"搜索任务 {task_id} 异常: {str(e)[:200]}")
        db.rollback()
        task = db.query(SearchTask).filter(SearchTask.id == task_id).first()
        if task:
            task.status = "Failed"
            task.error_message = str(e)[:500]
            _append_task_log(task, "error", f"任务异常终止: {str(e)[:200]}")
            db.commit()
    finally:
        db.close()


async def _auto_analyze_and_save(
    db: Session,
    domain: str,
    country: str,
    discovery_keyword: str,
    task_id: Optional[int] = None,
    user_id: Optional[int] = None,
) -> str:
    """
    自动执行完整的V1分析流程：
    官网抓取(缓存) -> 邮箱提取 -> 关键词分析 -> AI分析(缓存) -> 规则评分 -> 保存
    自动去重：按域名和公司名检查，已存在则跳过分析

    Returns:
        "created": 客户记录已真实写入数据库（含抓取/AI失败但已建行的场景）
        "skipped": 内部去重判定已存在（或并发唯一约束冲突），未创建任何记录
    """
    website = f"https://{domain}"
    now = datetime.datetime.utcnow()

    # 搜索标题不是公司身份，不能拿它做模糊查重。
    existing = db.query(Customer).filter_by(website=domain).first()
    if existing:
        _record_discovery_keyword(existing, discovery_keyword)
        if existing.first_found_at is None:
            existing.first_found_at = now
        db.commit()
        return "skipped"

    cached_website = get_website_cache(db, domain)
    db.rollback()  # 网络等待期间不占用数据库事务或连接。
    if cached_website:
        website_text = cached_website["content"]
    else:
        website_text = await retry_async(
            scrape_website, website, max_retries=2, task_name=f"官网抓取[{domain}]",
        )
        if website_text:
            save_website_cache(db, domain, website_text)

    if should_stop(task_id):
        return "paused"

    ai_result = None
    if website_text:
        ai_result = get_analysis_cache(db, domain, website_text)
        db.rollback()
        # 旧缓存没有命名字段，用新提示词重新分析一次；模型不可用时仍保留旧评分资料。
        if not ai_result or "company_name" not in ai_result:
            fresh_result = await retry_async(
                analyze_company, website_text, user_id=user_id,
                max_retries=2, task_name=f"AI分析[{domain}]",
            )
            if fresh_result:
                ai_result = fresh_result
                save_analysis_cache(db, domain, website_text, ai_result)

    if should_stop(task_id):
        return "paused"

    # 所有外部 await 已结束。短事务内复查域名、保存主档及分析历史。
    existing = db.query(Customer).filter_by(website=domain).first()
    if existing:
        _record_discovery_keyword(existing, discovery_keyword)
        db.commit()
        return "skipped"

    customer = Customer(
        company_name=verified_company_name(ai_result, website_text) or domain[:255],
        website=domain,
        country=country,
        city="",
        discovery_source="Google",
        discovery_keyword=discovery_keyword[:200],
        first_found_at=now,
        created_at=now,
        scrape_status="success" if website_text else "failed",
        ai_status=("success" if ai_result else "failed") if website_text else None,
        fail_reason=(None if ai_result else "AI分析失败") if website_text else "官网抓取失败",
    )
    db.add(customer)
    db.flush()

    if website_text:
        # V5.3 阶段3：主表不再保存大字段 website_text（由快照表承接）

        # V5.3 阶段2：保存官网抓取快照（历史可追溯，相同内容自动去重）
        snapshot = save_website_snapshot(
            db, customer.id, website_text, website=domain, scrape_status="success"
        )
        snapshot_id = snapshot.id if snapshot else None

        # 步骤2：邮箱提取（V5.1：写入 CustomerEmail 表并同步 JSON 视图）
        emails = extract_emails_from_text(website_text)
        email_list = list(set(emails))
        bulk_upsert_customer_emails(db, customer.id, email_list, source="website")

        # 步骤3：关键词分析
        pos_hits, neg_hits = analyze_keywords(website_text)
        customer.positive_keywords = json.dumps(pos_hits, ensure_ascii=False)
        customer.negative_keywords = json.dumps(neg_hits, ensure_ascii=False)

        if ai_result:
            # V5.3 阶段3：主表不再保存大字段 ai_raw_json（由 analysis_runs.raw_json 承接）
            # V6.0：统一写入 Robotics Lead Qualification 字段（含买家意向/价格询盘）
            ai_city = apply_ai_lead_fields(customer, ai_result)
            if ai_city and not customer.city:
                customer.city = ai_city.strip()
            customer_info = {"country": country, "company_name": customer.company_name}
            customer.ai_summary = generate_summary(ai_result, customer_info)

        # 步骤5：评分（V6.0 7 维 Lead Scoring，优先采用 AI score_breakdown）
        scores = calculate_scores(
            website_text=website_text,
            positive_keywords=pos_hits,
            company_type=customer.company_type,
            country=country,
            emails=email_list,
            is_price_inquiry=customer.is_price_inquiry == 1,
            buyer_intent_score=customer.buyer_intent_score,
            ai_result=ai_result,
        )
        apply_score_fields(customer, scores)

        # V5.3 阶段2：保存 AI 分析运行记录（失败也记录；含最终 grade/action）
        _content_hash = hashlib.md5(website_text.encode("utf-8")).hexdigest()[:16]
        _run = save_analysis_run(
            db, customer.id, build_run_ai_result(ai_result, scores),
            website_snapshot_id=snapshot_id,
            content_hash=_content_hash,
            provider=_get_llm_provider_name(),
            status="success" if (customer.ai_status or "success") == "success" else "failed",
            error_message=None if customer.ai_status == "success" else customer.fail_reason,
        )

        # V5.3 阶段2：保存评分快照
        save_score_snapshot(db, customer.id, scores, analysis_run_id=_run.id if _run else None)

    customer.analyzed_at = datetime.datetime.utcnow()
    db.commit()
    logger.info(f"新公司自动分析完成: {domain} (评分: {customer.total_score})")
    return "created"


def get_paused_tasks(db: Session) -> List[SearchTask]:
    """获取所有已暂停的任务（用于断点续跑）"""
    return db.query(SearchTask).filter(
        SearchTask.status == "Paused"
    ).all()


def resume_paused_task(task_id: int):
    """标记暂停任务为Pending，以便重新调度"""
    db = SessionLocal()
    try:
        task = db.query(SearchTask).filter(SearchTask.id == task_id).first()
        if task and task.status == "Paused":
            task.status = "Pending"
            db.commit()
            return True
        return False
    finally:
        db.close()


def _append_task_log(task, type_: str, msg: str):
    """
    向任务的 task_log 字段追加一条结构化日志

    Args:
        task: SearchTask 实例
        type_: 日志类型 — "info" / "success" / "warning" / "error"
        msg: 日志消息内容
    """
    logs = []
    if task.task_log:
        try:
            logs = json.loads(task.task_log)
        except (json.JSONDecodeError, TypeError):
            pass
    now = datetime.datetime.utcnow().strftime("%H:%M:%S")
    logs.append({"time": now, "type": type_, "msg": str(msg)[:200]})
    task.task_log = json.dumps(logs, ensure_ascii=False)
