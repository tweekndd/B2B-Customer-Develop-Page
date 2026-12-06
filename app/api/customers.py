"""
客户管理 API 路由
包含客户CRUD、分析、导入导出、跟进状态、重新抓取/分析
从 routes.py 拆分（V2.8 重构）
"""
import json
import datetime
import os
import uuid
from typing import Optional, Set

from fastapi import APIRouter, Depends, UploadFile, File, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import func, case as sql_case

from app.database import get_db, Customer, CustomerEmail
from app.services.excel_importer import parse_excel, import_customers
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
from app.services.email_composer import generate_email_draft, load_email_draft
from app.services.search_task_service import request_stop
from app.services.customer_email_service import bulk_upsert_customer_emails, upsert_customer_email, get_customer_emails
from app.services.customer_search import apply_customer_search
from app.services.intelligence_service import (
    save_website_snapshot,
    save_analysis_run,
    save_score_snapshot,
    get_analysis_summary,
    get_latest_website_snapshot,
    list_analysis_runs,
    list_score_snapshots,
)
from app.services.linkedin_service import get_verified_linkedin_url
from app.auth import check_ai_analysis_permission, require_user

router = APIRouter(tags=["customers"])

# ──── 全局分析状态控制 ────
_analyzing_set: Set[int] = set()
_running_tasks: Set[int] = set()  # 预留，当前未使用


def _get_emails_list(customer: Customer) -> list:
    """安全解析客户邮箱 JSON 字段"""
    if not customer.emails:
        return []
    try:
        return json.loads(customer.emails)
    except (json.JSONDecodeError, TypeError):
        return [e.strip() for e in customer.emails.split(",") if e.strip()]


def _parse_json_list(raw) -> list:
    """安全解析 JSON 数组字段（V6.0：推荐产品/场景/证据/负面标记）"""
    if not raw:
        return []
    try:
        value = json.loads(raw)
        return value if isinstance(value, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def _refresh_discovered_company_name(customer: Customer, website_text: str, ai_result: dict) -> None:
    if customer.discovery_source in {"Google", "Similar"}:
        name = verified_company_name(ai_result, website_text)
        if name:
            customer.company_name = name


# ═══════════════════════════════════════════
# 客户列表 & 详情
# ═══════════════════════════════════════════

# V5.3：国家列表短 TTL 缓存（避免每次请求全表 distinct）
_COUNTRY_CACHE_TTL = 300  # 5 分钟
_country_cache: dict = {"ts": 0.0, "data": []}


def _get_country_list(db: Session) -> list:
    """国家筛选列表（5 分钟 TTL 缓存）"""
    import time as _time
    now = _time.monotonic()
    if now - _country_cache["ts"] < _COUNTRY_CACHE_TTL and _country_cache["data"]:
        return _country_cache["data"]
    all_countries = db.query(Customer.country).distinct().filter(
        Customer.country.isnot(None), Customer.country != ""
    ).order_by(Customer.country).all()
    country_list = [c[0] for c in all_countries if c[0]]
    _country_cache["ts"] = now
    _country_cache["data"] = country_list
    return country_list


# 列表接口只加载这些列（V5.3：不再加载 website_text/ai_raw_json/关键词 JSON 等大字段）
_LIST_CUSTOMER_COLUMNS = (
    Customer.id,
    Customer.company_name,
    Customer.website,
    Customer.country,
    Customer.total_score,
    Customer.priority,
    Customer.ai_summary,
    Customer.discovery_source,
    Customer.discovery_keyword,
    Customer.created_at,
    Customer.analyzed_at,
    Customer.status,
    Customer.follow_up_date,
    Customer.last_email_sent_at,
    Customer.scrape_status,
    Customer.ai_status,
    Customer.fail_reason,
    Customer.star_rating,
    Customer.buyer_intent_score,
    Customer.is_price_inquiry,
    Customer.company_type,
    # V6.0 Robotics Lead Qualification
    Customer.customer_type,
    Customer.industry,
    Customer.lead_grade,
    Customer.recommended_action,
    Customer.confidence,
)


@router.get("/customers")
def list_customers(
    search: Optional[str] = Query(None, description="模糊搜索关键词（支持公司名/网址/邮箱等字段的片段匹配）"),
    country: Optional[str] = Query(None),
    priority: Optional[str] = Query(None),
    status: Optional[str] = Query(None, description="跟进状态筛选: 待联系/已发邮件/已回复/无效线索/成单"),
    sort_by_score: Optional[str] = Query("desc"),
    page: int = Query(1, ge=1, description="页码，从1开始"),
    page_size: int = Query(50, ge=10, le=200, description="每页条数（10-200）"),
    db: Session = Depends(get_db),
):
    query = db.query(Customer)
    if search:
        query = apply_customer_search(query, search)
    if country:
        query = query.filter(Customer.country == country)
    if priority:
        query = query.filter(Customer.priority == priority.upper())
    if status:
        query = query.filter(Customer.status == status)
    if sort_by_score == "asc":
        query = query.order_by(Customer.total_score.asc().nullslast())
    else:
        query = query.order_by(Customer.total_score.desc().nullslast())

    total_count = query.count()
    offset_val = (page - 1) * page_size
    # V5.3：显式字段查询（避免加载 website_text / ai_raw_json 等大字段）
    customers = query.with_entities(*_LIST_CUSTOMER_COLUMNS).offset(offset_val).limit(page_size).all()

    # 单次聚合查询替代 5 次独立 COUNT
    agg = db.query(
        func.count().label("total"),
        func.sum(sql_case((Customer.analyzed_at.isnot(None), 1), else_=0)).label("analyzed"),
        func.sum(sql_case((Customer.priority == "A", 1), else_=0)).label("grade_a"),
        func.sum(sql_case((Customer.discovery_source == "Google", 1), else_=0)).label("google"),
    ).first()
    stats = {
        "total": agg.total,
        "analyzed": agg.analyzed or 0,
        "grade_a": agg.grade_a or 0,
        "google": agg.google or 0,
    }

    # V5.3：邮箱数量从 customer_emails 表一次聚合（替代逐行 JSON 解析）
    page_ids = [c.id for c in customers]
    email_counts: dict = {}
    if page_ids:
        rows = (
            db.query(CustomerEmail.customer_id, func.count(CustomerEmail.id))
            .filter(CustomerEmail.customer_id.in_(page_ids))
            .group_by(CustomerEmail.customer_id)
            .all()
        )
        email_counts = dict(rows)

    country_list = _get_country_list(db)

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
            "ai_summary": c.ai_summary or "",
            "discovery_source": c.discovery_source or "",
            "discovery_keyword": c.discovery_keyword or "",
            "is_analyzing": c.id in _analyzing_set,
            "created_at": c.created_at.isoformat() if c.created_at else None,
            "analyzed_at": c.analyzed_at.isoformat() if c.analyzed_at else None,
            "status": c.status or "待联系",
            "follow_up_date": c.follow_up_date.isoformat() if c.follow_up_date else None,
            "last_email_sent_at": c.last_email_sent_at.isoformat() if c.last_email_sent_at else None,
            "scrape_status": c.scrape_status,
            "ai_status": c.ai_status,
            "fail_reason": c.fail_reason,
            "star_rating": c.star_rating or 0,
            # V4.6 评分分级：买家意向 + 价格询盘
            "buyer_intent_score": c.buyer_intent_score,
            "is_price_inquiry": bool(c.is_price_inquiry),
            "company_type": c.company_type or "",
            # V6.0 Robotics Lead Qualification
            "customer_type": c.customer_type or c.company_type or "",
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
        "stats": stats,
    }


