"""
数据同步 API 路由
支持多设备间通过网盘/USB 导出导入客户数据
V3.2.6: 新增备份/恢复功能（网页端一键操作）
从 routes.py 拆分（V2.8 重构）
"""
import datetime
import json
import os
import shutil
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session

from app.database import get_db, Customer, SearchTask, SearchCache, WebsiteCache, AnalysisCache
from app.auth import require_admin
from app.services.deduplication import find_existing_customer
from app.services.customer_email_service import upsert_customer_email

router = APIRouter(tags=["sync"])

# ─── 备份目录配置 ───
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
BACKUP_DIR = PROJECT_ROOT / "backups"

# V5.3：导出瘦身参数
# standard 模式（默认）：缓存数据限量导出 + 排除可重建的官网原文（大幅减小文件）
# full 模式：完整导出全部缓存与官网原文（文件可达几十 MB）
CACHE_EXPORT_LIMIT = int(os.environ.get("SYNC_CACHE_EXPORT_LIMIT", "2000"))


def _ensure_backup_dir():
    """确保备份目录存在"""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    return BACKUP_DIR


def _get_db_path():
    """获取数据库文件路径"""
    # 默认数据库是 app/customers.db 或环境变量指定的其他路径
    db_url = os.environ.get("DATABASE_URL", "").strip()
    if db_url and db_url.startswith("sqlite:///"):
        # 提取 SQLite 文件路径
        rel_path = db_url[10:]  # 去掉 "sqlite:///"
        return PROJECT_ROOT / rel_path
    return PROJECT_ROOT / "app" / "customers.db"


