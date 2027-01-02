"""询盘接入、列表查询、详情与重新分类 API（Stage 2 & Stage 3）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import asc, desc, or_, select
from sqlalchemy.orm import Session

from app.api.deps import get_app_settings, get_db
from app.api.errors import AppError
from app.config import Settings
from app.db.models import Classification, Company, Contact, HubSpotSyncLog, Inquiry, ReviewHistory
from app.services.email_parser import (
    EmailParseError,
    parse_csv_bytes,
    parse_eml_bytes,
    parse_manual_text,
)
from app.services.ingestion_service import ingest_parsed_email
from app.services.inquiry_pipeline import build_effective_decision, classify_inquiry

router = APIRouter(prefix="/inquiries", tags=["inquiries"])


class ManualTextIngestRequest(BaseModel):
    raw_email_text: str = ""
    sender_name: str | None = None
    sender_email: str | None = None
    company_name: str | None = None
    phone: str | None = None
    subject: str | None = None
    received_at: str | None = None
    message_id: str | None = None
    auto_classify: bool = True


def serialize_classification(cls: Classification) -> dict[str, Any]:
    raw = cls.raw_engine_output if isinstance(cls.raw_engine_output, dict) else {}
    return {
        "id": cls.id,
        "inquiry_id": cls.inquiry_id,
        "version": cls.version,
        "is_latest": bool(cls.is_latest),
        "engine_name": cls.engine_name,
        "model_version": cls.model_version,
        "inquiry_intent": cls.inquiry_intent,
        "customer_type": cls.customer_type,
        "industry": cls.industry,
        "product_category": cls.product_category,
        "buying_stage": cls.buying_stage,
        "urgency": cls.urgency,
        "is_icp": cls.is_icp,
        "worth_follow_up": bool(cls.worth_follow_up),
        "overall_confidence": cls.overall_confidence,
        "field_confidences": cls.field_confidences,
        "reason_codes": cls.reason_codes,
        "ai_lead_score": cls.ai_lead_score,
        "ai_priority": cls.ai_priority,
        "score_breakdown": cls.score_breakdown,
        "is_simulation": bool(raw.get("is_simulation", True)),
        "evaluation_status": str(raw.get("evaluation_status", "unevaluated")),
        "created_at": cls.created_at.isoformat() if cls.created_at else None,
    }


def serialize_review(rev: ReviewHistory) -> dict[str, Any]:
    return {
        "id": rev.id,
        "inquiry_id": rev.inquiry_id,
        "classification_id": rev.classification_id,
        "reviewer_name": rev.reviewer_name,
        "action": rev.action,
        "overridden_fields": rev.overridden_fields,
        "previous_values": rev.previous_values,
        "final_values": rev.final_values,
        "recalculated_lead_score": rev.recalculated_lead_score,
        "recalculated_priority": rev.recalculated_priority,
        "comment": rev.comment,
        "created_at": rev.created_at.isoformat() if rev.created_at else None,
    }


def serialize_sync_log(log: HubSpotSyncLog) -> dict[str, Any]:
    return {
        "id": log.id,
        "inquiry_id": log.inquiry_id,
        "idempotency_key": log.idempotency_key,
        "sync_mode": log.sync_mode,
        "is_dry_run": bool(log.is_dry_run),
        "status": log.status,
        "attempt_count": log.attempt_count,
        "hubspot_company_id": log.hubspot_company_id,
        "hubspot_contact_id": log.hubspot_contact_id,
        "association_created": bool(log.association_created),
        "request_payload_sanitized": log.request_payload_sanitized,
        "response_summary": log.response_summary,
        "error_message": log.error_message,
        "started_at": log.started_at.isoformat() if log.started_at else None,
        "completed_at": log.completed_at.isoformat() if log.completed_at else None,
    }


def serialize_inquiry_summary(session: Session, inq: Inquiry) -> dict[str, Any]:
    latest_cls = session.execute(
        select(Classification).where(
            Classification.inquiry_id == inq.id,
            Classification.is_latest.is_(True),
        )
    ).scalar_one_or_none()
    reviews = session.execute(
        select(ReviewHistory).where(ReviewHistory.inquiry_id == inq.id).order_by(ReviewHistory.created_at, ReviewHistory.id)
    ).scalars().all()
    eff = build_effective_decision(latest_cls, list(reviews))
    return {
        "id": inq.id,
        "source_type": inq.source_type,
        "source_filename": inq.source_filename,
        "sender_name": inq.sender_name,
        "sender_email": inq.sender_email,
        "sender_domain": inq.sender_domain,
        "parsed_company_name": inq.parsed_company_name,
        "parsed_phone": inq.parsed_phone,
        "subject": inq.subject,
        "received_at": inq.received_at.isoformat() if inq.received_at else None,
        "processing_status": inq.processing_status,
        "review_status": inq.review_status,
        "sync_status": inq.sync_status,
        "ai_lead_score": latest_cls.ai_lead_score if latest_cls else None,
        "current_lead_score": inq.current_lead_score,
        "current_priority": inq.current_priority,
        "overall_confidence": latest_cls.overall_confidence if latest_cls else None,
        "effective_decision": eff["effective_values"],
        "has_human_override": eff["has_human_override"],
        "created_at": inq.created_at.isoformat() if inq.created_at else None,
    }


def _ingest_response(outcome, response: Response) -> dict[str, Any]:
    if outcome.duplicate:
        response.status_code = 200
        return {
            "duplicate": True,
            "existing_inquiry_id": outcome.inquiry.id,
            "matched_by": outcome.matched_by,
            "inquiry_id": outcome.inquiry.id,
        }
    response.status_code = 201
    inq = outcome.inquiry
    return {
        "duplicate": False,
        "inquiry_id": inq.id,
        "parsed": {
            "sender_name": inq.sender_name,
            "sender_email": inq.sender_email,
            "sender_domain": inq.sender_domain,
            "company_name": inq.parsed_company_name,
            "phone": inq.parsed_phone,
            "subject": inq.subject,
            "received_at": inq.received_at.isoformat() if inq.received_at else None,
            "message_id": inq.message_id,
            "attachments_meta": inq.attachments_meta,
        },
        "attachments_meta": inq.attachments_meta,
        "classification": serialize_classification(outcome.classification) if outcome.classification else None,
        "current_lead_score": inq.current_lead_score,
        "current_priority": inq.current_priority,
        "review_status": inq.review_status,
    }


@router.post("/ingest/text")
def ingest_text(
    payload: ManualTextIngestRequest,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    try:
        parsed = parse_manual_text(
            payload.raw_email_text,
            sender_name=payload.sender_name,
            sender_email=payload.sender_email,
            company_name=payload.company_name,
            phone=payload.phone,
            subject=payload.subject,
            received_at=payload.received_at,
            message_id=payload.message_id,
        )
    except EmailParseError as exc:
        raise AppError(400, "EMAIL_PARSE_ERROR", str(exc)) from exc

    outcome = ingest_parsed_email(
        db,
        parsed,
        source_type="manual_text",
        auto_classify=payload.auto_classify,
        settings=settings,
    )
    db.commit()
    return _ingest_response(outcome, response)


@router.post("/ingest/eml")
def ingest_eml(
    response: Response,
    file: UploadFile = File(...),
    auto_classify: bool = Form(True),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    filename = (file.filename or "").strip()
    content_type = (file.content_type or "").lower()
    if not filename.lower().endswith(".eml") and content_type != "message/rfc822":
        raise AppError(400, "INVALID_FILE_TYPE", "仅支持上传 .eml（message/rfc822）邮件文件。")

    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    raw_bytes = file.file.read(max_bytes + 1)
    if len(raw_bytes) > max_bytes:
        raise AppError(413, "FILE_TOO_LARGE", f"文件大小超过上限（最大 {settings.max_upload_size_mb} MB）。")

    try:
        parsed = parse_eml_bytes(raw_bytes, filename=filename)
    except EmailParseError as exc:
        raise AppError(400, "EML_PARSE_ERROR", str(exc)) from exc

    outcome = ingest_parsed_email(
        db,
        parsed,
        source_type="eml_upload",
        source_filename=filename or None,
        auto_classify=auto_classify,
        settings=settings,
    )
    db.commit()
    return _ingest_response(outcome, response)


@router.post("/ingest/csv")
async def ingest_csv(
    file: UploadFile = File(...),
    auto_classify: bool = Form(True),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    filename = (file.filename or "").strip()
    if not filename.lower().endswith(".csv"):
        raise AppError(400, "INVALID_FILE_TYPE", "仅支持上传 .csv 文件。")

    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    raw_bytes = await file.read()
    if len(raw_bytes) > max_bytes:
        raise AppError(413, "FILE_TOO_LARGE", f"文件大小超过上限（最大 {settings.max_upload_size_mb} MB）。")

    try:
        rows = parse_csv_bytes(raw_bytes, max_rows=settings.csv_max_rows_per_import)
    except EmailParseError as exc:
        raise AppError(400, "CSV_PARSE_ERROR", str(exc)) from exc

    created_count = 0
    duplicate_count = 0
    failed_count = 0
    results: list[dict[str, Any]] = []

    for row in rows:
        if row.error or row.parsed is None:
            failed_count += 1
            results.append({"row": row.row_number, "status": "failed", "error": row.error or "解析失败"})
            continue
        try:
            outcome = ingest_parsed_email(
                db,
                row.parsed,
                source_type="csv_import",
                source_filename=filename or None,
                auto_classify=auto_classify,
                settings=settings,
            )
            if outcome.duplicate:
                duplicate_count += 1
                results.append(
                    {
                        "row": row.row_number,
                        "status": "duplicate",
                        "existing_inquiry_id": outcome.inquiry.id,
                        "matched_by": outcome.matched_by,
                    }
                )
            else:
                created_count += 1
                results.append({"row": row.row_number, "status": "created", "inquiry_id": outcome.inquiry.id})
        except Exception as exc:
            failed_count += 1
            results.append({"row": row.row_number, "status": "failed", "error": str(exc)})

    db.commit()
    return {
        "total_rows": len(rows),
        "created_count": created_count,
        "duplicate_count": duplicate_count,
        "failed_count": failed_count,
        "results": results,
    }


@router.get("")
def list_inquiries(
    q: str | None = Query(default=None),
    review_status: str | None = Query(default=None),
    sync_status: str | None = Query(default=None),
    priority: str | None = Query(default=None),
    industry: str | None = Query(default=None),
    product_category: str | None = Query(default=None),
    inquiry_intent: str | None = Query(default=None),
    min_score: int | None = Query(default=None, ge=0, le=100),
    max_score: int | None = Query(default=None, ge=0, le=100),
    sort_by: str = Query(default="received_at"),
    sort_order: str = Query(default="desc"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(Inquiry)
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
    if min_score is not None:
        stmt = stmt.where(Inquiry.current_lead_score >= min_score)
    if max_score is not None:
        stmt = stmt.where(Inquiry.current_lead_score <= max_score)

    sort_cols = {
        "received_at": Inquiry.received_at,
        "current_lead_score": Inquiry.current_lead_score,
        "created_at": Inquiry.created_at,
    }
    col = sort_cols.get(sort_by, Inquiry.received_at)
    order_fn = asc if sort_order.lower() == "asc" else desc
    stmt = stmt.order_by(order_fn(col), desc(Inquiry.id))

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
    start = (page - 1) * page_size
    paged = items[start : start + page_size]
    return {
        "items": paged,
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/{inquiry_id}")
def get_inquiry_detail(
    inquiry_id: int,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    inq = db.get(Inquiry, inquiry_id)
    if inq is None:
        raise AppError(404, "INQUIRY_NOT_FOUND", f"未找到询盘 #{inquiry_id}。")

    contact = db.get(Contact, inq.contact_id) if inq.contact_id else None
    company = db.get(Company, inq.company_id) if inq.company_id else None
    classifications = db.execute(
        select(Classification).where(Classification.inquiry_id == inq.id).order_by(Classification.version)
    ).scalars().all()
    reviews = db.execute(
        select(ReviewHistory).where(ReviewHistory.inquiry_id == inq.id).order_by(ReviewHistory.created_at, ReviewHistory.id)
    ).scalars().all()
    sync_logs = db.execute(
        select(HubSpotSyncLog).where(HubSpotSyncLog.inquiry_id == inq.id).order_by(desc(HubSpotSyncLog.started_at), desc(HubSpotSyncLog.id))
    ).scalars().all()

    latest_cls = next((c for c in reversed(classifications) if c.is_latest), classifications[-1] if classifications else None)
    eff = build_effective_decision(latest_cls, list(reviews))

    return {
        "id": inq.id,
        "source_type": inq.source_type,
        "source_filename": inq.source_filename,
        "message_id": inq.message_id,
        "content_hash": inq.content_hash,
        "sender_name": inq.sender_name,
        "sender_email": inq.sender_email,
        "sender_domain": inq.sender_domain,
        "parsed_company_name": inq.parsed_company_name,
        "parsed_phone": inq.parsed_phone,
        "subject": inq.subject,
        "body_text": inq.body_text,
        "raw_content": inq.raw_content,
        "attachments_meta": inq.attachments_meta,
        "received_at": inq.received_at.isoformat() if inq.received_at else None,
        "processing_status": inq.processing_status,
        "review_status": inq.review_status,
        "sync_status": inq.sync_status,
        "current_lead_score": inq.current_lead_score,
        "current_priority": inq.current_priority,
        "contact": {
            "id": contact.id,
            "full_name": contact.full_name,
            "email": contact.email,
            "phone": contact.phone,
            "is_free_email": bool(contact.is_free_email),
            "hubspot_contact_id": contact.hubspot_contact_id,
        } if contact else None,
        "company": {
            "id": company.id,
            "name": company.name,
            "domain": company.domain,
            "hubspot_company_id": company.hubspot_company_id,
        } if company else None,
        "classifications": [serialize_classification(c) for c in classifications],
        "latest_classification": serialize_classification(latest_cls) if latest_cls else None,
        "review_history": [serialize_review(r) for r in reviews],
        "effective_decision": eff,
        "hubspot_sync_logs": [serialize_sync_log(s) for s in sync_logs],
    }


@router.post("/{inquiry_id}/classify", status_code=201)
def reclassify_inquiry(
    inquiry_id: int,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    inq = db.get(Inquiry, inquiry_id)
    if inq is None:
        raise AppError(404, "INQUIRY_NOT_FOUND", f"未找到询盘 #{inquiry_id}。")

    cls = classify_inquiry(db, inq, settings=settings)
    db.commit()
    return {
        "inquiry_id": inq.id,
        "classification": serialize_classification(cls),
        "current_lead_score": inq.current_lead_score,
        "current_priority": inq.current_priority,
    }