@router.get("/customers/{customer_id:int}")
def get_customer_detail(customer_id: int, db: Session = Depends(get_db)):
    customer = db.query(Customer).filter(Customer.id == customer_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="客户不存在")

    emails = _get_emails_list(customer)

    positive_kw = {}
    if customer.positive_keywords:
        try:
            positive_kw = json.loads(customer.positive_keywords)
        except (json.JSONDecodeError, TypeError):
            pass

    negative_kw = {}
    if customer.negative_keywords:
        try:
            negative_kw = json.loads(customer.negative_keywords)
        except (json.JSONDecodeError, TypeError):
            pass

    ai_raw = {}
    if customer.ai_raw_json:
        try:
            ai_raw = json.loads(customer.ai_raw_json)
        except (json.JSONDecodeError, TypeError):
            pass

    # V5.3 阶段3：大字段从快照表读取（回退主表旧字段，兼容老数据）
    website_text = customer.website_text or ""
    latest_run = list_analysis_runs(db, customer.id, limit=1)
    if latest_run and latest_run[0].raw_json and latest_run[0].status == "success":
        try:
            ai_raw = json.loads(latest_run[0].raw_json)
        except (json.JSONDecodeError, TypeError):
            pass
    latest_snapshot = get_latest_website_snapshot(db, customer.id)
    if latest_snapshot and latest_snapshot.content:
        website_text = latest_snapshot.content

    email_draft = {}
    if customer.email_draft:
        try:
            email_draft = json.loads(customer.email_draft)
        except (json.JSONDecodeError, TypeError):
            pass

    # V5.1：结构化邮箱记录（新表事实源）
    email_records = []
    for r in get_customer_emails(db, customer.id):
        email_records.append({
            "id": r.id,
            "email": r.email,
            "local_part": r.local_part,
            "domain": r.domain,
            "source": r.source or "manual",
            "source_detail": r.source_detail,
            "first_name": r.first_name or "",
            "last_name": r.last_name or "",
            "position": r.position or "",
            "department": r.department or "",
            "phone": r.phone or "",
            "linkedin": r.linkedin or "",
            "score": r.score or 0,
            "verification": r.verification or "unknown",
            "notes": r.notes or "",
            "is_primary": bool(r.is_primary),
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        })

    return {
        "id": customer.id,
        "company_name": customer.company_name,
        "website": customer.website or "",
        "country": customer.country or "",
        "emails": emails,
        "email_records": email_records,
        "website_text": website_text,
        "positive_keywords": positive_kw,
        "negative_keywords": negative_kw,
        "industry_score": customer.industry_score,
        "project_score": customer.project_score,
        "company_type_score": customer.company_type_score,
        "country_score": customer.country_score,
        "contact_score": customer.contact_score,
        "total_score": customer.total_score,
        "priority": customer.priority or "-",
        "company_type": customer.company_type or "",
        # V6.0 Robotics Lead Qualification
        "customer_type": customer.customer_type or customer.company_type or "",
        "industry": customer.industry or "",
        "product_fit_score": customer.product_fit_score,
        "application_fit_score": customer.application_fit_score,
        "customer_type_score": customer.customer_type_score,
        "commercial_probability_score": customer.commercial_probability_score,
        "technical_fit_score": customer.technical_fit_score,
        "geographic_score": customer.geographic_score,
        "credibility_score": customer.credibility_score,
        "lead_grade": customer.lead_grade or "",
        "recommended_products": _parse_json_list(customer.recommended_products),
        "likely_use_cases": _parse_json_list(customer.likely_use_cases),
        "evidence": _parse_json_list(customer.evidence),
        "negative_flags": _parse_json_list(customer.negative_flags),
        "sales_angle": customer.sales_angle or customer.sales_hook or "",
        "confidence": customer.confidence,
        "recommended_action": customer.recommended_action or "",
        "ai_summary": customer.ai_summary or "",
        "sales_hook": customer.sales_hook or "",
        "target_position": customer.target_position or "",
        "identified_projects": customer.identified_projects or "",
        "discovery_source": customer.discovery_source or "",
        "discovery_keyword": customer.discovery_keyword or "",
        "first_found_at": customer.first_found_at.isoformat() if customer.first_found_at else None,
        "ai_raw": ai_raw,
        "is_analyzing": customer.id in _analyzing_set,
        "created_at": customer.created_at.isoformat() if customer.created_at else None,
        "analyzed_at": customer.analyzed_at.isoformat() if customer.analyzed_at else None,
        # V4.6 评分分级：买家意向 + 价格询盘 + 开发信草稿
        "buyer_intent_score": customer.buyer_intent_score,
        "is_price_inquiry": bool(customer.is_price_inquiry),
        "email_draft": email_draft,
        # V5.3 阶段2：智能分析摘要（快照/分析/评分历史）
        "intelligence": get_analysis_summary(db, customer.id),
        # V2.2 跟进状态
        "status": customer.status or "待联系",
        "follow_up_date": customer.follow_up_date.isoformat() if customer.follow_up_date else None,
        "notes": customer.notes or "",
        # V5.2 最近发信时间（Gmail 发信检测自动回填）
        "last_email_sent_at": customer.last_email_sent_at.isoformat() if customer.last_email_sent_at else None,
        # V2.2 抓取/分析状态
        "scrape_status": customer.scrape_status,
        "ai_status": customer.ai_status,
        "fail_reason": customer.fail_reason,
        # V2.2 客户评级
        "star_rating": customer.star_rating or 0,
    }