@router.get("/sync/export")
def export_all_data(
    mode: str = Query("standard", description="导出模式: standard(瘦身,默认)/full(完整含缓存原文)"),
    db: Session = Depends(get_db),
    admin=Depends(require_admin),
):
    """
    导出数据为 JSON（多设备同步）

    - standard（默认，V5.3 瘦身）：
      · website_cache 不导出官网原文 content（可重建数据，体积最大头）
      · 三类缓存各限量导出最近 N 条（默认 2000，可用 SYNC_CACHE_EXPORT_LIMIT 调整）
    - full：完整导出全部缓存与官网原文（文件较大，导入可能超时）
    """
    # 客户数据（V5.3 阶段3：standard 模式排除大字段 website_text/ai_raw_json，
    # 已由快照表（website_snapshots/analysis_runs）承接并单独导出）
    full_mode = mode == "full"
    customers = db.query(Customer).order_by(Customer.id).all()
    customers_data = []
    for c in customers:
        # V5.1：导出结构化邮箱记录
        email_records = []
        for r in c.email_records:
            email_records.append({
                "email": r.email,
                "source": r.source or "manual",
                "source_detail": r.source_detail,
                "verification": r.verification,
                "is_primary": bool(r.is_primary),
                "notes": r.notes,
                # V7.0：补齐联系人详情（手动在客户档案中添加的姓名/职位/电话/LinkedIn 等）
                "first_name": r.first_name,
                "last_name": r.last_name,
                "position": r.position,
                "department": r.department,
                "phone": r.phone,
                "linkedin": r.linkedin,
                "score": r.score,
                "created_by_user_id": r.created_by_user_id,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "updated_at": r.updated_at.isoformat() if getattr(r, "updated_at", None) else None,
            })
        entry = {
            "id": c.id,
            "company_name": c.company_name,
            "website": c.website,
            "country": c.country,
            # V7.0：城市/经纬度（地图手工标注）
            "city": c.city,
            "latitude": c.latitude,
            "longitude": c.longitude,
            "geocode_status": c.geocode_status,
            "updated_at": c.updated_at.isoformat() if getattr(c, "updated_at", None) else None,
            "discovery_source": c.discovery_source,
            "discovery_keyword": c.discovery_keyword,
            "first_found_at": c.first_found_at.isoformat() if c.first_found_at else None,
            "emails": c.emails,
            "customer_emails": email_records,
            "positive_keywords": c.positive_keywords,
            "negative_keywords": c.negative_keywords,
            "industry_score": c.industry_score,
            "project_score": c.project_score,
            "company_type_score": c.company_type_score,
            "country_score": c.country_score,
            "contact_score": c.contact_score,
            "total_score": c.total_score,
            "priority": c.priority,
            "company_type": c.company_type,
            # V6.0 Robotics Lead Qualification
            "industry": c.industry,
            "customer_type": c.customer_type,
            "product_fit_score": c.product_fit_score,
            "application_fit_score": c.application_fit_score,
            "customer_type_score": c.customer_type_score,
            "commercial_probability_score": c.commercial_probability_score,
            "technical_fit_score": c.technical_fit_score,
            "geographic_score": c.geographic_score,
            "credibility_score": c.credibility_score,
            "lead_grade": c.lead_grade,
            "recommended_products": c.recommended_products,
            "likely_use_cases": c.likely_use_cases,
            "evidence": c.evidence,
            "sales_angle": c.sales_angle,
            "negative_flags": c.negative_flags,
            "confidence": c.confidence,
            "recommended_action": c.recommended_action,
            "ai_summary": c.ai_summary,
            "sales_hook": c.sales_hook,
            "target_position": c.target_position,
            "identified_projects": c.identified_projects,
            "buyer_intent_score": c.buyer_intent_score,
            "is_price_inquiry": c.is_price_inquiry,
            "email_draft": c.email_draft,
            "status": c.status,
            "follow_up_date": c.follow_up_date.isoformat() if c.follow_up_date else None,
            "notes": c.notes,
            "last_email_sent_at": c.last_email_sent_at.isoformat() if c.last_email_sent_at else None,
            "scrape_status": c.scrape_status,
            "ai_status": c.ai_status,
            "fail_reason": c.fail_reason,
            "star_rating": c.star_rating,
            "created_at": c.created_at.isoformat() if c.created_at else None,
            "analyzed_at": c.analyzed_at.isoformat() if c.analyzed_at else None,
        }
        if full_mode:
            # full 模式才导出客户大字段（standard 模式从快照表承接，省体积）
            entry["website_text"] = c.website_text
            entry["ai_raw_json"] = c.ai_raw_json
        customers_data.append(entry)

    # 搜索任务
    tasks = db.query(SearchTask).order_by(SearchTask.id).all()
    tasks_data = []
    for t in tasks:
        tasks_data.append({
            "id": t.id,
            "country": t.country,
            "keyword": t.keyword,
            "expanded_keywords": t.expanded_keywords,
            "search_depth": t.search_depth,
            "status": t.status,
            "found_websites": t.found_websites,
            "analyzed_companies": t.analyzed_companies,
            "new_companies": t.new_companies,
            "current_keyword_index": t.current_keyword_index,
            "error_message": t.error_message,
            "created_at": t.created_at.isoformat() if t.created_at else None,
            "finished_at": t.finished_at.isoformat() if t.finished_at else None,
            "task_log": t.task_log,
        })

    # 缓存数据（提升同步后搜索效率；V5.3 standard 模式限量导出）
    full_mode = mode == "full"

    search_cache = db.query(SearchCache)
    if not full_mode:
        search_cache = search_cache.order_by(SearchCache.id.desc()).limit(CACHE_EXPORT_LIMIT)
    search_cache = search_cache.all()
    search_cache_data = []
    for s in search_cache:
        search_cache_data.append({
            "keyword": s.keyword,
            "country": s.country,
            "website": s.website,
            "title": s.title,
            "snippet": s.snippet,
            "created_at": s.created_at.isoformat() if s.created_at else None,
        })

    website_cache = (
        db.query(WebsiteCache)
        .order_by(WebsiteCache.last_crawled.desc().nullslast())
        .limit(CACHE_EXPORT_LIMIT if not full_mode else None)
        .all()
    )
    website_cache_data = []
    for w in website_cache:
        entry = {
            "website": w.website,
            "content_hash": w.content_hash,
            "last_crawled": w.last_crawled.isoformat() if w.last_crawled else None,
        }
        if full_mode:
            # full 模式才导出官网原文（standard 模式可重建，省体积）
            entry["content"] = w.content
        website_cache_data.append(entry)

    analysis_cache = (
        db.query(AnalysisCache)
        .order_by(AnalysisCache.id.desc())
        .limit(CACHE_EXPORT_LIMIT if not full_mode else None)
        .all()
    )
    analysis_cache_data = []
    for a in analysis_cache:
        analysis_cache_data.append({
            "website": a.website,
            "content_hash": a.content_hash,
            "company_type": a.company_type,
            "summary": a.summary,
            "sales_hook": a.sales_hook,
            "target_position": a.target_position,
            "analysis_reason": a.analysis_reason,
            "identified_projects": a.identified_projects,
            "raw_json": a.raw_json,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        })

    # V5.3 阶段3：导出智能分析快照（客户大字段的承接表，standard 模式限量）
    from app.database import WebsiteSnapshot, AnalysisRun, ScoreSnapshot

    def _safe_dt(value):
        return value.isoformat() if value else None

    snapshots_data = []
    for s in (
        db.query(WebsiteSnapshot)
        .order_by(WebsiteSnapshot.id.desc())
        .limit(CACHE_EXPORT_LIMIT if not full_mode else None)
        .all()
    ):
        snapshots_data.append({
            "customer_id": s.customer_id,
            "website": s.website,
            "content": s.content if full_mode else None,  # standard 模式不含官网原文
            "content_hash": s.content_hash,
            "scrape_status": s.scrape_status,
            "source": s.source,
            "created_at": _safe_dt(s.created_at),
        })

    analysis_runs_data = []
    for r in (
        db.query(AnalysisRun)
        .order_by(AnalysisRun.id.desc())
        .limit(CACHE_EXPORT_LIMIT if not full_mode else None)
        .all()
    ):
        analysis_runs_data.append({
            "customer_id": r.customer_id,
            "website_snapshot_id": r.website_snapshot_id,
            "content_hash": r.content_hash,
            "provider": r.provider,
            "model": r.model,
            "status": r.status,
            "company_type": r.company_type,
            "summary": r.summary,
            "sales_hook": r.sales_hook,
            "target_position": r.target_position,
            "identified_projects": r.identified_projects,
            "analysis_reason": r.analysis_reason,
            "buyer_intent_score": r.buyer_intent_score,
            "is_price_inquiry": r.is_price_inquiry,
            "address_city": r.address_city,
            "needs_identified": r.needs_identified,
            "product_match": r.product_match,
            "raw_json": r.raw_json if full_mode else None,  # standard 模式不含原始 JSON
            "error_message": r.error_message,
            # V6.0 Robotics Lead Qualification
            "customer_type": r.customer_type,
            "industry": r.industry,
            "total_score": r.total_score,
            "lead_grade": r.lead_grade,
            "recommended_action": r.recommended_action,
            "product_fit_score": r.product_fit_score,
            "application_fit_score": r.application_fit_score,
            "customer_type_score": r.customer_type_score,
            "commercial_probability_score": r.commercial_probability_score,
            "technical_fit_score": r.technical_fit_score,
            "geographic_score": r.geographic_score,
            "credibility_score": r.credibility_score,
            "recommended_products": r.recommended_products,
            "likely_use_cases": r.likely_use_cases,
            "evidence": r.evidence,
            "sales_angle": r.sales_angle,
            "negative_flags": r.negative_flags,
            "confidence": r.confidence,
            "created_at": _safe_dt(r.created_at),
        })

    score_snapshots_data = []
    for s in (
        db.query(ScoreSnapshot)
        .order_by(ScoreSnapshot.id.desc())
        .limit(CACHE_EXPORT_LIMIT if not full_mode else None)
        .all()
    ):
        score_snapshots_data.append({
            "customer_id": s.customer_id,
            "analysis_run_id": s.analysis_run_id,
            "industry_score": s.industry_score,
            "project_score": s.project_score,
            "company_type_score": s.company_type_score,
            "country_score": s.country_score,
            "contact_score": s.contact_score,
            "total_score": s.total_score,
            "priority": s.priority,
            # V6.0 Robotics 7 维快照
            "product_fit_score": s.product_fit_score,
            "application_fit_score": s.application_fit_score,
            "customer_type_score": s.customer_type_score,
            "commercial_probability_score": s.commercial_probability_score,
            "technical_fit_score": s.technical_fit_score,
            "geographic_score": s.geographic_score,
            "credibility_score": s.credibility_score,
            "lead_grade": s.lead_grade,
            "recommended_action": s.recommended_action,
            "negative_flags": s.negative_flags,
            "created_at": _safe_dt(s.created_at),
        })

    # ── V7.0：用户手工维护的关联数据（全量导出，不受缓存限量影响）──
    from app.database import (
        CustomerSocialProfile, CustomerStatusHistory, CustomerTodo,
        UnsubscribeBlacklist, CustomerEmailActivity, OutreachDraft,
        MailMessage,
    )

    # 社交主页（LinkedIn 公司主页候选/确认）
    social_profiles_data = []
    for sp in db.query(CustomerSocialProfile).order_by(CustomerSocialProfile.id).all():
        social_profiles_data.append({
            "customer_id": sp.customer_id,
            "platform": sp.platform,
            "profile_type": sp.profile_type,
            "profile_url": sp.profile_url,
            "vanity_name": sp.vanity_name,
            "external_id": sp.external_id,
            "display_name": sp.display_name,
            "website_url": sp.website_url,
            "logo_url": sp.logo_url,
            "location_json": sp.location_json,
            "staff_count_range": sp.staff_count_range,
            "source": sp.source,
            "confidence": sp.confidence,
            "is_verified": sp.is_verified,
            "last_fetched_at": _safe_dt(sp.last_fetched_at),
            "raw_json": sp.raw_json if full_mode else None,
            "created_by_user_id": sp.created_by_user_id,
            "created_at": _safe_dt(sp.created_at),
            "updated_at": _safe_dt(getattr(sp, "updated_at", None)),
        })

    # 状态变更历史（人工/自动状态流转审计）
    status_history_data = []
    for h in db.query(CustomerStatusHistory).order_by(CustomerStatusHistory.id).all():
        status_history_data.append({
            "customer_id": h.customer_id,
            "old_status": h.old_status,
            "new_status": h.new_status,
            "trigger": h.trigger,
            "source_message_id": h.source_message_id,
            "source_task_id": h.source_task_id,
            "note": h.note,
            "created_by_user_id": h.created_by_user_id,
            "created_at": _safe_dt(h.created_at),
        })

    # 跟进待办（回复中心动作待办）
    todos_data = []
    for t in db.query(CustomerTodo).order_by(CustomerTodo.id).all():
        todos_data.append({
            "customer_id": t.customer_id,
            "message_id": t.message_id,
            "todo_type": t.todo_type,
            "summary": t.summary,
            "details_json": t.details_json,
            "priority": t.priority,
            "status": t.status,
            "assignee_user_id": t.assignee_user_id,
            "created_at": _safe_dt(t.created_at),
            "updated_at": _safe_dt(t.updated_at),
            "done_at": _safe_dt(t.done_at),
        })

    # 退订/禁止联系名单（全局，按 email/domain 去重）
    blacklist_data = []
    for b in db.query(UnsubscribeBlacklist).order_by(UnsubscribeBlacklist.id).all():
        blacklist_data.append({
            "email": b.email,
            "domain": b.domain,
            "reason": b.reason,
            "source": b.source,
            "source_message_id": b.source_message_id,
            "note": b.note,
            "created_by_user_id": b.created_by_user_id,
            "created_at": _safe_dt(b.created_at),
        })

    # 发信记录（Gmail/Himalaya 检测到的已发邮件）
    activities_data = []
    for a in db.query(CustomerEmailActivity).order_by(CustomerEmailActivity.id).all():
        activities_data.append({
            "customer_id": a.customer_id,
            "mail_account_id": a.mail_account_id,
            "provider": a.provider,
            "provider_message_id": a.provider_message_id,
            "internet_message_id": a.internet_message_id,
            "thread_id": a.thread_id,
            "from_address": a.from_address,
            "to_addresses_json": a.to_addresses_json,
            "cc_addresses_json": a.cc_addresses_json,
            "subject": a.subject,
            "sent_at": _safe_dt(a.sent_at),
            "matched_domain": a.matched_domain,
            "match_type": a.match_type,
            "snippet": a.snippet,
            "raw_metadata_json": a.raw_metadata_json,
            "is_ignored": a.is_ignored,
            "created_at": _safe_dt(a.created_at),
        })

    # 外联草稿（人工审核/编辑过的开发信草稿，含 subject/body）
    drafts_data = []
    for d in db.query(OutreachDraft).order_by(OutreachDraft.id).all():
        drafts_data.append({
            "customer_id": d.customer_id,
            "sender_account_id": d.sender_account_id,
            "recipient_email": d.recipient_email,
            "recipient_name": d.recipient_name,
            "subject": d.subject,
            "body_text": d.body_text,
            "language": d.language,
            "tone": d.tone,
            "generation_run_id": d.generation_run_id,
            "prompt_template_id": d.prompt_template_id,
            "prompt_version_id": d.prompt_version_id,
            "model": d.model,
            "facts_used_json": d.facts_used_json,
            "risk_flags_json": d.risk_flags_json,
            "status": d.status,
            "human_edited": d.human_edited,
            "review_note": d.review_note,
            "reviewed_by_user_id": d.reviewed_by_user_id,
            "reviewed_at": _safe_dt(d.reviewed_at),
            "approved_at": _safe_dt(d.approved_at),
            "created_by_user_id": d.created_by_user_id,
            "created_at": _safe_dt(d.created_at),
            "updated_at": _safe_dt(d.updated_at),
        })

    # 回复邮件元数据（正文/原文外置对象存储，此处仅导出元数据与分类结果）
    # standard 模式限量，full 全量
    _mail_q = db.query(MailMessage).order_by(MailMessage.id.desc())
    if not full_mode:
        _mail_q = _mail_q.limit(CACHE_EXPORT_LIMIT)
    mail_messages_data = []
    for m in _mail_q.all():
        mail_messages_data.append({
            "provider": m.provider,
            "provider_message_id": m.provider_message_id,
            "thread_id": m.thread_id,
            "mail_account_id": m.mail_account_id,
            "customer_id": m.customer_id,
            "direction": m.direction,
            "from_address": m.from_address,
            "to_addresses_json": m.to_addresses_json,
            "subject": m.subject,
            "sent_at": _safe_dt(m.sent_at),
            "received_at": _safe_dt(m.received_at),
            "snippet": m.snippet,
            "classification": m.classification,
            "classification_confidence": m.classification_confidence,
            "classification_json": m.classification_json,
            "matched_domain": m.matched_domain,
            "is_handled": m.is_handled,
            "is_ignored": m.is_ignored,
            "created_at": _safe_dt(m.created_at),
            # 正文外置对象键：full 模式导出对象键（导入端不重建对象内容，仅保留元数据关联）
            "body_text_object_id": m.body_text_object_id,
            "raw_mime_object_id": m.raw_mime_object_id,
        })

    return {
        "exported_at": datetime.datetime.utcnow().isoformat(),
        "version": "3.0",
        "mode": mode,
        "stats": {
            "customers": len(customers_data),
            "search_tasks": len(tasks_data),
            "search_cache": len(search_cache_data),
            "website_cache": len(website_cache_data),
            "analysis_cache": len(analysis_cache_data),
            "website_snapshots": len(snapshots_data),
            "analysis_runs": len(analysis_runs_data),
            "score_snapshots": len(score_snapshots_data),
            # V7.0 新增关联数据
            "social_profiles": len(social_profiles_data),
            "status_history": len(status_history_data),
            "todos": len(todos_data),
            "blacklist": len(blacklist_data),
            "email_activities": len(activities_data),
            "outreach_drafts": len(drafts_data),
            "mail_messages": len(mail_messages_data),
            "truncated_cache": not full_mode,
        },
        "data": {
            "customers": customers_data,
            "search_tasks": tasks_data,
            "search_cache": search_cache_data,
            "website_cache": website_cache_data,
            "analysis_cache": analysis_cache_data,
            "website_snapshots": snapshots_data,
            "analysis_runs": analysis_runs_data,
            "score_snapshots": score_snapshots_data,
            # V7.0 新增关联数据
            "social_profiles": social_profiles_data,
            "status_history": status_history_data,
            "todos": todos_data,
            "blacklist": blacklist_data,
            "email_activities": activities_data,
            "outreach_drafts": drafts_data,
            "mail_messages": mail_messages_data,
        },
    }


