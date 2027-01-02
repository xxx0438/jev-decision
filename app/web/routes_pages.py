"""Stage 7 前端页面与 HTMX 片段路由（Jinja2 + HTMX + Tailwind CSS）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from typing import Any

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_app_settings, get_db
from app.api.routes_analytics import compute_analytics_overview
from app.api.routes_inquiries import serialize_classification, serialize_inquiry_summary, serialize_review, serialize_sync_log
from app.config import Settings
from app.db.models import Classification, Company, Contact, HubSpotSyncLog, Inquiry, ReviewHistory, TaxonomyCategory
from app.db.seed import DEFAULT_SCORING_WEIGHTS
from app.schemas.classification import BuyingStage, CustomerType, InquiryIntent, IsIcp, Urgency
from app.services.hubspot_sync import list_eligible_inquiries, sync_inquiries_to_hubspot
from app.services.inquiry_pipeline import build_effective_decision, classify_inquiry
from app.services.lead_scorer import load_scoring_weights
from app.services.review_service import get_review_queue, submit_review, undo_review

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

UTC_PLUS_8 = timezone(timedelta(hours=8))


def format_utc8(dt: datetime | str | None) -> str:
    if dt is None:
        return "-"
    if isinstance(dt, str):
        try:
            s = dt[:-1] + "+00:00" if dt.endswith("Z") else dt
            dt = datetime.fromisoformat(s)
        except ValueError:
            return dt
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(UTC_PLUS_8).strftime("%Y-%m-%d %H:%M UTC+8")


templates.env.filters["utc8"] = format_utc8

router = APIRouter(tags=["web"])


def _base_context(request: Request, db: Session, settings: Settings, active_nav: str) -> dict[str, Any]:
    pending_count = db.execute(
        select(func.count(Inquiry.id)).where(Inquiry.review_status == "pending_review")
    ).scalar_one()
    eligible_count = db.execute(
        select(func.count(Inquiry.id)).where(Inquiry.review_status == "approved", Inquiry.sync_status != "synced")
    ).scalar_one()
    return {
        "request": request,
        "active_nav": active_nav,
        "pending_badge": int(pending_count),
        "sync_badge": int(eligible_count),
        "decision_mode": settings.effective_decision_engine_mode,
        "hubspot_mode": settings.effective_hubspot_sync_mode,
        "has_typesafe_key": settings.has_typesafe_key,
        "has_hubspot_token": settings.has_hubspot_token,
    }


def _load_categories(db: Session, *, include_inactive: bool = False) -> tuple[list[TaxonomyCategory], list[TaxonomyCategory]]:
    stmt = select(TaxonomyCategory).order_by(TaxonomyCategory.sort_order, TaxonomyCategory.id)
    if not include_inactive:
        stmt = stmt.where(TaxonomyCategory.is_active.is_(True))
    rows = db.execute(stmt).scalars().all()
    industries = [r for r in rows if r.category_type == "industry"]
    products = [r for r in rows if r.category_type == "product_category"]
    return industries, products


REVIEW_ACTION_ZH = {"approve": "批准", "reject": "拒绝", "override_only": "仅保存修正"}
PRIORITY_ZH = {"urgent": "紧急", "high": "高", "medium": "中", "low": "低"}
REVIEW_STATUS_ZH = {"pending_review": "待复核", "approved": "已批准", "rejected": "已拒绝"}
SYNC_STATUS_ZH = {"not_synced": "未同步", "synced": "已同步", "failed": "同步失败", "pending": "待同步"}
templates.env.globals["review_status_zh"] = REVIEW_STATUS_ZH
templates.env.globals["sync_status_zh"] = SYNC_STATUS_ZH
ATTACHMENT_STATUS_ZH = {
    "ok": "已读取", "partial": "部分读取", "no_text": "没有文字层", "unsupported": "不支持的格式", "encrypted": "有密码",
    "rejected": "超出安全限制，未读取", "dependency_missing": "缺少读取组件", "timeout": "读取超时", "failed": "读取失败",
    "skipped": "已跳过",
}
ATTACHMENT_FIELD_ZH = {
    "part_names": "零件/产品名称", "part_numbers": "零件号", "materials": "材料", "quantities": "数量",
    "tolerances": "公差", "surface_finishes": "表面处理", "drawings": "图纸", "delivery_dates": "交期",
    "destinations": "目的地", "incoterms": "贸易术语", "certifications": "认证/证书",
}
templates.env.globals["attachment_status_zh"] = ATTACHMENT_STATUS_ZH
templates.env.globals["attachment_field_zh"] = ATTACHMENT_FIELD_ZH


def _latest_review_id(db: Session, inquiry_id: int) -> int | None:
    return db.execute(
        select(ReviewHistory.id)
        .where(ReviewHistory.inquiry_id == inquiry_id)
        .order_by(desc(ReviewHistory.created_at), desc(ReviewHistory.id))
        .limit(1)
    ).scalar_one_or_none()


def _pending_ids(db: Session, *, priority: str | None = None, low_confidence: bool = False) -> list[int]:
    queue = get_review_queue(
        db,
        priority=priority or None,
        max_confidence=0.7 if low_confidence else None,
        page=1,
        page_size=100000,
    )
    return [int(it["id"]) for it in queue["items"]]


def _labeling_progress(db: Session) -> dict[str, int]:
    total = int(db.execute(select(func.count(Inquiry.id))).scalar_one())
    pending = int(
        db.execute(select(func.count(Inquiry.id)).where(Inquiry.review_status == "pending_review")).scalar_one()
    )
    return {"total": total, "pending": pending, "reviewed": total - pending}


def _saved_banner(
    db: Session,
    *,
    saved_inquiry: int | None,
    saved_review: int | None,
    undone_inquiry: int | None,
    undo_error: str | None,
) -> dict[str, Any] | None:
    """保存/撤销后的提示条。只有该次复核仍是这条询盘最近一次复核时才提供撤销。"""
    if undo_error:
        return {"kind": "error", "message": undo_error}
    if undone_inquiry is not None:
        inq = db.get(Inquiry, undone_inquiry)
        if inq is None:
            return None
        return {
            "kind": "undone",
            "inquiry_id": inq.id,
            "subject": inq.subject,
            "message": f"已撤销 #{inq.id} 的上一次标注，这条询盘已恢复到标注前的状态。",
        }
    if saved_inquiry is None or saved_review is None:
        return None
    inq = db.get(Inquiry, saved_inquiry)
    rev = db.get(ReviewHistory, saved_review)
    if inq is None or rev is None or rev.inquiry_id != inq.id:
        return None
    latest = _latest_review_id(db, inq.id) == rev.id
    if not latest:
        return None
    action_zh = REVIEW_ACTION_ZH.get(rev.action, rev.action)
    changed = list((rev.overridden_fields or {}).keys())
    head = f"已保存 #{inq.id} 的人工标注：{action_zh}" + (f"，修正了 {len(changed)} 个字段" if changed else "") + "。"
    if rev.action == "override_only":
        # 「仅保存修正」不会结束复核：按保存后的实际状态说明，不提示继续下一条。
        if inq.review_status == "pending_review":
            tail = f"#{inq.id} 仍是待复核，需要批准或拒绝后才算处理完。"
        else:
            tail = f"#{inq.id} 当前状态：{REVIEW_STATUS_ZH.get(inq.review_status, inq.review_status)}。"
    else:
        tail = "可以继续处理下一条待复核。"
    return {
        "kind": "saved",
        "inquiry_id": inq.id,
        "review_id": rev.id,
        "subject": inq.subject,
        "action": rev.action,
        "changed": changed,
        "message": head + tail,
    }


def _queue_url(**params: Any) -> str:
    clean = {k: v for k, v in params.items() if v not in (None, "", False)}
    return "/review-queue" + ("?" + urlencode(clean) if clean else "")


def _pagination_qs(**filters: str | None) -> str:
    """把当前筛选条件编码为查询串前缀（以 & 结尾），供分页链接保留筛选。"""
    pairs = [(k, v) for k, v in filters.items() if v]
    return (urlencode(pairs) + "&") if pairs else ""


def _query_inquiries(
    db: Session,
    *,
    q: str | None = None,
    review_status: str | None = None,
    sync_status: str | None = None,
    priority: str | None = None,
    industry: str | None = None,
    product_category: str | None = None,
    inquiry_intent: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    stmt = select(Inquiry).order_by(desc(Inquiry.received_at), desc(Inquiry.id))
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Inquiry.subject.ilike(like),
                Inquiry.sender_name.ilike(like),
                Inquiry.sender_email.ilike(like),
                Inquiry.parsed_company_name.ilike(like),
            )
        )
    if review_status:
        stmt = stmt.where(Inquiry.review_status == review_status)
    if sync_status:
        stmt = stmt.where(Inquiry.sync_status == sync_status)
    if priority:
        stmt = stmt.where(Inquiry.current_priority == priority)

    all_rows = db.execute(stmt).scalars().all()
    items: list[dict[str, Any]] = []
    for inq in all_rows:
        summary = serialize_inquiry_summary(db, inq)
        eff = summary["effective_decision"]
        if industry and eff.get("industry") != industry:
            continue
        if product_category and eff.get("product_category") != product_category:
            continue
        if inquiry_intent and eff.get("inquiry_intent") != inquiry_intent:
            continue
        items.append(summary)
    total = len(items)
    # 超出最后一页时回到最后一页，避免显示“第 9 / 3 页”和空表。
    total_pages = max(1, (total + page_size - 1) // page_size) if page_size else 1
    if page > total_pages:
        page = total_pages
    start = (page - 1) * page_size
    return {"items": items[start : start + page_size], "total": total, "page": page, "page_size": page_size}


@router.get("/", response_class=HTMLResponse)
def page_dashboard(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
):
    ctx = _base_context(request, db, settings, "dashboard")
    total_inquiries = int(db.execute(select(func.count(Inquiry.id))).scalar_one())
    week_ago = datetime.now(timezone.utc) - timedelta(days=7)
    recent_7d = int(db.execute(select(func.count(Inquiry.id)).where(Inquiry.received_at >= week_ago)).scalar_one())
    high_priority = int(db.execute(select(func.count(Inquiry.id)).where(Inquiry.current_lead_score >= 60)).scalar_one())
    synced_count = int(db.execute(select(func.count(Inquiry.id)).where(Inquiry.sync_status == "synced")).scalar_one())

    top_rows = db.execute(
        select(Inquiry).order_by(desc(Inquiry.current_lead_score), desc(Inquiry.received_at), desc(Inquiry.id)).limit(10)
    ).scalars().all()
    top_inquiries = [serialize_inquiry_summary(db, i) for i in top_rows]

    recent_reviews = db.execute(
        select(ReviewHistory).order_by(desc(ReviewHistory.created_at), desc(ReviewHistory.id)).limit(5)
    ).scalars().all()
    recent_syncs = db.execute(
        select(HubSpotSyncLog).order_by(desc(HubSpotSyncLog.started_at), desc(HubSpotSyncLog.id)).limit(5)
    ).scalars().all()

    ctx.update(
        {
            "kpis": {
                "total": total_inquiries,
                "recent_7d": recent_7d,
                "pending_review": ctx["pending_badge"],
                "high_priority": high_priority,
                "synced": synced_count,
            },
            "top_inquiries": top_inquiries,
            "recent_reviews": [serialize_review(r) for r in recent_reviews],
            "recent_syncs": [serialize_sync_log(s) for s in recent_syncs],
        }
    )
    return templates.TemplateResponse(request, "dashboard.html", ctx)


@router.get("/inquiries", response_class=HTMLResponse)
def page_inquiries(
    request: Request,
    q: str | None = Query(default=None),
    review_status: str | None = Query(default=None),
    sync_status: str | None = Query(default=None),
    priority: str | None = Query(default=None),
    industry: str | None = Query(default=None),
    product_category: str | None = Query(default=None),
    inquiry_intent: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
):
    ctx = _base_context(request, db, settings, "inquiries")
    industries, products = _load_categories(db, include_inactive=True)
    data = _query_inquiries(
        db,
        q=q,
        review_status=review_status,
        sync_status=sync_status,
        priority=priority,
        industry=industry,
        product_category=product_category,
        inquiry_intent=inquiry_intent,
        page=page,
    )
    ctx.update(
        {
            "table": data,
            "industries": industries,
            "products": products,
            "intents": [e.value for e in InquiryIntent],
            "pagination_qs": _pagination_qs(
                q=q, review_status=review_status, sync_status=sync_status, priority=priority,
                industry=industry, product_category=product_category, inquiry_intent=inquiry_intent,
            ),
            "filters": {
                "q": q or "",
                "review_status": review_status or "",
                "sync_status": sync_status or "",
                "priority": priority or "",
                "industry": industry or "",
                "product_category": product_category or "",
                "inquiry_intent": inquiry_intent or "",
            },
        }
    )
    return templates.TemplateResponse(request, "inquiries.html", ctx)


@router.get("/partials/inquiries-table", response_class=HTMLResponse)
def partial_inquiries_table(
    request: Request,
    q: str | None = Query(default=None),
    review_status: str | None = Query(default=None),
    sync_status: str | None = Query(default=None),
    priority: str | None = Query(default=None),
    industry: str | None = Query(default=None),
    product_category: str | None = Query(default=None),
    inquiry_intent: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    db: Session = Depends(get_db),
):
    data = _query_inquiries(
        db,
        q=q,
        review_status=review_status,
        sync_status=sync_status,
        priority=priority,
        industry=industry,
        product_category=product_category,
        inquiry_intent=inquiry_intent,
        page=page,
    )
    return templates.TemplateResponse(
        request,
        "partials/inquiries_table.html",
        {
            "request": request,
            "table": data,
            "pagination_qs": _pagination_qs(
                q=q, review_status=review_status, sync_status=sync_status, priority=priority,
                industry=industry, product_category=product_category, inquiry_intent=inquiry_intent,
            ),
        },
    )


@router.get("/inquiries/{inquiry_id}", response_class=HTMLResponse)
def page_inquiry_detail(
    inquiry_id: int,
    request: Request,
    saved_inquiry: int | None = Query(default=None),
    saved_review: int | None = Query(default=None),
    undone: int | None = Query(default=None),
    undo_error: str | None = Query(default=None),
    label_next: bool = Query(default=False),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
):
    inq = db.get(Inquiry, inquiry_id)
    if inq is None:
        return HTMLResponse("<h1>404 - Inquiry Not Found</h1>", status_code=404)

    ctx = _base_context(request, db, settings, "inquiries")
    contact = db.get(Contact, inq.contact_id) if inq.contact_id else None
    company = db.get(Company, inq.company_id) if inq.company_id else None
    classifications = db.execute(
        select(Classification).where(Classification.inquiry_id == inq.id).order_by(Classification.version)
    ).scalars().all()
    reviews = db.execute(
        select(ReviewHistory).where(ReviewHistory.inquiry_id == inq.id).order_by(desc(ReviewHistory.created_at), desc(ReviewHistory.id))
    ).scalars().all()
    sync_logs = db.execute(
        select(HubSpotSyncLog).where(HubSpotSyncLog.inquiry_id == inq.id).order_by(desc(HubSpotSyncLog.started_at), desc(HubSpotSyncLog.id))
    ).scalars().all()
    latest_cls = next((c for c in reversed(classifications) if c.is_latest), classifications[-1] if classifications else None)
    eff = build_effective_decision(latest_cls, list(reversed(reviews)))
    industries, products = _load_categories(db, include_inactive=False)
    pending_ids = _pending_ids(db)
    next_pending_id = next((i for i in pending_ids if i != inq.id), None)
    position = pending_ids.index(inq.id) + 1 if inq.id in pending_ids else None

    ctx.update(
        {
            "labeling_progress": _labeling_progress(db),
            "next_pending_id": next_pending_id,
            "pending_position": position,
            "label_next": label_next,
            "saved_banner": _saved_banner(
                db,
                saved_inquiry=saved_inquiry,
                saved_review=saved_review,
                undone_inquiry=undone,
                undo_error=undo_error,
            ),
            "inquiry": inq,
            "contact": contact,
            "company": company,
            "latest_cls": serialize_classification(latest_cls) if latest_cls else None,
            "classifications": [serialize_classification(c) for c in classifications],
            "reviews": [serialize_review(r) for r in reviews],
            "sync_logs": [serialize_sync_log(s) for s in sync_logs],
            "effective": eff,
            "industries": industries,
            "products": products,
            "intents": [e.value for e in InquiryIntent],
            "customer_types": [e.value for e in CustomerType],
            "buying_stages": [e.value for e in BuyingStage],
            "urgencies": [e.value for e in Urgency],
            "is_icp_options": [e.value for e in IsIcp],
        }
    )
    return templates.TemplateResponse(request, "inquiry_detail.html", ctx)


@router.post("/inquiries/{inquiry_id}/review-form", response_class=HTMLResponse)
def form_submit_review(
    inquiry_id: int,
    action: str = Form(...),
    reviewer_name: str = Form("founder"),
    inquiry_intent: str | None = Form(None),
    customer_type: str | None = Form(None),
    industry: str | None = Form(None),
    product_category: str | None = Form(None),
    buying_stage: str | None = Form(None),
    urgency: str | None = Form(None),
    is_icp: str | None = Form(None),
    worth_follow_up: str | None = Form(None),
    company_name: str | None = Form(None),
    comment: str | None = Form(None),
    after_save: str | None = Form(None),
    reviewer_flow: str | None = Form(None),
    db: Session = Depends(get_db),
):
    overrides: dict[str, Any] = {}
    for k, v in (
        ("inquiry_intent", inquiry_intent),
        ("customer_type", customer_type),
        ("industry", industry),
        ("product_category", product_category),
        ("buying_stage", buying_stage),
        ("urgency", urgency),
        ("is_icp", is_icp),
        ("worth_follow_up", worth_follow_up),
        ("company_name", company_name),
    ):
        if v is not None and str(v).strip() != "":
            overrides[k] = v
    rev, _inq = submit_review(
        db,
        inquiry_id=inquiry_id,
        action=action,
        reviewer_name=reviewer_name,
        overrides=overrides,
        comment=comment,
    )
    rev_id = rev.id
    db.commit()
    if after_save == "next" and action == "override_only" and _inq.review_status == "pending_review":
        # 仅保存修正后这条仍待复核：留在本条详情页，方便接着批准或拒绝。
        return RedirectResponse(
            url=f"/inquiries/{inquiry_id}?" + urlencode({"saved_inquiry": inquiry_id, "saved_review": rev_id, "label_next": "true"}),
            status_code=303,
        )
    if after_save == "next":
        saved = {"saved_inquiry": inquiry_id, "saved_review": rev_id}
        candidates = [i for i in _pending_ids(db) if i != inquiry_id]
        if candidates:
            params = dict(saved)
            if reviewer_flow:
                params["label_next"] = "true"
            return RedirectResponse(
                url=f"/inquiries/{candidates[0]}?" + urlencode(params), status_code=303
            )
        return RedirectResponse(url=_queue_url(**saved), status_code=303)
    return RedirectResponse(url=f"/inquiries/{inquiry_id}", status_code=303)


@router.post("/inquiries/{inquiry_id}/reclassify-form", response_class=HTMLResponse)
def form_reclassify(
    inquiry_id: int,
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
):
    inq = db.get(Inquiry, inquiry_id)
    if inq is not None:
        classify_inquiry(db, inq, settings=settings)
        db.commit()
    resp = RedirectResponse(url=f"/inquiries/{inquiry_id}", status_code=303)
    if request.headers.get("hx-request"):
        # HTMX 提交：让浏览器整页跳转到详情，显示新版本分类
        return HTMLResponse("", status_code=200, headers={"HX-Redirect": f"/inquiries/{inquiry_id}"})
    return resp


def _prediction_for(db: Session, inquiry_id: int) -> dict[str, Any] | None:
    cls = db.execute(
        select(Classification).where(
            Classification.inquiry_id == inquiry_id,
            Classification.is_latest.is_(True),
        )
    ).scalar_one_or_none()
    if cls is None:
        return None
    return {
        "inquiry_intent": cls.inquiry_intent,
        "industry": cls.industry,
        "product_category": cls.product_category,
        "classification_id": cls.id,
        "version": cls.version,
    }


@router.get("/review-queue", response_class=HTMLResponse)
def page_review_queue(
    request: Request,
    priority: str | None = Query(default=None),
    low_confidence: bool = Query(default=False),
    saved_inquiry: int | None = Query(default=None),
    saved_review: int | None = Query(default=None),
    undone: int | None = Query(default=None),
    undo_error: str | None = Query(default=None),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
):
    ctx = _base_context(request, db, settings, "review_queue")
    queue = get_review_queue(
        db,
        priority=priority or None,
        max_confidence=0.7 if low_confidence else None,
        page=1,
        page_size=50,
    )
    for item in queue["items"]:
        item["prediction"] = _prediction_for(db, int(item["id"]))
        pred = item["prediction"]
        eff_values = item.get("effective_decision") or {}
        # 撤销会用覆盖把值写回预测值，has_human_override 仍为 true；
        # 只有生效值确实与 Jev 预测不同时才提示「已有人工修正」。
        item["human_differs_from_prediction"] = bool(pred) and any(
            eff_values.get(k) != pred.get(k) for k in ("inquiry_intent", "industry", "product_category")
        )
    industries, products = _load_categories(db, include_inactive=False)
    ctx.update(
        {
            "queue": queue,
            "selected_priority": priority or "",
            "low_confidence": low_confidence,
            "industries": industries,
            "products": products,
            "intents": [e.value for e in InquiryIntent],
            "priority_zh": PRIORITY_ZH,
            "labeling_progress": _labeling_progress(db),
            "saved_banner": _saved_banner(
                db,
                saved_inquiry=saved_inquiry,
                saved_review=saved_review,
                undone_inquiry=undone,
                undo_error=undo_error,
            ),
        }
    )
    return templates.TemplateResponse(request, "review_queue.html", ctx)


def _after_queue_save(
    db: Session,
    *,
    inquiry_id: int,
    review_id: int,
    priority: str | None,
    low_confidence: bool,
) -> RedirectResponse:
    """保存后回到队列：已处理的卡片离开队列，下一条待复核排在最前面。"""
    return RedirectResponse(
        url=_queue_url(
            priority=priority,
            low_confidence="true" if low_confidence else None,
            saved_inquiry=inquiry_id,
            saved_review=review_id,
        )
        + "#review-next",
        status_code=303,
    )


@router.post("/review-queue/{inquiry_id}/label", response_class=HTMLResponse)
def form_queue_label(
    inquiry_id: int,
    action: str = Form(...),
    inquiry_intent: str | None = Form(None),
    industry: str | None = Form(None),
    product_category: str | None = Form(None),
    reviewer_name: str = Form("founder"),
    priority: str | None = Form(None),
    low_confidence: str | None = Form(None),
    db: Session = Depends(get_db),
):
    overrides = {
        k: v
        for k, v in (
            ("inquiry_intent", inquiry_intent),
            ("industry", industry),
            ("product_category", product_category),
        )
        if v is not None and str(v).strip() != ""
    }
    rev, _inq = submit_review(
        db,
        inquiry_id=inquiry_id,
        action=action,
        reviewer_name=reviewer_name,
        overrides=overrides,
    )
    review_id = rev.id
    db.commit()
    return _after_queue_save(
        db,
        inquiry_id=inquiry_id,
        review_id=review_id,
        priority=priority,
        low_confidence=low_confidence == "true",
    )


@router.post("/review-queue/undo", response_class=HTMLResponse)
def form_undo_label(
    inquiry_id: int = Form(...),
    review_id: int = Form(...),
    return_to: str = Form("queue"),
    priority: str | None = Form(None),
    low_confidence: str | None = Form(None),
    db: Session = Depends(get_db),
):
    from app.api.errors import AppError

    error: str | None = None
    try:
        undo_review(db, inquiry_id=inquiry_id, review_id=review_id)
        db.commit()
    except AppError as exc:
        db.rollback()
        error = exc.message if hasattr(exc, "message") else str(exc)
    if return_to == "detail":
        params: dict[str, Any] = {"label_next": "true"}
        if error:
            params["undo_error"] = error
        else:
            params["undone"] = inquiry_id
        return RedirectResponse(url=f"/inquiries/{inquiry_id}?" + urlencode(params), status_code=303)
    params = {"priority": priority, "low_confidence": "true" if low_confidence == "true" else None}
    if error:
        params["undo_error"] = error
    else:
        params["undone"] = inquiry_id
    return RedirectResponse(url=_queue_url(**params), status_code=303)


@router.post("/partials/review-quick/{inquiry_id}", response_class=HTMLResponse)
def partial_review_quick(
    inquiry_id: int,
    action: str = Form(...),
    db: Session = Depends(get_db),
):
    submit_review(db, inquiry_id=inquiry_id, action=action, reviewer_name="founder")
    db.commit()
    return HTMLResponse("", status_code=200, headers={"HX-Trigger": "reviewUpdated"})


@router.get("/crm-sync", response_class=HTMLResponse)
def page_crm_sync(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
):
    ctx = _base_context(request, db, settings, "crm_sync")
    eligible = [serialize_inquiry_summary(db, i) for i in list_eligible_inquiries(db)]
    logs = db.execute(
        select(HubSpotSyncLog).order_by(desc(HubSpotSyncLog.started_at), desc(HubSpotSyncLog.id)).limit(50)
    ).scalars().all()
    ctx.update({"eligible": eligible, "logs": [serialize_sync_log(l) for l in logs]})
    return templates.TemplateResponse(request, "crm_sync.html", ctx)


@router.post("/partials/sync-action", response_class=HTMLResponse)
def partial_sync_action(
    request: Request,
    inquiry_ids: list[int] = Form(default=[]),
    dry_run: bool = Form(default=False),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
):
    if not inquiry_ids:
        return HTMLResponse("<div class=\"card text-red-700\">请先勾选至少一条已批准的询盘。</div>")
    results = sync_inquiries_to_hubspot(db, inquiry_ids=inquiry_ids, dry_run=dry_run, settings=settings)
    db.commit()
    return templates.TemplateResponse(request, "partials/sync_preview.html", {"request": request, "results": results, "dry_run": dry_run})


@router.get("/analytics", response_class=HTMLResponse)
def page_analytics(
    request: Request,
    days: int = Query(default=30, ge=0, le=3650),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
):
    ctx = _base_context(request, db, settings, "analytics")
    ctx["overview"] = compute_analytics_overview(db, days=days)
    return templates.TemplateResponse(request, "analytics.html", ctx)


@router.get("/partials/analytics-body", response_class=HTMLResponse)
def partial_analytics_body(
    request: Request,
    days: int = Query(default=30, ge=0, le=3650),
    db: Session = Depends(get_db),
):
    overview = compute_analytics_overview(db, days=days)
    return templates.TemplateResponse(request, "partials/analytics_body.html", {"request": request, "overview": overview})


def _label_return_context(request: Request) -> dict:
    """Label-return consent status for the settings page. Reads the consent file only, not inquiries."""
    from app.services.consented_export import consent_db_key
    from jev import label_return as lr

    try:
        return lr.status(consent_db_key(request.app.state.db_engine))
    except Exception:  # pragma: no cover - settings page must still render
        return {"consent": {"enabled": False, "agreed": False}, "label_return_enabled": False,
                "purpose": lr.PURPOSE, "history": [], "destination_configured": False, "destination": None}


def _export_consent_context(request: Request) -> dict:
    """Consent status for the settings page. Reads the consent file only, not inquiries."""
    from app.services.consented_export import consent_db_key
    from jev import consented_export as ce

    try:
        return ce.status(consent_db_key(request.app.state.db_engine))
    except Exception:  # pragma: no cover - settings page must still render
        return {"consent": {"enabled": False, "agreed": False}, "export_enabled": False, "purpose": ce.PURPOSE, "history": []}


@router.get("/settings", response_class=HTMLResponse)
def page_settings(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
):
    ctx = _base_context(request, db, settings, "settings")
    industries, products = _load_categories(db, include_inactive=True)
    weights = load_scoring_weights(db)
    ctx.update(
        {
            "industries": industries,
            "products": products,
            "weights": weights,
            "default_weights": DEFAULT_SCORING_WEIGHTS,
            "export_consent": _export_consent_context(request),
            "export_msg": request.query_params.get("export_msg"),
            "label_return": _label_return_context(request),
            "label_return_msg": request.query_params.get("label_return_msg"),
            "runtime": {
                "app_env": settings.app_env,
                "decision_engine_mode": settings.effective_decision_engine_mode,
                "typesafe_model_name": settings.typesafe_model_name,
                "hubspot_sync_mode": settings.effective_hubspot_sync_mode,
                "has_typesafe_key": settings.has_typesafe_key,
                "has_hubspot_token": settings.has_hubspot_token,
            },
        }
    )
    from app.web.routes_export_consent import CSRF_COOKIE, new_form_token

    token = request.cookies.get(CSRF_COOKIE) or ""
    fresh = len(token) < 32
    if fresh:
        token = new_form_token()
    ctx["export_csrf_token"] = token
    response = templates.TemplateResponse(request, "settings.html", ctx)
    if fresh:
        response.set_cookie(
            CSRF_COOKIE, token, httponly=True, samesite="strict", path="/settings",
            secure=request.url.scheme == "https",
        )
    return response