# ═══════════════════════════════════════════
# Excel 导入
# ═══════════════════════════════════════════

@router.post("/import-excel")
async def import_excel(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    if not file.filename.endswith((".xlsx", ".xls")):
        raise HTTPException(status_code=400, detail="请上传 .xlsx 或 .xls 格式的Excel文件")
    os.makedirs("app/uploads", exist_ok=True)
    safe_name = f"{uuid.uuid4().hex}_{os.path.basename(file.filename)}"
    upload_path = os.path.join("app/uploads", safe_name)
    content = await file.read()
    with open(upload_path, "wb") as f:
        f.write(content)
    try:
        customers_data = parse_excel(upload_path)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"解析Excel失败: {str(e)}")
    if not customers_data:
        raise HTTPException(status_code=400, detail="Excel中没有找到有效数据")
    count = import_customers(customers_data)
    return {"message": f"成功导入 {count} 个客户", "total_in_file": len(customers_data), "imported": count, "skipped": len(customers_data) - count}


# ═══════════════════════════════════════════
# 客户分析（单个 & 批量）
# ═══════════════════════════════════════════

@router.post("/analyze/{customer_id}")
async def analyze_single(
    customer_id: int,
    db: Session = Depends(get_db),
    user=Depends(check_ai_analysis_permission),
):
    if customer_id in _analyzing_set:
        raise HTTPException(status_code=400, detail="该客户正在分析中")
    customer = db.query(Customer).filter(Customer.id == customer_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="客户不存在")
    if not customer.website:
        raise HTTPException(status_code=400, detail="该客户没有官网地址")
    _analyzing_set.add(customer_id)
    try:
        website_text = await scrape_website(customer.website)
        if website_text:
            customer.scrape_status = "success"
            # V5.3 阶段3：主表不再保存大字段 website_text（由快照表承接）
            # V5.3 阶段2：保存官网抓取快照
            snapshot = save_website_snapshot(
                db, customer.id, website_text, website=customer.website, scrape_status="success"
            )
            snapshot_id = snapshot.id if snapshot else None
            emails = extract_emails_from_text(website_text)
            email_list = list(set(emails))
            bulk_upsert_customer_emails(db, customer.id, email_list, source="website")
            pos_hits, neg_hits = analyze_keywords(website_text)
            customer.positive_keywords = json.dumps(pos_hits, ensure_ascii=False)
            customer.negative_keywords = json.dumps(neg_hits, ensure_ascii=False)
            ai_result = await analyze_company(website_text, user_id=user.id)
            if ai_result:
                customer.ai_status = "success"
                _refresh_discovered_company_name(customer, website_text, ai_result)
                # V5.3 阶段3：主表不再保存大字段 ai_raw_json（由 analysis_runs.raw_json 承接）
                # V6.0：统一写入 Robotics Lead Qualification 字段
                ai_city = apply_ai_lead_fields(customer, ai_result)
                if ai_city and not customer.city:
                    customer.city = ai_city
                customer_info = {"country": customer.country or "", "company_name": customer.company_name}
                customer.ai_summary = generate_summary(ai_result, customer_info)
            else:
                customer.ai_status = "failed"
                customer.fail_reason = "AI分析失败（API可能超时）"
            # V5.1：评分使用合并后的全量邮箱（含历史手动/发现邮箱）
            merged_emails = _get_emails_list(customer)
            scores = calculate_scores(
                website_text=website_text, positive_keywords=pos_hits,
                company_type=customer.company_type, country=customer.country, emails=merged_emails,
                is_price_inquiry=customer.is_price_inquiry == 1,
                buyer_intent_score=customer.buyer_intent_score,
                ai_result=ai_result,
            )
            apply_score_fields(customer, scores)
            # V5.3 阶段2：保存 AI 分析运行记录（含最终 grade/action）
            import hashlib as _hashlib
            _content_hash = _hashlib.md5((website_text or "").encode("utf-8")).hexdigest()[:16]
            _run = save_analysis_run(
                db, customer.id, build_run_ai_result(ai_result, scores),
                website_snapshot_id=snapshot_id,
                content_hash=_content_hash,
                status="success" if customer.ai_status == "success" else "failed",
                error_message=None if customer.ai_status == "success" else customer.fail_reason,
            )
            # V5.3 阶段2：保存评分快照
            save_score_snapshot(db, customer.id, scores, analysis_run_id=_run.id if _run else None)
        customer.analyzed_at = datetime.datetime.utcnow()
        db.commit()
        return {"message": "分析完成", "customer_id": customer.id}
    except Exception as e:
        db.rollback()
        raise e
    finally:
        _analyzing_set.discard(customer_id)