def _parse_dt(value):
    """安全解析 ISO 时间字符串；无效返回 None。"""
    if not value:
        return None
    if isinstance(value, datetime.datetime):
        return value
    try:
        return datetime.datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None


# 同步时「谁新听谁的」要比对的手工维护字段（这些是用户在客户档案里改的）
_MANUAL_FIELDS = (
    "status", "follow_up_date", "notes", "star_rating", "email_draft",
    "last_email_sent_at", "buyer_intent_score", "is_price_inquiry",
    "city", "latitude", "longitude", "geocode_status",
)


def _merge_existing_customer(db: Session, existing: Customer, c_data: dict) -> dict:
    """V7.0：已存在客户的合并——按 updated_at「谁新听谁的」。

    返回 {"overwrite": bool, "fields_updated": int}，overwrite 表示源端是否更新，
    供邮箱详情合并时决定覆盖还是仅补空。

    规则：
    - 两边都有 updated_at：源 > 目标 → 源覆盖手工字段；否则保留目标。
    - 源无 updated_at（旧版导出 JSON）/目标无 updated_at：视为源更新（导出即权威），
      覆盖手工字段——修复旧版 JSON 导入后手工状态/备注丢失的问题。
    - 仅覆盖"源端有值"的字段，避免用 None 抹掉目标的有效数据。
    """
    src_updated = _parse_dt(c_data.get("updated_at"))
    dst_updated = getattr(existing, "updated_at", None)

    if src_updated and dst_updated:
        overwrite = src_updated > dst_updated
    else:
        # 任一侧缺少时间戳：以导出文件为准（用户主动导入 = 期望恢复手工数据）
        overwrite = True

    fields_updated = 0
    if overwrite:
        for field in _MANUAL_FIELDS:
            src_val = c_data.get(field)
            if src_val in (None, ""):
                continue
            # 日期/时间字段需从字符串还原
            if field in ("follow_up_date", "last_email_sent_at") and isinstance(src_val, str):
                parsed = _parse_dt(src_val)
                if parsed is None:
                    continue
                src_val = parsed.date() if field == "follow_up_date" else parsed
            if getattr(existing, field, None) != src_val:
                setattr(existing, field, src_val)
                fields_updated += 1
        # 回写时间戳：让目标库 updated_at 与源对齐（否则 ORM 的 onupdate 会写成"现在"，
        # 导致下次同步误判为本机更新而拒绝源端真正的修改）
        if src_updated:
            existing.updated_at = src_updated

    return {"overwrite": overwrite, "fields_updated": fields_updated}


