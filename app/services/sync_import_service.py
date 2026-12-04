"""大文件异步导入服务（V7.1：方案 B）

职责：
1. 流式落盘上传文件（共享卷 data/sync_imports，Web 与 Worker 容器均可读）
2. 创建 SyncImportJob + 入队 automation_tasks(sync_import)
3. Worker 侧分阶段、分批导入：每批 commit 并更新进度，批次间检查协作式取消
4. 进度查询 / 取消 / 重试

设计要点：
- 前端只上传原始文件（不做 JSON.parse），不再阻塞主线程、不再重复序列化。
- 后端 Worker 中一次性 json.load（Worker 内存 512M~1G，22MB 文件足够），
  但入库分阶段分批 commit，避免单一大事务长时间持锁；如需支持 >100MB 文件，
  可后续替换为 ijson 流式解析（接口已隔离在 _load_payload）。
- 所有子表导入沿用 V7.0 的业务键去重，因此任务失败重试会跳过已导入数据，
  天然实现断点续传（无需额外的 checkpoint 表）。
"""
import datetime
import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.database import (
    AutomationTask, Customer, CustomerEmail, CustomerSocialProfile,
    CustomerStatusHistory, CustomerTodo, UnsubscribeBlacklist,
    CustomerEmailActivity, OutreachDraft, MailMessage,
    SearchTask, SearchCache, WebsiteCache, AnalysisCache,
    WebsiteSnapshot, AnalysisRun, ScoreSnapshot,
)
from app.core.database import SessionLocal
from app.models.sync_job import (
    SyncImportJob, PHASE_QUEUED, PHASE_PARSING, PHASE_CUSTOMERS, PHASE_CACHE,
    PHASE_SNAPSHOTS, PHASE_RELATIONS, PHASE_DONE, PHASE_FAILED, PHASE_CANCELLED,
)
from app.services import task_service
from app.services.deduplication import find_existing_customer
from app.services.customer_email_service import upsert_customer_email
from app.workers.task_handlers import RetryableTaskError, FatalTaskError

logger = logging.getLogger("sync_import")

# 上传落盘目录（data-volume 共享卷，与 object_storage.DATA_DIR 同源）
_DATA_DIR = os.environ.get("DATA_DIR", "").strip() or os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "data",
)
UPLOAD_DIR = os.path.join(_DATA_DIR, "sync_imports")

# 每批提交条数（客户/缓存/关联数据通用）
BATCH_SIZE = int(os.environ.get("SYNC_IMPORT_BATCH_SIZE", "100"))

# 阶段权重（用于总体进度百分比）
_PHASE_WEIGHTS = {
    PHASE_PARSING: 5,
    PHASE_CUSTOMERS: 60,
    PHASE_CACHE: 10,
    PHASE_SNAPSHOTS: 10,
    PHASE_RELATIONS: 15,
}

TASK_SYNC_IMPORT = "sync_import"


class ImportCancelled(Exception):
    """协作式取消：Worker 在批次间隙检测到 cancel_requested 时抛出。"""


# ═══════════════════════════════════════════════════════════════
# 上传与任务创建
# ═══════════════════════════════════════════════════════════════

def ensure_upload_dir() -> str:
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    return UPLOAD_DIR


def save_upload_stream(file_obj, filename: str) -> Dict[str, Any]:
    """流式写入上传文件，返回 {file_path, file_size, safe_filename}。

    UploadFile.file 是 SpooledTemporaryFile，>1MB 自动落盘，此处以 1MB 块拷贝，
    避免整文件进内存。文件名清洗为 uuid 前缀，防路径穿越/覆盖。
    """
    ensure_upload_dir()
    safe_name = os.path.basename(filename or "import.json").replace("..", "")[:120]
    if not safe_name:
        safe_name = "import.json"
    stored_name = f"{uuid.uuid4().hex}_{safe_name}"
    file_path = os.path.join(UPLOAD_DIR, stored_name)

    size = 0
    with open(file_path, "wb") as out:
        while True:
            chunk = file_obj.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
            size += len(chunk)
    return {"file_path": file_path, "file_size": size, "safe_filename": safe_name}