@router.post("/analyze-all")
async def analyze_all(
    db: Session = Depends(get_db),
    user=Depends(check_ai_analysis_permission),
):
    customers = db.query(Customer).filter(Customer.analyzed_at.is_(None)).all()
    if not customers:
        return {"message": "没有待分析的客户", "analyzed_count": 0}
    analyzed_count = 0
    for customer in customers:
        if not customer.website:
            continue
        if customer.id in _analyzing_set:
            continue
        try:
            await analyze_single(customer.id, db, user)
            analyzed_count += 1
        except Exception as e:
            print(f"分析 {customer.company_name} 失败: {str(e)}")
            continue
    return {"message": "批量分析完成", "analyzed_count": analyzed_count}


@router.post("/stop-analysis")
async def stop_analysis():
    request_stop()
    return {"message": "已发送停止信号，正在等待当前任务完成"}


@router.get("/analysis-status")
def get_analysis_status():
    return {
        "is_analyzing": len(_analyzing_set) > 0,
        "analyzing_ids": list(_analyzing_set),
    }


# ═══════════════════════════════════════════
# Excel 导出
# ═══════════════════════════════════════════

@router.get("/export-excel")
def export_excel(
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    """导出客户列表为 Excel，按以下规则生成列：
       A-Country | B-Company Name | C-二次开发 | D-邮箱 | E-电话 | F-备注 | G-Website | H-领英"""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    import io
    from fastapi.responses import StreamingResponse

    customers = db.query(Customer).order_by(Customer.total_score.desc().nullslast()).all()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "客户列表"

    # 样式定义
    header_font = Font(bold=True, color="FFFFFF", size=11, name="微软雅黑")
    header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    cell_alignment = Alignment(vertical="center", wrap_text=True)
    thin_border = Border(
        left=Side(style='thin'), right=Side(style='thin'),
        top=Side(style='thin'), bottom=Side(style='thin'),
    )

    # 列头（严格按文档规则）
    headers = [
        "Country",          # A列
        "Company Name",     # B列
        "公司概况",          # C列（可空）
        "邮箱",              # D列
        "电话",              # E列（可空）
        "备注",              # F列（可空）
        "Website",          # G列
        "领英",              # H列（可空）
        "跟进状态",          # I列
        "AI评分",            # J列
    ]

    for col, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=header)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment
        cell.border = thin_border

    for row_idx, c in enumerate(customers, 2):
        # 邮箱列表转为逗号分隔的文本
        emails = _get_emails_list(c)
        email_text = ", ".join(emails) if emails else ""

        row_data = [
            c.country or "",                          # A: Country
            c.company_name or "",                     # B: Company Name
            c.ai_summary or "",                       # C: 公司概况（可空）
            email_text,                                # D: 邮箱（多个用逗号分隔）
            "",                                        # E: 电话（暂无数据，可空）
            c.notes or "",                             # F: 备注（可空）
            c.website or "",                           # G: Website
            get_verified_linkedin_url(db, c.id) or "", # H: 领英（V5.1：已确认主页）
            c.status or "待联系",                       # I: 跟进状态
            c.total_score if c.total_score is not None else "",  # J: AI评分
        ]
        for col, value in enumerate(row_data, 1):
            cell = ws.cell(row=row_idx, column=col, value=value)
            cell.border = thin_border
            cell.alignment = cell_alignment

    # 列宽（适配各列内容）
    col_widths = [15, 30, 40, 40, 15, 25, 35, 30, 12, 10]
    for i, w in enumerate(col_widths, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w

    # 冻结首行
    ws.freeze_panes = "A2"

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=customers_export.xlsx"},
    )