def _merge_imported_emails(db: Session, customer: Customer, c_data: dict,
                           overwrite: bool = False) -> int:
    """把导出数据中的结构化邮箱记录合并到 CustomerEmail 表（V5.1，V7.0 扩展）

    V7.0：
    - 补齐联系人详情（姓名/职位/电话/LinkedIn/score 等）导入；
    - overwrite=True 时（源端客户更新），用源值覆盖目标已有邮箱的详情字段；
      overwrite=False 时仅补全空字段（保护目标端更新的数据）。
    """
    merged = 0
    for e in c_data.get("customer_emails") or []:
        if not e or not e.get("email"):
            continue
        try:
            contact = {
                "first_name": e.get("first_name"),
                "last_name": e.get("last_name"),
                "position": e.get("position"),
                "department": e.get("department"),
                "phone": e.get("phone"),
                "linkedin": e.get("linkedin"),
                "score": e.get("score"),
                "verification": e.get("verification"),
            }
            # 过滤掉全空 contact，避免 upsert 无意义更新
            contact = {k: v for k, v in contact.items() if v not in (None, "")}
            record = upsert_customer_email(
                db,
                customer.id,
                e["email"],
                source=e.get("source") or "legacy",
                source_detail=e.get("source_detail"),
                notes=e.get("notes"),
                is_primary=bool(e.get("is_primary")),
                contact=contact or None,
            )
            # 覆盖模式：显式写入可覆盖字段（upsert 内部对 contact 仅补全空值，这里强制覆盖）
            if overwrite:
                for field in ("first_name", "last_name", "position", "department",
                              "phone", "linkedin", "notes"):
                    if e.get(field) not in (None, ""):
                        setattr(record, field, e[field])
                if e.get("score") is not None:
                    record.score = int(e["score"])
                if e.get("verification"):
                    record.verification = e["verification"]
                src_updated = _parse_dt(e.get("updated_at"))
                if src_updated:
                    record.updated_at = src_updated
            merged += 1
        except ValueError:
            continue
    return merged