def create_import_job(
    db: Session,
    *,
    file_path: str,
    file_size: int,
    filename: str,
    source_version: Optional[str] = None,
    source_mode: Optional[str] = None,
    created_by_user_id: Optional[int] = None,
) -> SyncImportJob:
    """落盘后创建 job + 入队一个 sync_import 任务，秒回。"""
    task = task_service.enqueue_task(
        db,
        task_type=TASK_SYNC_IMPORT,
        payload={"file_path": file_path},
        idempotency_key=f"sync_import:{uuid.uuid4().hex}",  # 每次上传独立任务
        created_by_user_id=created_by_user_id,
        max_attempts=3,
    )
    job = SyncImportJob(
        task_id=task.id,
        filename=filename,
        file_path=file_path,
        file_size=file_size,
        source_version=source_version,
        source_mode=source_mode,
        phase=PHASE_QUEUED,
        created_by_user_id=created_by_user_id,
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


# ═══════════════════════════════════════════════════════════════
# 进度查询 / 取消 / 重试
# ═══════════════════════════════════════════════════════════════

def get_job(db: Session, job_id: int) -> Optional[SyncImportJob]:
    return db.query(SyncImportJob).filter(SyncImportJob.id == job_id).first()


def get_job_by_task(db: Session, task_id: int) -> Optional[SyncImportJob]:
    return db.query(SyncImportJob).filter(SyncImportJob.task_id == task_id).first()


def job_to_dict(job: SyncImportJob, task: Optional[AutomationTask] = None) -> Dict[str, Any]:
    from app.models.sync_job import PHASE_LABELS
    stats = None
    if job.stats_json:
        try:
            stats = json.loads(job.stats_json)
        except (json.JSONDecodeError, TypeError):
            stats = None
    return {
        "job_id": job.id,
        "task_id": job.task_id,
        "filename": job.filename,
        "file_size": job.file_size,
        "phase": job.phase,
        "phase_label": PHASE_LABELS.get(job.phase, job.phase),
        "processed": job.processed,
        "total": job.total,
        "progress_pct": job.progress_pct,
        "status": task.status if task else None,
        "error_message": job.error_message or (task.error_message if task else None),
        "stats": stats,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
    }


def request_cancel(db: Session, job_id: int) -> Optional[SyncImportJob]:
    """协作式取消：写 cancel_requested=1；Worker 在批次间隙检查并中止。"""
    job = get_job(db, job_id)
    if job is None:
        return None
    if job.phase in (PHASE_DONE, PHASE_FAILED, PHASE_CANCELLED):
        return job  # 终态，忽略
    job.cancel_requested = 1
    db.commit()
    db.refresh(job)
    return job


def retry_import(db: Session, job_id: int, created_by_user_id: Optional[int] = None) -> Optional[SyncImportJob]:
    """重试导入：复用同一文件，新入队一个任务。

    由于导入全程幂等去重，重试会跳过已导入数据，天然断点续传。
    """
    job = get_job(db, job_id)
    if job is None:
        return None
    # 文件在导入成功后会被清理，重试需重新上传
    if not os.path.exists(job.file_path):
        raise FileNotFoundError("导入文件已被清理，请重新上传")
    old_task = db.query(AutomationTask).filter(AutomationTask.id == job.task_id).first()
    from app.models.automation import TASK_QUEUED, TASK_RUNNING, TASK_RETRY_WAIT
    if old_task and old_task.status in (TASK_QUEUED, TASK_RUNNING, TASK_RETRY_WAIT):
        raise ValueError("任务仍在进行中，无法重试")

    new_task = task_service.enqueue_task(
        db,
        task_type=TASK_SYNC_IMPORT,
        payload={"file_path": job.file_path},
        idempotency_key=f"sync_import_retry:{job.id}:{uuid.uuid4().hex}",
        created_by_user_id=created_by_user_id,
        max_attempts=3,
    )
    job.task_id = new_task.id
    job.phase = PHASE_QUEUED
    job.processed = 0
    job.total = 0
    job.progress_pct = 0
    job.cancel_requested = 0
    job.error_message = None
    job.finished_at = None
    job.stats_json = None
    db.commit()
    db.refresh(job)
    return job


# ═══════════════════════════════════════════════════════════════
# 进度更新辅助
# ═══════════════════════════════════════════════════════════════

_PHASE_ORDER = [PHASE_PARSING, PHASE_CUSTOMERS, PHASE_CACHE, PHASE_SNAPSHOTS, PHASE_RELATIONS]


def _phase_base(phase: str) -> int:
    """当前阶段开始前的累计进度基准。"""
    if phase not in _PHASE_WEIGHTS:
        return 0
    idx = _PHASE_ORDER.index(phase)
    return sum(_PHASE_WEIGHTS[p] for p in _PHASE_ORDER[:idx])


def _set_phase(db: Session, job: SyncImportJob, phase: str, total: int = 0):
    job.phase = phase
    job.processed = 0
    job.total = total
    if phase in _PHASE_WEIGHTS:
        job.progress_pct = _phase_base(phase)
    db.commit()


def _tick(db: Session, job: SyncImportJob, done: int, total: int):
    """更新批次进度并检查取消。"""
    db.refresh(job)  # 读取前端写入的 cancel_requested
    if job.cancel_requested:
        raise ImportCancelled()
    job.processed = done
    job.total = total
    phase_weight = _PHASE_WEIGHTS.get(job.phase)
    if phase_weight is not None:
        ratio = (done / total) if total else 1.0
        job.progress_pct = min(99, int(_phase_base(job.phase) + phase_weight * ratio))
    db.commit()


def _check_cancel(db: Session, job: SyncImportJob):
    db.refresh(job)
    if job.cancel_requested:
        raise ImportCancelled()


# ═══════════════════════════════════════════════════════════════
# 解析
# ═══════════════════════════════════════════════════════════════

def _load_payload(file_path: str) -> Dict[str, Any]:
    if not os.path.exists(file_path):
        raise FatalTaskError(f"导入文件不存在或已被清理: {file_path}", code="file_missing")
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise FatalTaskError(f"JSON 格式错误: {e}", code="bad_json")
    if not isinstance(data, dict) or not data.get("data"):
        raise FatalTaskError("文件格式不匹配：缺少 data 字段", code="bad_payload")
    return data


# ═══════════════════════════════════════════════════════════════
# 各阶段导入（分批 commit）
# ═══════════════════════════════════════════════════════════════

def _parse_dt(value):
    if not value:
        return None
    if isinstance(value, datetime.datetime):
        return value
    try:
        return datetime.datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None


def _merge_existing_customer(db: Session, existing: Customer, c_data: dict) -> dict:
    """V7.0 已存在客户合并（谁新听谁的），与 api/sync.py 保持一致。"""
    _MANUAL_FIELDS = (
        "status", "follow_up_date", "notes", "star_rating", "email_draft",
        "last_email_sent_at", "buyer_intent_score", "is_price_inquiry",
        "city", "latitude", "longitude", "geocode_status",
    )
    src_updated = _parse_dt(c_data.get("updated_at"))
    dst_updated = getattr(existing, "updated_at", None)
    overwrite = (src_updated > dst_updated) if (src_updated and dst_updated) else True
    fields_updated = 0
    if overwrite:
        for field in _MANUAL_FIELDS:
            src_val = c_data.get(field)
            if src_val in (None, ""):
                continue
            if field in ("follow_up_date", "last_email_sent_at") and isinstance(src_val, str):
                parsed = _parse_dt(src_val)
                if parsed is None:
                    continue
                src_val = parsed.date() if field == "follow_up_date" else parsed
            if getattr(existing, field, None) != src_val:
                setattr(existing, field, src_val)
                fields_updated += 1
        if src_updated:
            existing.updated_at = src_updated
    return {"overwrite": overwrite, "fields_updated": fields_updated}


def _merge_imported_emails(db: Session, customer: Customer, c_data: dict,
                           overwrite: bool = False) -> int:
    """V7.0 结构化邮箱合并（与 api/sync.py 一致）。"""
    merged = 0
    for e in c_data.get("customer_emails") or []:
        if not e or not e.get("email"):
            continue
        try:
            contact = {
                "first_name": e.get("first_name"), "last_name": e.get("last_name"),
                "position": e.get("position"), "department": e.get("department"),
                "phone": e.get("phone"), "linkedin": e.get("linkedin"),
                "score": e.get("score"), "verification": e.get("verification"),
            }
            contact = {k: v for k, v in contact.items() if v not in (None, "")}
            record = upsert_customer_email(
                db, customer.id, e["email"],
                source=e.get("source") or "legacy",
                source_detail=e.get("source_detail"),
                notes=e.get("notes"),
                is_primary=bool(e.get("is_primary")),
                contact=contact or None,
            )
            if overwrite:
                for f in ("first_name", "last_name", "position", "department",
                          "phone", "linkedin", "notes"):
                    if e.get(f) not in (None, ""):
                        setattr(record, f, e[f])
                if e.get("score") is not None:
                    record.score = int(e["score"])
                if e.get("verification"):
                    record.verification = e["verification"]
                if e.get("updated_at"):
                    record.updated_at = _parse_dt(e["updated_at"]) or record.updated_at
            merged += 1
        except ValueError:
            continue
    return merged


def _import_tasks(db: Session, imported: dict, stats: dict):
    """搜索任务：按 (country, keyword) 去重。"""
    existing = {(r[0], r[1]) for r in db.query(SearchTask.country, SearchTask.keyword).all()}
    count = 0
    for t in imported.get("search_tasks", []):
        key = (t.get("country", ""), t.get("keyword", ""))
        if key in existing:
            continue
        existing.add(key)
        db.add(SearchTask(
            country=key[0], keyword=key[1],
            expanded_keywords=t.get("expanded_keywords"),
            search_depth=t.get("search_depth", 50),
            status=t.get("status", "Pending"),
            found_websites=t.get("found_websites", 0),
            analyzed_companies=t.get("analyzed_companies", 0),
            new_companies=t.get("new_companies", 0),
            current_keyword_index=t.get("current_keyword_index", 0),
            error_message=t.get("error_message"), task_log=t.get("task_log"),
            created_at=_parse_dt(t.get("created_at")),
            finished_at=_parse_dt(t.get("finished_at")),
        ))
        count += 1
    stats["search_tasks"] = count
    return count


def _import_customers(db: Session, job: SyncImportJob, imported: dict, stats: dict) -> Dict[int, int]:
    """客户 + 邮箱：分批 commit，返回源→目标 id 映射。"""
    items = imported.get("customers", [])
    id_map: Dict[int, int] = {}
    stats.setdefault("customers", 0)
    stats.setdefault("customers_skipped", 0)
    stats.setdefault("customers_merged", 0)

    for idx, c in enumerate(items, 1):
        existing = find_existing_customer(db, c.get("website", ""), c.get("company_name", ""))
        if existing:
            stats["customers_skipped"] += 1
            merge = _merge_existing_customer(db, existing, c)
            _merge_imported_emails(db, existing, c, overwrite=merge["overwrite"])
            if merge["fields_updated"] > 0:
                stats["customers_merged"] += 1
            if c.get("id"):
                id_map[c["id"]] = existing.id
        else:
            customer = Customer(
                company_name=c.get("company_name", ""),
                website=c.get("website", ""),
                country=c.get("country", ""),
                city=c.get("city"), latitude=c.get("latitude"),
                longitude=c.get("longitude"),
                geocode_status=c.get("geocode_status", "pending"),
                discovery_source=c.get("discovery_source"),
                discovery_keyword=c.get("discovery_keyword"),
                emails=c.get("emails"),
                website_text=c.get("website_text"),
                positive_keywords=c.get("positive_keywords"),
                negative_keywords=c.get("negative_keywords"),
                industry_score=c.get("industry_score"),
                project_score=c.get("project_score"),
                company_type_score=c.get("company_type_score"),
                country_score=c.get("country_score"),
                contact_score=c.get("contact_score"),
                total_score=c.get("total_score"),
                priority=c.get("priority"),
                company_type=c.get("company_type"),
                industry=c.get("industry"), customer_type=c.get("customer_type"),
                product_fit_score=c.get("product_fit_score"),
                application_fit_score=c.get("application_fit_score"),
                customer_type_score=c.get("customer_type_score"),
                commercial_probability_score=c.get("commercial_probability_score"),
                technical_fit_score=c.get("technical_fit_score"),
                geographic_score=c.get("geographic_score"),
                credibility_score=c.get("credibility_score"),
                lead_grade=c.get("lead_grade"),
                recommended_products=c.get("recommended_products"),
                likely_use_cases=c.get("likely_use_cases"),
                evidence=c.get("evidence"), sales_angle=c.get("sales_angle"),
                negative_flags=c.get("negative_flags"), confidence=c.get("confidence"),
                recommended_action=c.get("recommended_action"),
                ai_summary=c.get("ai_summary"), sales_hook=c.get("sales_hook"),
                target_position=c.get("target_position"),
                identified_projects=c.get("identified_projects"),
                ai_raw_json=c.get("ai_raw_json"),
                buyer_intent_score=c.get("buyer_intent_score"),
                is_price_inquiry=c.get("is_price_inquiry", 0),
                email_draft=c.get("email_draft"),
                status=c.get("status", "待联系"),
                notes=c.get("notes"),
                scrape_status=c.get("scrape_status"),
                ai_status=c.get("ai_status"), fail_reason=c.get("fail_reason"),
                star_rating=c.get("star_rating", 0),
                first_found_at=_parse_dt(c.get("first_found_at")),
                created_at=_parse_dt(c.get("created_at")),
                analyzed_at=_parse_dt(c.get("analyzed_at")),
                last_email_sent_at=_parse_dt(c.get("last_email_sent_at")),
                follow_up_date=(_parse_dt(c.get("follow_up_date")).date()
                                if _parse_dt(c.get("follow_up_date")) else None),
            )
            src_updated = _parse_dt(c.get("updated_at"))
            if src_updated:
                customer.updated_at = src_updated
            db.add(customer)
            db.flush()
            _merge_imported_emails(db, customer, c)
            if c.get("id"):
                id_map[c["id"]] = customer.id
            stats["customers"] += 1

        # 分批提交 + 进度 + 取消检查
        if idx % BATCH_SIZE == 0:
            db.commit()
            _tick(db, job, idx, len(items))

    db.commit()
    _tick(db, job, len(items), len(items))
    return id_map


def _import_caches(db: Session, imported: dict, stats: dict):
    """搜索缓存 / 官网缓存 / 分析缓存。"""
    # search_cache
    existing_sc = {(r[0], r[1], r[2]) for r in db.query(
        SearchCache.keyword, SearchCache.country, SearchCache.website).all()}
    seen = set()
    sc = 0
    for s in imported.get("search_cache", []):
        key = (s.get("keyword", ""), s.get("country", ""), s.get("website", ""))
        if key in seen or key in existing_sc:
            continue
        seen.add(key)
        db.add(SearchCache(
            keyword=key[0], country=key[1], website=key[2],
            title=s.get("title"), snippet=s.get("snippet"),
            created_at=_parse_dt(s.get("created_at")),
        ))
        sc += 1
    db.commit()
    stats["search_cache"] = sc

    # website_cache
    existing_wc = {r[0] for r in db.query(WebsiteCache.website).all()}
    wc = 0
    for w in imported.get("website_cache", []):
        url = w.get("website", "")
        if not url or url in existing_wc:
            continue
        existing_wc.add(url)
        db.add(WebsiteCache(
            website=url, content=w.get("content"),
            content_hash=w.get("content_hash"),
            last_crawled=_parse_dt(w.get("last_crawled")),
        ))
        wc += 1
    db.commit()
    stats["website_cache"] = wc

    # analysis_cache
    existing_ac = {r[0] for r in db.query(AnalysisCache.website).all()}
    ac = 0
    for a in imported.get("analysis_cache", []):
        url = a.get("website", "")
        if not url or url in existing_ac:
            continue
        existing_ac.add(url)
        db.add(AnalysisCache(
            website=url, content_hash=a.get("content_hash"),
            company_type=a.get("company_type"), summary=a.get("summary"),
            sales_hook=a.get("sales_hook"), target_position=a.get("target_position"),
            analysis_reason=a.get("analysis_reason"),
            identified_projects=a.get("identified_projects"),
            raw_json=a.get("raw_json"),
            created_at=_parse_dt(a.get("created_at")),
        ))
        ac += 1
    db.commit()
    stats["analysis_cache"] = ac


def _import_snapshots(db: Session, imported: dict, id_map: Dict[int, int], stats: dict):
    """分析快照（website_snapshots / analysis_runs / score_snapshots）。"""
    if not id_map:
        stats.update(website_snapshots=0, analysis_runs=0, score_snapshots=0)
        return

    # website_snapshots
    existing = {(r[0], r[1]) for r in db.query(
        WebsiteSnapshot.customer_id, WebsiteSnapshot.content_hash).all()}
    seen = set()
    n = 0
    for s in imported.get("website_snapshots", []):
        target = id_map.get(s.get("customer_id"))
        ch = s.get("content_hash") or ""
        if not target or not ch:
            continue
        key = (target, ch)
        if key in seen or key in existing:
            continue
        seen.add(key)
        db.add(WebsiteSnapshot(
            customer_id=target, website=s.get("website"),
            content=s.get("content"), content_hash=ch,
            scrape_status=s.get("scrape_status"),
            source=s.get("source") or "sync",
            created_at=_parse_dt(s.get("created_at")) or datetime.datetime.utcnow(),
        ))
        n += 1
    db.commit()
    stats["website_snapshots"] = n

    # analysis_runs
    existing = {(r[0], r[1], r[2]) for r in db.query(
        AnalysisRun.customer_id, AnalysisRun.created_at, AnalysisRun.status).all()}
    seen = set()
    n = 0
    for r in imported.get("analysis_runs", []):
        target = id_map.get(r.get("customer_id"))
        if not target:
            continue
        created = _parse_dt(r.get("created_at"))
        key = (target, created, r.get("status") or "success")
        if key in seen or key in existing:
            continue
        seen.add(key)
        db.add(AnalysisRun(
            customer_id=target, website_snapshot_id=None,
            content_hash=r.get("content_hash"), provider=r.get("provider"),
            model=r.get("model"), status=r.get("status") or "success",
            company_type=r.get("company_type"), summary=r.get("summary"),
            sales_hook=r.get("sales_hook"), target_position=r.get("target_position"),
            identified_projects=r.get("identified_projects"),
            analysis_reason=r.get("analysis_reason"),
            buyer_intent_score=r.get("buyer_intent_score"),
            is_price_inquiry=r.get("is_price_inquiry"),
            address_city=r.get("address_city"),
            needs_identified=r.get("needs_identified"),
            product_match=r.get("product_match"), raw_json=r.get("raw_json"),
            error_message=r.get("error_message"),
            customer_type=r.get("customer_type"), industry=r.get("industry"),
            total_score=r.get("total_score"), lead_grade=r.get("lead_grade"),
            recommended_action=r.get("recommended_action"),
            product_fit_score=r.get("product_fit_score"),
            application_fit_score=r.get("application_fit_score"),
            customer_type_score=r.get("customer_type_score"),
            commercial_probability_score=r.get("commercial_probability_score"),
            technical_fit_score=r.get("technical_fit_score"),
            geographic_score=r.get("geographic_score"),
            credibility_score=r.get("credibility_score"),
            recommended_products=r.get("recommended_products"),
            likely_use_cases=r.get("likely_use_cases"), evidence=r.get("evidence"),
            sales_angle=r.get("sales_angle"), negative_flags=r.get("negative_flags"),
            confidence=r.get("confidence"),
            created_at=created or datetime.datetime.utcnow(),
        ))
        n += 1
    db.commit()
    stats["analysis_runs"] = n

    # score_snapshots
    existing = {(r[0], r[1], r[2]) for r in db.query(
        ScoreSnapshot.customer_id, ScoreSnapshot.created_at, ScoreSnapshot.total_score).all()}
    seen = set()
    n = 0
    for s in imported.get("score_snapshots", []):
        target = id_map.get(s.get("customer_id"))
        if not target:
            continue
        created = _parse_dt(s.get("created_at"))
        key = (target, created, s.get("total_score"))
        if key in seen or key in existing:
            continue
        seen.add(key)
        db.add(ScoreSnapshot(
            customer_id=target, analysis_run_id=None,
            industry_score=s.get("industry_score"), project_score=s.get("project_score"),
            company_type_score=s.get("company_type_score"),
            country_score=s.get("country_score"), contact_score=s.get("contact_score"),
            total_score=s.get("total_score"), priority=s.get("priority"),
            product_fit_score=s.get("product_fit_score"),
            application_fit_score=s.get("application_fit_score"),
            customer_type_score=s.get("customer_type_score"),
            commercial_probability_score=s.get("commercial_probability_score"),
            technical_fit_score=s.get("technical_fit_score"),
            geographic_score=s.get("geographic_score"),
            credibility_score=s.get("credibility_score"),
            lead_grade=s.get("lead_grade"), recommended_action=s.get("recommended_action"),
            negative_flags=s.get("negative_flags"),
            created_at=created or datetime.datetime.utcnow(),
        ))
        n += 1
    db.commit()
    stats["score_snapshots"] = n


def _import_relations(db: Session, imported: dict, id_map: Dict[int, int], stats: dict):
    """V7.0 关联数据（社交/状态历史/待办/黑名单/发信记录/草稿/回复邮件）。"""
    # 社交主页
    existing = {(r[0], r[1], r[2], r[3]) for r in db.query(
        CustomerSocialProfile.customer_id, CustomerSocialProfile.platform,
        CustomerSocialProfile.profile_type, CustomerSocialProfile.profile_url).all()}
    seen = set()
    n = 0
    for sp in imported.get("social_profiles", []):
        target = id_map.get(sp.get("customer_id"))
        url = sp.get("profile_url")
        if not target or not url:
            continue
        key = (target, sp.get("platform") or "linkedin", sp.get("profile_type") or "company", url)
        if key in seen or key in existing:
            continue
        seen.add(key)
        db.add(CustomerSocialProfile(
            customer_id=target, platform=key[1], profile_type=key[2], profile_url=url,
            vanity_name=sp.get("vanity_name"), external_id=sp.get("external_id"),
            display_name=sp.get("display_name"), website_url=sp.get("website_url"),
            logo_url=sp.get("logo_url"), location_json=sp.get("location_json"),
            staff_count_range=sp.get("staff_count_range"),
            source=sp.get("source") or "sync", confidence=sp.get("confidence") or 0.0,
            is_verified=sp.get("is_verified") or 0,
            last_fetched_at=_parse_dt(sp.get("last_fetched_at")),
            raw_json=sp.get("raw_json"), created_by_user_id=sp.get("created_by_user_id"),
            created_at=_parse_dt(sp.get("created_at")) or datetime.datetime.utcnow(),
        ))
        n += 1
    db.commit()
    stats["social_profiles"] = n

    # 状态历史
    existing = {(r[0], r[1], r[2], r[3], r[4]) for r in db.query(
        CustomerStatusHistory.customer_id, CustomerStatusHistory.old_status,
        CustomerStatusHistory.new_status, CustomerStatusHistory.trigger,
        CustomerStatusHistory.created_at).all()}
    seen = set()
    n = 0
    for h in imported.get("status_history", []):
        target = id_map.get(h.get("customer_id"))
        if not target:
            continue
        created = _parse_dt(h.get("created_at"))
        key = (target, h.get("old_status"), h.get("new_status"), h.get("trigger") or "manual", created)
        if key in seen or key in existing:
            continue
        seen.add(key)
        db.add(CustomerStatusHistory(
            customer_id=target, old_status=h.get("old_status"),
            new_status=h.get("new_status"), trigger=h.get("trigger") or "manual",
            source_message_id=None, source_task_id=None, note=h.get("note"),
            created_by_user_id=h.get("created_by_user_id"),
            created_at=created or datetime.datetime.utcnow(),
        ))
        n += 1
    db.commit()
    stats["status_history"] = n

    # 跟进待办
    existing = {(r[0], r[1], r[2], r[3]) for r in db.query(
        CustomerTodo.customer_id, CustomerTodo.todo_type,
        CustomerTodo.summary, CustomerTodo.created_at).all()}
    seen = set()
    n = 0
    for t in imported.get("todos", []):
        target = id_map.get(t.get("customer_id"))
        if not target:
            continue
        created = _parse_dt(t.get("created_at"))
        key = (target, t.get("todo_type") or "respond", t.get("summary"), created)
        if key in seen or key in existing:
            continue
        seen.add(key)
        db.add(CustomerTodo(
            customer_id=target, message_id=None,
            todo_type=t.get("todo_type") or "respond", summary=t.get("summary"),
            details_json=t.get("details_json"), priority=t.get("priority") or 2,
            status=t.get("status") or "open", assignee_user_id=t.get("assignee_user_id"),
            created_at=created or datetime.datetime.utcnow(),
            updated_at=_parse_dt(t.get("updated_at")) or datetime.datetime.utcnow(),
            done_at=_parse_dt(t.get("done_at")),
        ))
        n += 1
    db.commit()
    stats["todos"] = n

    # 黑名单
    bl_emails = {r[0] for r in db.query(UnsubscribeBlacklist.email).all() if r[0]}
    bl_domains = {r[0] for r in db.query(UnsubscribeBlacklist.domain).all() if r[0]}
    n = 0
    for b in imported.get("blacklist", []):
        email = (b.get("email") or "").strip().lower() or None
        domain = (b.get("domain") or "").strip().lower() or None
        if not email and not domain:
            continue
        if (email and email in bl_emails) or (domain and domain in bl_domains):
            continue
        if email:
            bl_emails.add(email)
        if domain:
            bl_domains.add(domain)
        db.add(UnsubscribeBlacklist(
            email=email, domain=domain, reason=b.get("reason") or "manual",
            source=b.get("source"), source_message_id=b.get("source_message_id"),
            note=b.get("note"), created_by_user_id=b.get("created_by_user_id"),
            created_at=_parse_dt(b.get("created_at")) or datetime.datetime.utcnow(),
        ))
        n += 1
    db.commit()
    stats["blacklist"] = n

    # 发信记录
    existing = {(r[0], r[1], r[2], r[3]) for r in db.query(
        CustomerEmailActivity.mail_account_id, CustomerEmailActivity.provider,
        CustomerEmailActivity.provider_message_id, CustomerEmailActivity.matched_domain).all()}
    seen = set()
    n = 0
    for a in imported.get("email_activities", []):
        target = id_map.get(a.get("customer_id"))
        if not target:
            continue
        key = (a.get("mail_account_id"), a.get("provider") or "gmail",
               a.get("provider_message_id"), a.get("matched_domain"))
        if key in seen or key in existing:
            continue
        seen.add(key)
        db.add(CustomerEmailActivity(
            customer_id=target, mail_account_id=a.get("mail_account_id"),
            provider=key[1], provider_message_id=a.get("provider_message_id") or "",
            internet_message_id=a.get("internet_message_id"), thread_id=a.get("thread_id"),
            from_address=a.get("from_address"), to_addresses_json=a.get("to_addresses_json"),
            cc_addresses_json=a.get("cc_addresses_json"), subject=a.get("subject"),
            sent_at=_parse_dt(a.get("sent_at")), matched_domain=a.get("matched_domain"),
            match_type=a.get("match_type") or "exact_domain", snippet=a.get("snippet"),
            raw_metadata_json=a.get("raw_metadata_json"), is_ignored=a.get("is_ignored") or 0,
            created_at=_parse_dt(a.get("created_at")) or datetime.datetime.utcnow(),
        ))
        n += 1
    db.commit()
    stats["email_activities"] = n

    # 外联草稿
    existing = {(r[0], r[1], r[2]) for r in db.query(
        OutreachDraft.customer_id, OutreachDraft.subject, OutreachDraft.created_at).all()}
    seen = set()
    n = 0
    for d in imported.get("outreach_drafts", []):
        target = id_map.get(d.get("customer_id"))
        if not target:
            continue
        created = _parse_dt(d.get("created_at"))
        key = (target, d.get("subject"), created)
        if key in seen or key in existing:
            continue
        seen.add(key)
        db.add(OutreachDraft(
            customer_id=target, sender_account_id=None,
            recipient_email=d.get("recipient_email"), recipient_name=d.get("recipient_name"),
            subject=d.get("subject") or "", body_text=d.get("body_text") or "",
            language=d.get("language") or "en", tone=d.get("tone"),
            generation_run_id=None, prompt_template_id=None, prompt_version_id=None,
            model=d.get("model"), facts_used_json=d.get("facts_used_json"),
            risk_flags_json=d.get("risk_flags_json"), status=d.get("status") or "draft",
            human_edited=d.get("human_edited") or 0, review_note=d.get("review_note"),
            reviewed_by_user_id=d.get("reviewed_by_user_id"),
            reviewed_at=_parse_dt(d.get("reviewed_at")),
            approved_at=_parse_dt(d.get("approved_at")),
            created_by_user_id=d.get("created_by_user_id"),
            created_at=created or datetime.datetime.utcnow(),
        ))
        n += 1
    db.commit()
    stats["outreach_drafts"] = n

    # 回复邮件元数据
    existing = {(r[0], r[1], r[2]) for r in db.query(
        MailMessage.provider, MailMessage.mail_account_id, MailMessage.provider_message_id).all()}
    seen = set()
    n = 0
    for m in imported.get("mail_messages", []):
        key = (m.get("provider") or "imap", m.get("mail_account_id"), m.get("provider_message_id"))
        if not key[2] or key in seen or key in existing:
            continue
        seen.add(key)
        db.add(MailMessage(
            provider=key[0], provider_message_id=key[2], thread_id=m.get("thread_id"),
            mail_account_id=m.get("mail_account_id"),
            customer_id=id_map.get(m.get("customer_id")),
            direction=m.get("direction") or "in", from_address=m.get("from_address"),
            to_addresses_json=m.get("to_addresses_json"), subject=m.get("subject"),
            sent_at=_parse_dt(m.get("sent_at")), received_at=_parse_dt(m.get("received_at")),
            snippet=m.get("snippet"), classification=m.get("classification"),
            classification_confidence=m.get("classification_confidence"),
            classification_json=m.get("classification_json"),
            matched_domain=m.get("matched_domain"), is_handled=m.get("is_handled") or 0,
            is_ignored=m.get("is_ignored") or 0,
            created_at=_parse_dt(m.get("created_at")) or datetime.datetime.utcnow(),
            body_text_object_id=m.get("body_text_object_id"),
            raw_mime_object_id=m.get("raw_mime_object_id"),
        ))
        n += 1
    db.commit()
    stats["mail_messages"] = n


# ═══════════════════════════════════════════════════════════════
# 主入口：Worker handler 调用
# ═══════════════════════════════════════════════════════════════

def run_import_job(db: Session, task: AutomationTask) -> Dict[str, Any]:
    """执行一个导入任务（分阶段 + 分批 commit + 协作式取消）。

    由 task_handlers.handle_sync_import 调用；异常由 runner 分类处理。
    """
    payload = {}
    if task.payload_json:
        try:
            payload = json.loads(task.payload_json)
        except (json.JSONDecodeError, TypeError):
            pass
    file_path = payload.get("file_path")
    if not file_path:
        raise FatalTaskError("任务缺少 file_path", code="bad_payload")

    job = get_job_by_task(db, task.id)
    if job is None:
        raise FatalTaskError("找不到导入任务记录", code="job_missing")

    stats: Dict[str, Any] = {}

    def persist_stats():
        job.stats_json = json.dumps(stats, ensure_ascii=False)
        db.commit()

    try:
        # 阶段 1：解析
        _set_phase(db, job, PHASE_PARSING, 1)
        data = _load_payload(file_path)
        imported = data.get("data", {}) or {}
        _tick(db, job, 1, 1)
        persist_stats()

        # 阶段 2：客户（分批）
        _set_phase(db, job, PHASE_CUSTOMERS, len(imported.get("customers", [])))
        id_map = _import_customers(db, job, imported, stats)
        persist_stats()

        # 阶段 3：搜索任务 + 缓存
        _set_phase(db, job, PHASE_CACHE, 1)
        _import_tasks(db, imported, stats)
        _import_caches(db, imported, stats)
        _tick(db, job, 1, 1)
        persist_stats()

        # 阶段 4：快照
        _set_phase(db, job, PHASE_SNAPSHOTS, 1)
        _import_snapshots(db, imported, id_map, stats)
        _tick(db, job, 1, 1)
        persist_stats()

        # 阶段 5：关联数据
        _set_phase(db, job, PHASE_RELATIONS, 1)
        _import_relations(db, imported, id_map, stats)
        _tick(db, job, 1, 1)
        persist_stats()

        # 完成
        job.phase = PHASE_DONE
        job.progress_pct = 100
        job.processed = job.total
        job.finished_at = datetime.datetime.utcnow()
        job.stats_json = json.dumps(stats, ensure_ascii=False)
        db.commit()
        logger.info("导入任务 %s 完成: %s", job.id, stats)

        # 导入完成后清理上传文件（失败/取消保留，便于重试）
        try:
            if os.path.exists(file_path):
                os.remove(file_path)
        except OSError:
            pass

        return {"job_id": job.id, "stats": stats}

    except ImportCancelled:
        job.phase = PHASE_CANCELLED
        job.finished_at = datetime.datetime.utcnow()
        job.stats_json = json.dumps(stats, ensure_ascii=False)
        db.commit()
        logger.info("导入任务 %s 被取消", job.id)
        # 取消不算失败，正常结束任务
        return {"job_id": job.id, "cancelled": True, "stats": stats}