# ═══════════════════════════════════════════
# 客户删除 & 批量删除 & 统计
# ═══════════════════════════════════════════

@router.delete("/customers/{customer_id:int}")
def delete_customer(
    customer_id: int,
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    customer = db.query(Customer).filter(Customer.id == customer_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="客户不存在")
    db.delete(customer); db.commit()
    return {"message": "删除成功"}


@router.post("/customers/batch-delete")
def batch_delete_customers(
    ids: str = Query(..., description="要删除的客户ID列表，JSON数组字符串"),
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    """批量删除客户（支持全选/多选后统一删除）"""
    try:
        customer_ids = json.loads(ids)
        if not isinstance(customer_ids, list) or not customer_ids:
            raise HTTPException(status_code=400, detail="ids 应为非空JSON数组")
    except (json.JSONDecodeError, ValueError):
        raise HTTPException(status_code=400, detail="ids 参数格式错误")

    deleted = 0
    for cid in customer_ids:
        customer = db.query(Customer).filter(Customer.id == cid).first()
        if customer:
            db.delete(customer)
            deleted += 1
    db.commit()
    return {"message": f"成功删除 {deleted} 个客户", "deleted": deleted}


@router.get("/stats")
def get_stats(db: Session = Depends(get_db)):
    agg = db.query(
        func.count().label("total"),
        func.sum(sql_case((Customer.analyzed_at.isnot(None), 1), else_=0)).label("analyzed"),
        func.sum(sql_case((Customer.priority == "A", 1), else_=0)).label("a"),
        func.sum(sql_case((Customer.priority == "B", 1), else_=0)).label("b"),
        func.sum(sql_case((Customer.priority == "C", 1), else_=0)).label("c"),
        func.sum(sql_case((Customer.priority == "D", 1), else_=0)).label("d"),
        func.sum(sql_case((Customer.discovery_source == "Google", 1), else_=0)).label("google_count"),
        func.sum(sql_case(
            (Customer.discovery_source.is_(None), 1),
            (Customer.discovery_source == "", 1),
            else_=0,
        )).label("manual_count"),
    ).first()
    return {
        "total": agg.total,
        "analyzed": agg.analyzed or 0,
        "pending": (agg.total or 0) - (agg.analyzed or 0),
        "priority_distribution": {
            "A": agg.a or 0, "B": agg.b or 0, "C": agg.c or 0, "D": agg.d or 0,
        },
        "discovery_stats": {
            "google": agg.google_count or 0,
            "manual_import": agg.manual_count or 0,
        },
    }


# ═══════════════════════════════════════════
# V3.1.2：保存 Hunter 查到的邮箱到客户记录
# ═══════════════════════════════════════════

@router.post("/customers/{customer_id}/add-emails")
def add_customer_emails(
    customer_id: int,
    emails: str = Query(..., description="要添加的邮箱列表，JSON 数组字符串"),
    set_status: Optional[str] = Query(None, description="同时设置跟进状态"),
    source: Optional[str] = Query(None, description="邮箱来源: hunter/tomba/prospeo/scraped/manual"),
    db: Session = Depends(get_db),
):
    """将 Hunter/Tomba/瀑布/官网等查到的邮箱保存到客户记录，可选同时更新跟进状态

    V5.1：统一写入 CustomerEmail 表（source 缺省时按原行为写入兼容 JSON 字段）
    """
    customer = db.query(Customer).filter(Customer.id == customer_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="客户不存在")

    try:
        new_emails = json.loads(emails)
        if not isinstance(new_emails, list):
            raise ValueError
    except (json.JSONDecodeError, ValueError):
        raise HTTPException(status_code=400, detail="emails 参数应为 JSON 数组字符串")

    valid_sources = {"website", "hunter", "tomba", "prospeo", "manual", "legacy"}
    if source and source not in valid_sources:
        raise HTTPException(status_code=400, detail=f"无效来源，可选: {', '.join(sorted(valid_sources))}")

    if source:
        # V5.1：走统一表写入（同时保持 JSON 视图同步）
        for raw in new_emails:
            try:
                upsert_customer_email(db, customer.id, raw, source=source)
            except ValueError:
                continue
    else:
        # 旧行为：JSON 合并去重（兼容未带 source 的调用方）
        existing = _get_emails_list(customer)
        merged = list(dict.fromkeys(existing + new_emails))  # 去重保序
        customer.emails = json.dumps(merged, ensure_ascii=False)

    customer.updated_at = datetime.datetime.utcnow()

    # 可选更新跟进状态
    if set_status:
        valid_statuses = ["待联系", "已发邮件", "已回复", "无效线索", "成单"]
        if set_status in valid_statuses:
            customer.status = set_status

    db.commit()
    merged = _get_emails_list(customer)
    return {
        "message": f"已添加 {len(new_emails)} 个邮箱，共 {len(merged)} 个",
        "customer_id": customer.id,
        "email_count": len(merged),
        "added": len(new_emails),
        "status": customer.status,
    }


# ═══════════════════════════════════════════
# V2.2：客户跟进状态管理
# ═══════════════════════════════════════════

@router.post("/customers/{customer_id}/follow-up")
def update_follow_up(
    customer_id: int,
    status: str = Query(..., description="跟进状态: 待联系/已发邮件/已回复/无效线索/成单"),
    follow_up_date: Optional[str] = Query(None, description="下次跟进日期 (YYYY-MM-DD)"),
    notes: Optional[str] = Query("", description="跟进备注"),
    star_rating: Optional[int] = Query(None, description="客户评级 (0=未评级, 1-5星)"),
    db: Session = Depends(get_db),
):
    """更新客户跟进状态和评级"""
    customer = db.query(Customer).filter(Customer.id == customer_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="客户不存在")

    valid_statuses = ["待联系", "已发邮件", "已回复", "无效线索", "成单"]
    if status not in valid_statuses:
        raise HTTPException(status_code=400, detail=f"无效状态，可选: {'/'.join(valid_statuses)}")

    customer.status = status
    if follow_up_date:
        try:
            customer.follow_up_date = datetime.datetime.strptime(follow_up_date, "%Y-%m-%d").date()
        except ValueError:
            raise HTTPException(status_code=400, detail="日期格式错误，请使用 YYYY-MM-DD")
    if notes:
        customer.notes = notes
    if star_rating is not None:
        if star_rating < 0 or star_rating > 5:
            raise HTTPException(status_code=400, detail="评级范围 0-5")
        customer.star_rating = star_rating
    db.commit()

    return {"message": "跟进状态已更新", "customer_id": customer.id, "status": customer.status, "star_rating": customer.star_rating}


# ═══════════════════════════════════════════
# V2.2：重新抓取 / 重新分析（局部重试）
# ═══════════════════════════════════════════

@router.post("/customers/{customer_id}/re-scrape")
async def rescrape_customer(customer_id: int, db: Session = Depends(get_db)):
    """重新抓取客户官网（保留已有AI分析结果，仅刷新抓取数据）"""
    if customer_id in _analyzing_set:
        raise HTTPException(status_code=400, detail="该客户正在分析中")
    customer = db.query(Customer).filter(Customer.id == customer_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="客户不存在")
    if not customer.website:
        raise HTTPException(status_code=400, detail="该客户没有官网地址")

    _analyzing_set.add(customer_id)
    try:
        domain = customer.website.replace("https://", "").replace("http://", "").split("/")[0]
        website_url = f"https://{domain}"
        website_text = await scrape_website(website_url)

        if website_text:
            customer.scrape_status = "success"
            # V5.3 阶段3：主表不再保存大字段 website_text（由快照表承接）
            # V5.3 阶段2：保存官网抓取快照
            save_website_snapshot(
                db, customer.id, website_text, website=domain, scrape_status="success"
            )
            # 重新提取邮箱（增量合并到新表，不覆盖）
            emails = extract_emails_from_text(website_text)
            email_list = list(set(emails))
            bulk_upsert_customer_emails(db, customer.id, email_list, source="website")
            # 重新关键词分析
            pos_hits, neg_hits = analyze_keywords(website_text)
            customer.positive_keywords = json.dumps(pos_hits, ensure_ascii=False)
            customer.negative_keywords = json.dumps(neg_hits, ensure_ascii=False)
            # 重新评分（使用合并后的全量邮箱 + 最近一次 AI 结果保持 7 维一致）
            merged_emails = _get_emails_list(customer)
            _latest_runs = list_analysis_runs(db, customer.id, limit=1)
            _ai_result = None
            if _latest_runs and _latest_runs[0].raw_json:
                try:
                    _ai_result = json.loads(_latest_runs[0].raw_json)
                except (json.JSONDecodeError, TypeError):
                    _ai_result = None
            scores = calculate_scores(
                website_text=website_text, positive_keywords=pos_hits,
                company_type=customer.company_type, country=customer.country, emails=merged_emails,
                is_price_inquiry=customer.is_price_inquiry == 1,
                buyer_intent_score=customer.buyer_intent_score,
                ai_result=_ai_result,
            )
            apply_score_fields(customer, scores)
            # V5.3 阶段2：保存评分快照（重新抓取不触发 AI，仅评分变化）
            save_score_snapshot(db, customer.id, scores)
        else:
            customer.scrape_status = "failed"
            customer.fail_reason = "抓取失败（网站可能无法访问）"

        customer.analyzed_at = datetime.datetime.utcnow()
        db.commit()
        return {"message": "重新抓取完成", "customer_id": customer.id, "scrape_status": customer.scrape_status}
    except Exception as e:
        db.rollback()
        customer.scrape_status = "failed"
        customer.fail_reason = str(e)[:200]
        db.commit()
        raise HTTPException(status_code=500, detail=f"重新抓取失败: {str(e)[:200]}")
    finally:
        _analyzing_set.discard(customer_id)


@router.post("/customers/{customer_id}/re-analyze")
async def reanalyze_customer(
    customer_id: int,
    db: Session = Depends(get_db),
    user=Depends(check_ai_analysis_permission),
):
    """重新AI分析客户（仅重新调用LLM，不重新抓取；内容取自最新官网快照）"""
    if customer_id in _analyzing_set:
        raise HTTPException(status_code=400, detail="该客户正在分析中")
    customer = db.query(Customer).filter(Customer.id == customer_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="客户不存在")

    # V5.3 阶段3：官网文本从最新快照读取（回退主表旧字段，兼容老数据）
    website_text = customer.website_text
    latest_snapshot = get_latest_website_snapshot(db, customer.id)
    if latest_snapshot and latest_snapshot.content:
        website_text = latest_snapshot.content
    if not website_text:
        raise HTTPException(status_code=400, detail="没有官网内容，请先抓取官网")

    _analyzing_set.add(customer_id)
    try:
        ai_result = await analyze_company(website_text, user_id=user.id)
        if ai_result:
            customer.ai_status = "success"
            _refresh_discovered_company_name(customer, website_text, ai_result)
            # V5.3 阶段3 / V6.0：统一写入 Robotics Lead Qualification 字段
            ai_city = apply_ai_lead_fields(customer, ai_result)
            if ai_city and not customer.city:
                customer.city = ai_city
            customer_info = {"country": customer.country or "", "company_name": customer.company_name}
            customer.ai_summary = generate_summary(ai_result, customer_info)
        else:
            customer.ai_status = "failed"
            customer.fail_reason = "AI分析失败（API可能超时）"

        # 重新评分（公司类型/客户类型可能变了）
        pos_hits = {}
        if customer.positive_keywords:
            try:
                pos_hits = json.loads(customer.positive_keywords)
            except (json.JSONDecodeError, TypeError):
                pass
        emails = _get_emails_list(customer)
        scores = calculate_scores(
            website_text=website_text, positive_keywords=pos_hits,
            company_type=customer.company_type, country=customer.country, emails=emails,
            is_price_inquiry=customer.is_price_inquiry == 1,
            buyer_intent_score=customer.buyer_intent_score,
            ai_result=ai_result,
        )
        apply_score_fields(customer, scores)

        # V5.3 阶段2：保存 AI 分析运行记录（成功/失败均记录，不覆盖历史；含最终 grade/action）
        _run = save_analysis_run(
            db, customer.id, build_run_ai_result(ai_result, scores),
            content_hash=None,
            status="success" if ai_result else "failed",
            error_message=None if ai_result else "AI分析失败（API可能超时）",
        )
        save_score_snapshot(db, customer.id, scores, analysis_run_id=_run.id if _run else None)

        customer.analyzed_at = datetime.datetime.utcnow()
        db.commit()
        return {"message": "重新分析完成", "customer_id": customer.id, "ai_status": customer.ai_status}
    except Exception as e:
        db.rollback()
        customer.ai_status = "failed"
        customer.fail_reason = str(e)[:200]
        db.commit()
        raise HTTPException(status_code=500, detail=f"重新分析失败: {str(e)[:200]}")
    finally:
        _analyzing_set.discard(customer_id)


# ═══════════════════════════════════════════
# V4.6：AI 开发信生成（多语种自动检测 + 产品关键词驱动）
# ═══════════════════════════════════════════

def _get_customer_product_keywords(customer: Customer, db: Session = None) -> list:
    """从客户记录中提取产品关键词：
    优先级：discovery_keyword（发现关键词） > AI product_match > 正向关键词命中

    V5.3 阶段3：AI 原始结果优先从最新 analysis_run 读取（回退主表旧字段）。
    """
    keywords = []
    if customer.discovery_keyword:
        keywords.append(customer.discovery_keyword.strip())

    ai_raw = {}
    latest_run = None
    if db is not None:
        runs = list_analysis_runs(db, customer.id, limit=1)
        latest_run = runs[0] if runs else None
    if latest_run and latest_run.raw_json:
        try:
            ai_raw = json.loads(latest_run.raw_json)
        except (json.JSONDecodeError, TypeError):
            ai_raw = {}
    if not ai_raw:
        try:
            ai_raw = json.loads(customer.ai_raw_json) if customer.ai_raw_json else {}
        except (json.JSONDecodeError, TypeError):
            ai_raw = {}
    product_match = ai_raw.get("product_match", "")
    if product_match and product_match not in keywords:
        keywords.append(product_match.strip())
    try:
        pos_kw = json.loads(customer.positive_keywords) if customer.positive_keywords else {}
    except (json.JSONDecodeError, TypeError):
        pos_kw = {}
    for kw in list(pos_kw.keys())[:5]:
        if kw not in keywords:
            keywords.append(kw)
    return keywords


@router.post("/customers/{customer_id}/email-draft")
async def create_email_draft(
    customer_id: int,
    product_keywords: Optional[str] = Query(None, description="产品关键词，逗号分隔；不传则自动从客户记录提取"),
    language: Optional[str] = Query(None, description="开发信语言；不传则根据国家自动检测"),
    extra_context: Optional[str] = Query(None, description="补充信息（如报价细节、合作意向）"),
    db: Session = Depends(get_db),
    user=Depends(check_ai_analysis_permission),
):
    """为指定客户生成 AI 开发信草稿，并保存到客户记录

    - 语言自动检测：根据客户国家（country_language_map 130+ 国家）
    - 产品关键词驱动：用户可传 product_keywords，否则自动提取
    """
    customer = db.query(Customer).filter(Customer.id == customer_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="客户不存在")

    # 提取产品关键词
    if product_keywords:
        keywords = [k.strip() for k in product_keywords.split(",") if k.strip()]
    else:
        keywords = _get_customer_product_keywords(customer, db)

    if not keywords:
        raise HTTPException(status_code=400, detail="没有可用的产品关键词，请手动输入产品关键词")

    # 解析 AI 原始结果中的附加信息（V5.3 阶段3：优先取最新 analysis_run）
    needs_identified = []
    product_match = ""
    ai_raw = {}
    latest_run = list_analysis_runs(db, customer.id, limit=1)
    if latest_run and latest_run[0].raw_json:
        try:
            ai_raw = json.loads(latest_run[0].raw_json)
        except (json.JSONDecodeError, TypeError):
            ai_raw = {}
    if not ai_raw:
        try:
            ai_raw = json.loads(customer.ai_raw_json) if customer.ai_raw_json else {}
        except (json.JSONDecodeError, TypeError):
            ai_raw = {}
    needs_identified = ai_raw.get("needs_identified", []) or []
    product_match = ai_raw.get("product_match", "")

    draft = await generate_email_draft(
        company_name=customer.company_name or "",
        country=customer.country or "",
        product_keywords=keywords,
        company_type=customer.company_type or "",
        ai_summary=customer.ai_summary or "",
        sales_hook=customer.sales_hook or "",
        target_position=customer.target_position or "",
        identified_projects=customer.identified_projects or "",
        needs_identified=needs_identified,
        product_match=product_match,
        language=language or "auto",
        user_id=user.id,
        extra_context=extra_context or "",
    )

    if not draft:
        raise HTTPException(status_code=502, detail="开发信生成失败，请检查 LLM API 配置")

    # 保存草稿到客户记录
    customer.email_draft = json.dumps(draft, ensure_ascii=False)
    db.commit()
    return {"message": "开发信已生成", "customer_id": customer.id, **draft}


# ═══════════════════════════════════════════
# V5.3 阶段2：智能分析历史（官网快照 / AI 运行 / 评分快照）
# ═══════════════════════════════════════════

def _analysis_run_to_dict(r) -> dict:
    try:
        needs = json.loads(r.needs_identified) if r.needs_identified else []
    except (json.JSONDecodeError, TypeError):
        needs = []
    return {
        "id": r.id,
        "status": r.status or "success",
        "model": r.model or "",
        "provider": r.provider or "",
        "company_type": r.company_type or "",
        "summary": r.summary or "",
        "sales_hook": r.sales_hook or "",
        "target_position": r.target_position or "",
        "identified_projects": r.identified_projects or "",
        "analysis_reason": r.analysis_reason or "",
        "buyer_intent_score": r.buyer_intent_score,
        "is_price_inquiry": bool(r.is_price_inquiry),
        "address_city": r.address_city or "",
        "needs_identified": needs,
        "product_match": r.product_match or "",
        "error_message": r.error_message or "",
        # V6.0 Robotics Lead Qualification
        "customer_type": r.customer_type or r.company_type or "",
        "industry": r.industry or "",
        "total_score": r.total_score,
        "lead_grade": r.lead_grade or "",
        "recommended_action": r.recommended_action or "",
        "score_breakdown": {
            "product_fit": r.product_fit_score,
            "application_fit": r.application_fit_score,
            "customer_type": r.customer_type_score,
            "commercial_probability": r.commercial_probability_score,
            "technical_fit": r.technical_fit_score,
            "geographic_fit": r.geographic_score,
            "credibility": r.credibility_score,
        },
        "recommended_products": _parse_json_list(r.recommended_products),
        "likely_use_cases": _parse_json_list(r.likely_use_cases),
        "evidence": _parse_json_list(r.evidence),
        "negative_flags": _parse_json_list(r.negative_flags),
        "confidence": r.confidence,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


@router.get("/customers/{customer_id}/intelligence-history")
def get_intelligence_history(
    customer_id: int,
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    """获取客户智能分析历史（AI 运行 + 评分快照，倒序）"""
    customer = db.query(Customer).filter(Customer.id == customer_id).first()
    if not customer:
        raise HTTPException(status_code=404, detail="客户不存在")

    runs = list_analysis_runs(db, customer_id, limit=limit)
    scores = list_score_snapshots(db, customer_id, limit=limit)
    return {
        "summary": get_analysis_summary(db, customer_id),
        "analysis_runs": [_analysis_run_to_dict(r) for r in runs],
        "score_snapshots": [
            {
                "id": s.id,
                "analysis_run_id": s.analysis_run_id,
                "total_score": s.total_score,
                "priority": s.priority or "",
                "industry_score": s.industry_score,
                "project_score": s.project_score,
                "company_type_score": s.company_type_score,
                "country_score": s.country_score,
                "contact_score": s.contact_score,
                "created_at": s.created_at.isoformat() if s.created_at else None,
            }
            for s in scores
        ],
    }