@router.post("/sync/import")
def import_sync_data(
    data: dict,
    db: Session = Depends(get_db),
    admin=Depends(require_admin),
):
    """
    导入同步数据（JSON 格式，由 /sync/export 生成）
    自动去重：已存在的客户按域名/公司名合并，不重复创建
    """
    imported = data.get("data", {})
    if not imported:
        raise HTTPException(status_code=400, detail="数据为空")

    # ── 1. 导入 search_tasks（按业务键去重，V5.3 批量查重提速） ──
    task_count = 0
    existing_task_keys = {
        (r[0], r[1])
        for r in db.query(SearchTask.country, SearchTask.keyword).all()
    }
    for t_data in imported.get("search_tasks", []):
        key = (t_data.get("country", ""), t_data.get("keyword", ""))
        if key in existing_task_keys:
            continue
        existing_task_keys.add(key)
        task = SearchTask(
            country=t_data.get("country", ""),
            keyword=t_data.get("keyword", ""),
            expanded_keywords=t_data.get("expanded_keywords"),
            search_depth=t_data.get("search_depth", 50),
            status=t_data.get("status", "Pending"),
            found_websites=t_data.get("found_websites", 0),
            analyzed_companies=t_data.get("analyzed_companies", 0),
            new_companies=t_data.get("new_companies", 0),
            current_keyword_index=t_data.get("current_keyword_index", 0),
            error_message=t_data.get("error_message"),
            task_log=t_data.get("task_log"),
        )
        if t_data.get("created_at"):
            task.created_at = datetime.datetime.fromisoformat(t_data["created_at"])
        if t_data.get("finished_at"):
            task.finished_at = datetime.datetime.fromisoformat(t_data["finished_at"])
        db.add(task)
        task_count += 1

    # ── 2. 导入 customers（自动去重） ──
    cust_count = 0
    skip_count = 0
    merged_count = 0          # V7.0：已存在客户中手工字段被更新的数量
    customer_id_map = {}      # V5.3 阶段3：源 customer_id → 目标 customer_id（快照表导入用）
    for c_data in imported.get("customers", []):
        existing = find_existing_customer(db, c_data.get("website", ""), c_data.get("company_name", ""))
        if existing:
            skip_count += 1
            # V7.0：按 updated_at「谁新听谁的」合并手工字段（状态/备注/评级/邮箱草稿等）
            merge_info = _merge_existing_customer(db, existing, c_data)
            # 邮箱始终合并；源端更新时用源值覆盖详情，否则仅补全空字段
            _merge_imported_emails(db, existing, c_data, overwrite=merge_info["overwrite"])
            if merge_info["fields_updated"] > 0:
                merged_count += 1
            if c_data.get("id"):
                customer_id_map[c_data["id"]] = existing.id
            continue

        customer = Customer(
            company_name=c_data.get("company_name", ""),
            website=c_data.get("website", ""),
            country=c_data.get("country", ""),
            # V7.0：城市/经纬度/地理编码状态（地图手工标注）
            city=c_data.get("city"),
            latitude=c_data.get("latitude"),
            longitude=c_data.get("longitude"),
            geocode_status=c_data.get("geocode_status", "pending"),
            discovery_source=c_data.get("discovery_source"),
            discovery_keyword=c_data.get("discovery_keyword"),
            emails=c_data.get("emails"),
            website_text=c_data.get("website_text"),
            positive_keywords=c_data.get("positive_keywords"),
            negative_keywords=c_data.get("negative_keywords"),
            industry_score=c_data.get("industry_score"),
            project_score=c_data.get("project_score"),
            company_type_score=c_data.get("company_type_score"),
            country_score=c_data.get("country_score"),
            contact_score=c_data.get("contact_score"),
            total_score=c_data.get("total_score"),
            priority=c_data.get("priority"),
            company_type=c_data.get("company_type"),
            # V6.0 Robotics Lead Qualification
            industry=c_data.get("industry"),
            customer_type=c_data.get("customer_type"),
            product_fit_score=c_data.get("product_fit_score"),
            application_fit_score=c_data.get("application_fit_score"),
            customer_type_score=c_data.get("customer_type_score"),
            commercial_probability_score=c_data.get("commercial_probability_score"),
            technical_fit_score=c_data.get("technical_fit_score"),
            geographic_score=c_data.get("geographic_score"),
            credibility_score=c_data.get("credibility_score"),
            lead_grade=c_data.get("lead_grade"),
            recommended_products=c_data.get("recommended_products"),
            likely_use_cases=c_data.get("likely_use_cases"),
            evidence=c_data.get("evidence"),
            sales_angle=c_data.get("sales_angle"),
            negative_flags=c_data.get("negative_flags"),
            confidence=c_data.get("confidence"),
            recommended_action=c_data.get("recommended_action"),
            ai_summary=c_data.get("ai_summary"),
            sales_hook=c_data.get("sales_hook"),
            target_position=c_data.get("target_position"),
            identified_projects=c_data.get("identified_projects"),
            ai_raw_json=c_data.get("ai_raw_json"),
            buyer_intent_score=c_data.get("buyer_intent_score"),
            is_price_inquiry=c_data.get("is_price_inquiry", 0),
            email_draft=c_data.get("email_draft"),
            status=c_data.get("status", "待联系"),
            follow_up_date=c_data.get("follow_up_date"),
            notes=c_data.get("notes"),
            last_email_sent_at=c_data.get("last_email_sent_at"),
            scrape_status=c_data.get("scrape_status"),
            ai_status=c_data.get("ai_status"),
            fail_reason=c_data.get("fail_reason"),
            star_rating=c_data.get("star_rating", 0),
        )
        if c_data.get("first_found_at"):
            customer.first_found_at = datetime.datetime.fromisoformat(c_data["first_found_at"])
        if c_data.get("created_at"):
            customer.created_at = datetime.datetime.fromisoformat(c_data["created_at"])
        if c_data.get("analyzed_at"):
            customer.analyzed_at = datetime.datetime.fromisoformat(c_data["analyzed_at"])
        if c_data.get("last_email_sent_at"):
            customer.last_email_sent_at = datetime.datetime.fromisoformat(c_data["last_email_sent_at"])
        # V7.0：恢复源端 updated_at（避免 onupdate 写成导入时刻，保证后续同步判定正确）
        src_updated = _parse_dt(c_data.get("updated_at"))
        if src_updated:
            customer.updated_at = src_updated
        # 修复：follow_up_date 导出为 ISO 字符串，Date 列需 date 对象
        if c_data.get("follow_up_date") and isinstance(c_data["follow_up_date"], str):
            _fud = _parse_dt(c_data["follow_up_date"])
            if _fud:
                customer.follow_up_date = _fud.date()

        db.add(customer)
        db.flush()  # 获取 customer.id 供邮箱合并
        # V5.1：导入结构化邮箱记录（同时同步 JSON 视图）
        _merge_imported_emails(db, customer, c_data)
        # V5.3 阶段3：记录源→目标 customer id 映射（快照表导入用）
        if c_data.get("id"):
            customer_id_map[c_data["id"]] = customer.id
        cust_count += 1

    # ── 3. 导入 search_cache（缓存数据，带关键词+国家去重；V5.3 批量查重提速） ──
    sc_count = 0
    existing_sc = {
        (r[0], r[1], r[2])
        for r in db.query(SearchCache.keyword, SearchCache.country, SearchCache.website).all()
    }
    seen_sc = set()
    for s_data in imported.get("search_cache", []):
        key = (s_data.get("keyword", ""), s_data.get("country", ""), s_data.get("website", ""))
        if key in seen_sc or key in existing_sc:
            continue
        seen_sc.add(key)
        entry = SearchCache(
            keyword=s_data.get("keyword", ""),
            country=s_data.get("country", ""),
            website=s_data.get("website", ""),
            title=s_data.get("title"),
            snippet=s_data.get("snippet"),
        )
        if s_data.get("created_at"):
            entry.created_at = datetime.datetime.fromisoformat(s_data["created_at"])
        db.add(entry)
        sc_count += 1

    # ── 4. 导入 website_cache（V5.3 批量查重提速） ──
    wc_count = 0
    existing_wc = {
        r[0] for r in db.query(WebsiteCache.website).all()
    }
    for w_data in imported.get("website_cache", []):
        website = w_data.get("website", "")
        if not website or website in existing_wc:
            continue
        existing_wc.add(website)
        entry = WebsiteCache(
            website=website,
            content=w_data.get("content"),
            content_hash=w_data.get("content_hash"),
        )
        if w_data.get("last_crawled"):
            entry.last_crawled = datetime.datetime.fromisoformat(w_data["last_crawled"])
        db.add(entry)
        wc_count += 1

    # ── 5. 导入 analysis_cache（V5.3 批量查重提速） ──
    ac_count = 0
    existing_ac = {
        r[0] for r in db.query(AnalysisCache.website).all()
    }
    for a_data in imported.get("analysis_cache", []):
        website = a_data.get("website", "")
        if not website or website in existing_ac:
            continue
        existing_ac.add(website)
        entry = AnalysisCache(
            website=website,
            content_hash=a_data.get("content_hash"),
            company_type=a_data.get("company_type"),
            summary=a_data.get("summary"),
            sales_hook=a_data.get("sales_hook"),
            target_position=a_data.get("target_position"),
            analysis_reason=a_data.get("analysis_reason"),
            identified_projects=a_data.get("identified_projects"),
            raw_json=a_data.get("raw_json"),
        )
        if a_data.get("created_at"):
            entry.created_at = datetime.datetime.fromisoformat(a_data["created_at"])
        db.add(entry)
        ac_count += 1

    # ── 6. 导入智能分析快照（V5.3 阶段3：仅导入本批新建客户的快照，批量查重幂等） ──
    from app.database import WebsiteSnapshot, AnalysisRun, ScoreSnapshot

    def _snap_dt(value):
        try:
            return datetime.datetime.fromisoformat(value) if value else None
        except (ValueError, TypeError):
            return None

    snap_count = run_count = score_count = 0
    if customer_id_map:
        # 官网快照：按 (customer_id, content_hash) 去重
        existing_snap_keys = {
            (r[0], r[1])
            for r in db.query(WebsiteSnapshot.customer_id, WebsiteSnapshot.content_hash).all()
        }
        seen_snaps = set()
        for s_data in imported.get("website_snapshots", []):
            src_id = s_data.get("customer_id")
            target_id = customer_id_map.get(src_id)
            content_hash = s_data.get("content_hash") or ""
            if not target_id or not content_hash:
                continue
            key = (target_id, content_hash)
            if key in seen_snaps or key in existing_snap_keys:
                continue
            seen_snaps.add(key)
            db.add(WebsiteSnapshot(
                customer_id=target_id,
                website=s_data.get("website"),
                content=s_data.get("content"),  # standard 模式为 None（可重建）
                content_hash=content_hash,
                scrape_status=s_data.get("scrape_status"),
                source=s_data.get("source") or "sync",
                created_at=_snap_dt(s_data.get("created_at")) or datetime.datetime.utcnow(),
            ))
            snap_count += 1

        # AI 分析运行：按 (customer_id, created_at, status) 去重
        existing_run_keys = {
            (r[0], r[1], r[2])
            for r in db.query(AnalysisRun.customer_id, AnalysisRun.created_at, AnalysisRun.status).all()
        }
        seen_runs = set()
        for r_data in imported.get("analysis_runs", []):
            src_id = r_data.get("customer_id")
            target_id = customer_id_map.get(src_id)
            if not target_id:
                continue
            created = _snap_dt(r_data.get("created_at"))
            key = (target_id, created, r_data.get("status") or "success")
            if key in seen_runs or key in existing_run_keys:
                continue
            seen_runs.add(key)
            run = AnalysisRun(
                customer_id=target_id,
                website_snapshot_id=None,  # 快照 id 无法跨库映射，置空
                content_hash=r_data.get("content_hash"),
                provider=r_data.get("provider"),
                model=r_data.get("model"),
                status=r_data.get("status") or "success",
                company_type=r_data.get("company_type"),
                summary=r_data.get("summary"),
                sales_hook=r_data.get("sales_hook"),
                target_position=r_data.get("target_position"),
                identified_projects=r_data.get("identified_projects"),
                analysis_reason=r_data.get("analysis_reason"),
                buyer_intent_score=r_data.get("buyer_intent_score"),
                is_price_inquiry=r_data.get("is_price_inquiry"),
                address_city=r_data.get("address_city"),
                needs_identified=r_data.get("needs_identified"),
                product_match=r_data.get("product_match"),
                raw_json=r_data.get("raw_json"),  # standard 模式为 None
                error_message=r_data.get("error_message"),
                # V6.0 Robotics Lead Qualification
                customer_type=r_data.get("customer_type"),
                industry=r_data.get("industry"),
                total_score=r_data.get("total_score"),
                lead_grade=r_data.get("lead_grade"),
                recommended_action=r_data.get("recommended_action"),
                product_fit_score=r_data.get("product_fit_score"),
                application_fit_score=r_data.get("application_fit_score"),
                customer_type_score=r_data.get("customer_type_score"),
                commercial_probability_score=r_data.get("commercial_probability_score"),
                technical_fit_score=r_data.get("technical_fit_score"),
                geographic_score=r_data.get("geographic_score"),
                credibility_score=r_data.get("credibility_score"),
                recommended_products=r_data.get("recommended_products"),
                likely_use_cases=r_data.get("likely_use_cases"),
                evidence=r_data.get("evidence"),
                sales_angle=r_data.get("sales_angle"),
                negative_flags=r_data.get("negative_flags"),
                confidence=r_data.get("confidence"),
                created_at=created or datetime.datetime.utcnow(),
            )
            db.add(run)
            run_count += 1

        # 评分快照：按 (customer_id, created_at, total_score) 去重
        existing_score_keys = {
            (r[0], r[1], r[2])
            for r in db.query(ScoreSnapshot.customer_id, ScoreSnapshot.created_at, ScoreSnapshot.total_score).all()
        }
        seen_scores = set()
        for s_data in imported.get("score_snapshots", []):
            src_id = s_data.get("customer_id")
            target_id = customer_id_map.get(src_id)
            if not target_id:
                continue
            created = _snap_dt(s_data.get("created_at"))
            key = (target_id, created, s_data.get("total_score"))
            if key in seen_scores or key in existing_score_keys:
                continue
            seen_scores.add(key)
            db.add(ScoreSnapshot(
                customer_id=target_id,
                analysis_run_id=None,
                industry_score=s_data.get("industry_score"),
                project_score=s_data.get("project_score"),
                company_type_score=s_data.get("company_type_score"),
                country_score=s_data.get("country_score"),
                contact_score=s_data.get("contact_score"),
                total_score=s_data.get("total_score"),
                priority=s_data.get("priority"),
                # V6.0 Robotics 7 维快照
                product_fit_score=s_data.get("product_fit_score"),
                application_fit_score=s_data.get("application_fit_score"),
                customer_type_score=s_data.get("customer_type_score"),
                commercial_probability_score=s_data.get("commercial_probability_score"),
                technical_fit_score=s_data.get("technical_fit_score"),
                geographic_score=s_data.get("geographic_score"),
                credibility_score=s_data.get("credibility_score"),
                lead_grade=s_data.get("lead_grade"),
                recommended_action=s_data.get("recommended_action"),
                negative_flags=s_data.get("negative_flags"),
                created_at=created or datetime.datetime.utcnow(),
            ))
            score_count += 1

    # ── 7. V7.0：用户手工维护的关联数据 ──
    from app.database import (
        CustomerSocialProfile, CustomerStatusHistory, CustomerTodo,
        UnsubscribeBlacklist, CustomerEmailActivity, OutreachDraft,
        MailMessage,
    )
    social_count = history_count = todo_count = 0
    blacklist_count = activity_count = draft_count = message_count = 0

    # 7.1 社交主页：按 (customer_id, platform, profile_type, profile_url) 去重
    existing_sp_keys = {
        (r[0], r[1], r[2], r[3]) for r in db.query(
            CustomerSocialProfile.customer_id, CustomerSocialProfile.platform,
            CustomerSocialProfile.profile_type, CustomerSocialProfile.profile_url,
        ).all()
    }
    seen_sp = set()
    for sp in imported.get("social_profiles", []):
        target_id = customer_id_map.get(sp.get("customer_id"))
        url = sp.get("profile_url")
        if not target_id or not url:
            continue
        key = (target_id, sp.get("platform") or "linkedin",
               sp.get("profile_type") or "company", url)
        if key in seen_sp or key in existing_sp_keys:
            continue
        seen_sp.add(key)
        db.add(CustomerSocialProfile(
            customer_id=target_id,
            platform=sp.get("platform") or "linkedin",
            profile_type=sp.get("profile_type") or "company",
            profile_url=url,
            vanity_name=sp.get("vanity_name"),
            external_id=sp.get("external_id"),
            display_name=sp.get("display_name"),
            website_url=sp.get("website_url"),
            logo_url=sp.get("logo_url"),
            location_json=sp.get("location_json"),
            staff_count_range=sp.get("staff_count_range"),
            source=sp.get("source") or "sync",
            confidence=sp.get("confidence") or 0.0,
            is_verified=sp.get("is_verified") or 0,
            last_fetched_at=_parse_dt(sp.get("last_fetched_at")),
            raw_json=sp.get("raw_json"),
            created_by_user_id=sp.get("created_by_user_id"),
            created_at=_parse_dt(sp.get("created_at")) or datetime.datetime.utcnow(),
        ))
        social_count += 1

    # 7.2 状态历史：按 (customer_id, old_status, new_status, trigger, created_at) 去重
    existing_hist_keys = {
        (r[0], r[1], r[2], r[3], r[4]) for r in db.query(
            CustomerStatusHistory.customer_id, CustomerStatusHistory.old_status,
            CustomerStatusHistory.new_status, CustomerStatusHistory.trigger,
            CustomerStatusHistory.created_at,
        ).all()
    }
    seen_hist = set()
    for h in imported.get("status_history", []):
        target_id = customer_id_map.get(h.get("customer_id"))
        if not target_id:
            continue
        created = _parse_dt(h.get("created_at"))
        key = (target_id, h.get("old_status"), h.get("new_status"),
               h.get("trigger") or "manual", created)
        if key in seen_hist or key in existing_hist_keys:
            continue
        seen_hist.add(key)
        db.add(CustomerStatusHistory(
            customer_id=target_id,
            old_status=h.get("old_status"),
            new_status=h.get("new_status"),
            trigger=h.get("trigger") or "manual",
            source_message_id=None,  # 跨库消息 id 无法映射
            source_task_id=None,
            note=h.get("note"),
            created_by_user_id=h.get("created_by_user_id"),
            created_at=created or datetime.datetime.utcnow(),
        ))
        history_count += 1

    # 7.3 跟进待办：按 (customer_id, todo_type, summary, created_at) 去重
    existing_todo_keys = {
        (r[0], r[1], r[2], r[3]) for r in db.query(
            CustomerTodo.customer_id, CustomerTodo.todo_type,
            CustomerTodo.summary, CustomerTodo.created_at,
        ).all()
    }
    seen_todo = set()
    for t in imported.get("todos", []):
        target_id = customer_id_map.get(t.get("customer_id"))
        if not target_id:
            continue
        created = _parse_dt(t.get("created_at"))
        key = (target_id, t.get("todo_type") or "respond", t.get("summary"), created)
        if key in seen_todo or key in existing_todo_keys:
            continue
        seen_todo.add(key)
        db.add(CustomerTodo(
            customer_id=target_id,
            message_id=None,  # 跨库 mail_messages id 无法映射
            todo_type=t.get("todo_type") or "respond",
            summary=t.get("summary"),
            details_json=t.get("details_json"),
            priority=t.get("priority") or 2,
            status=t.get("status") or "open",
            assignee_user_id=t.get("assignee_user_id"),
            created_at=created or datetime.datetime.utcnow(),
            updated_at=_parse_dt(t.get("updated_at")) or datetime.datetime.utcnow(),
            done_at=_parse_dt(t.get("done_at")),
        ))
        todo_count += 1

    # 7.4 退订黑名单：按 email / domain 去重（与发送前检查一致）
    existing_bl_emails = {r[0] for r in db.query(UnsubscribeBlacklist.email).all() if r[0]}
    existing_bl_domains = {r[0] for r in db.query(UnsubscribeBlacklist.domain).all() if r[0]}
    for b in imported.get("blacklist", []):
        email_addr = (b.get("email") or "").strip().lower() or None
        domain = (b.get("domain") or "").strip().lower() or None
        if not email_addr and not domain:
            continue
        if (email_addr and email_addr in existing_bl_emails) or (domain and domain in existing_bl_domains):
            continue
        if email_addr:
            existing_bl_emails.add(email_addr)
        if domain:
            existing_bl_domains.add(domain)
        db.add(UnsubscribeBlacklist(
            email=email_addr,
            domain=domain,
            reason=b.get("reason") or "manual",
            source=b.get("source"),
            source_message_id=b.get("source_message_id"),
            note=b.get("note"),
            created_by_user_id=b.get("created_by_user_id"),
            created_at=_parse_dt(b.get("created_at")) or datetime.datetime.utcnow(),
        ))
        blacklist_count += 1

    # 7.5 发信记录：按 (mail_account_id, provider, provider_message_id, matched_domain) 去重
    existing_act_keys = {
        (r[0], r[1], r[2], r[3]) for r in db.query(
            CustomerEmailActivity.mail_account_id, CustomerEmailActivity.provider,
            CustomerEmailActivity.provider_message_id, CustomerEmailActivity.matched_domain,
        ).all()
    }
    seen_act = set()
    for a in imported.get("email_activities", []):
        target_id = customer_id_map.get(a.get("customer_id"))
        if not target_id:
            continue
        key = (a.get("mail_account_id"), a.get("provider") or "gmail",
               a.get("provider_message_id"), a.get("matched_domain"))
        if key in seen_act or key in existing_act_keys:
            continue
        seen_act.add(key)
        db.add(CustomerEmailActivity(
            customer_id=target_id,
            mail_account_id=a.get("mail_account_id"),
            provider=a.get("provider") or "gmail",
            provider_message_id=a.get("provider_message_id") or "",
            internet_message_id=a.get("internet_message_id"),
            thread_id=a.get("thread_id"),
            from_address=a.get("from_address"),
            to_addresses_json=a.get("to_addresses_json"),
            cc_addresses_json=a.get("cc_addresses_json"),
            subject=a.get("subject"),
            sent_at=_parse_dt(a.get("sent_at")),
            matched_domain=a.get("matched_domain"),
            match_type=a.get("match_type") or "exact_domain",
            snippet=a.get("snippet"),
            raw_metadata_json=a.get("raw_metadata_json"),
            is_ignored=a.get("is_ignored") or 0,
            created_at=_parse_dt(a.get("created_at")) or datetime.datetime.utcnow(),
        ))
        activity_count += 1

    # 7.6 外联草稿：按 (customer_id, subject, created_at) 去重
    existing_draft_keys = {
        (r[0], r[1], r[2]) for r in db.query(
            OutreachDraft.customer_id, OutreachDraft.subject, OutreachDraft.created_at,
        ).all()
    }
    seen_draft = set()
    for d in imported.get("outreach_drafts", []):
        target_id = customer_id_map.get(d.get("customer_id"))
        if not target_id:
            continue
        created = _parse_dt(d.get("created_at"))
        key = (target_id, d.get("subject"), created)
        if key in seen_draft or key in existing_draft_keys:
            continue
        seen_draft.add(key)
        db.add(OutreachDraft(
            customer_id=target_id,
            sender_account_id=None,  # 跨库账户 id 无法映射
            recipient_email=d.get("recipient_email"),
            recipient_name=d.get("recipient_name"),
            subject=d.get("subject") or "",
            body_text=d.get("body_text") or "",
            language=d.get("language") or "en",
            tone=d.get("tone"),
            generation_run_id=None,
            prompt_template_id=None,
            prompt_version_id=None,
            model=d.get("model"),
            facts_used_json=d.get("facts_used_json"),
            risk_flags_json=d.get("risk_flags_json"),
            status=d.get("status") or "draft",
            human_edited=d.get("human_edited") or 0,
            review_note=d.get("review_note"),
            reviewed_by_user_id=d.get("reviewed_by_user_id"),
            reviewed_at=_parse_dt(d.get("reviewed_at")),
            approved_at=_parse_dt(d.get("approved_at")),
            created_by_user_id=d.get("created_by_user_id"),
            created_at=created or datetime.datetime.utcnow(),
        ))
        draft_count += 1

    # 7.7 回复邮件元数据：按 (provider, mail_account_id, provider_message_id) 去重
    existing_msg_keys = {
        (r[0], r[1], r[2]) for r in db.query(
            MailMessage.provider, MailMessage.mail_account_id, MailMessage.provider_message_id,
        ).all()
    }
    seen_msg = set()
    for m in imported.get("mail_messages", []):
        key = (m.get("provider") or "imap", m.get("mail_account_id"), m.get("provider_message_id"))
        if not key[2] or key in seen_msg or key in existing_msg_keys:
            continue
        seen_msg.add(key)
        db.add(MailMessage(
            provider=key[0],
            provider_message_id=key[2],
            thread_id=m.get("thread_id"),
            mail_account_id=m.get("mail_account_id"),
            customer_id=customer_id_map.get(m.get("customer_id")),
            direction=m.get("direction") or "in",
            from_address=m.get("from_address"),
            to_addresses_json=m.get("to_addresses_json"),
            subject=m.get("subject"),
            sent_at=_parse_dt(m.get("sent_at")),
            received_at=_parse_dt(m.get("received_at")),
            snippet=m.get("snippet"),
            classification=m.get("classification"),
            classification_confidence=m.get("classification_confidence"),
            classification_json=m.get("classification_json"),
            matched_domain=m.get("matched_domain"),
            is_handled=m.get("is_handled") or 0,
            is_ignored=m.get("is_ignored") or 0,
            created_at=_parse_dt(m.get("created_at")) or datetime.datetime.utcnow(),
            body_text_object_id=m.get("body_text_object_id"),
            raw_mime_object_id=m.get("raw_mime_object_id"),
        ))
        message_count += 1

    db.commit()

    return {
        "message": "同步完成",
        "imported": {
            "customers": cust_count,
            "customers_skipped": skip_count,
            "customers_merged": merged_count,
            "search_tasks": task_count,
            "search_cache": sc_count,
            "website_cache": wc_count,
            "analysis_cache": ac_count,
            "website_snapshots": snap_count,
            "analysis_runs": run_count,
            "score_snapshots": score_count,
            # V7.0 关联数据
            "social_profiles": social_count,
            "status_history": history_count,
            "todos": todo_count,
            "blacklist": blacklist_count,
            "email_activities": activity_count,
            "outreach_drafts": draft_count,
            "mail_messages": message_count,
        },
    }


# ═══════════════════════════════════════════════════════════════
# 备份/恢复接口（网页端一键操作）
# ═══════════════════════════════════════════════════════════════

@router.get("/sync/backups")
def list_backups(admin=Depends(require_admin)):
    """列出所有数据库备份文件"""
    backup_dir = _ensure_backup_dir()
    backups = []
    for f in sorted(backup_dir.glob("backup_*.db"), key=os.path.getmtime, reverse=True):
        backups.append({
            "name": f.name,
            "size": f.stat().st_size,
            "size_str": _fmt_size(f.stat().st_size),
            "modified": datetime.datetime.fromtimestamp(
                f.stat().st_mtime
            ).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return {"backups": backups, "backup_dir": str(backup_dir)}


@router.post("/sync/backup")
def create_backup(admin=Depends(require_admin)):
    """创建数据库备份（带时间戳）"""
    db_path = _get_db_path()
    if not db_path.exists():
        raise HTTPException(status_code=404, detail=f"数据库文件未找到: {db_path}")

    backup_dir = _ensure_backup_dir()
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_file = backup_dir / f"backup_{timestamp}.db"

    try:
        shutil.copy2(db_path, backup_file)
    except PermissionError:
        raise HTTPException(status_code=503, detail="数据库文件被占用，请关闭程序后重试")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"备份失败: {e}")

    return {
        "message": "备份成功",
        "file": backup_file.name,
        "size": backup_file.stat().st_size,
        "size_str": _fmt_size(backup_file.stat().st_size),
        "backup_dir": str(backup_dir),
    }


@router.post("/sync/restore")
def restore_backup(
    name: str = Query(..., description="备份文件名，如 backup_20260101_120000.db"),
    admin=Depends(require_admin),
):
    """从备份文件恢复数据库"""
    backup_dir = _ensure_backup_dir()
    backup_file = backup_dir / name

    if not backup_file.exists():
        raise HTTPException(status_code=404, detail=f"备份文件未找到: {name}")

    if not backup_file.is_file() or backup_file.suffix != ".db":
        raise HTTPException(status_code=400, detail="无效的备份文件")

    db_path = _get_db_path()

    # 自动备份当前数据库
    before_backup = db_path.with_suffix(db_path.suffix + ".before_restore.bak")
    try:
        if db_path.exists():
            shutil.copy2(db_path, before_backup)
    except Exception:
        pass  # 自动备份失败不影响恢复

    try:
        shutil.copy2(backup_file, db_path)
    except PermissionError:
        raise HTTPException(status_code=503, detail="数据库文件被占用，请关闭程序后重试")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"恢复失败: {e}")

    return {
        "message": "恢复成功，请重启程序使数据生效",
        "restored_from": name,
        "backup_before": before_backup.name if before_backup.exists() else None,
    }


def _fmt_size(size_bytes: int) -> str:
    """格式化文件大小"""
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / 1024 / 1024:.1f} MB"
    elif size_bytes >= 1024:
        return f"{size_bytes / 1024:.1f} KB"
    else:
        return f"{size_bytes} 字节"
