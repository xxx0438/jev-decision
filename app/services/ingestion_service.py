"""询盘接入服务：串联解析、去重、公司/联系人归并、建单与自动分类。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import Classification, Inquiry
from app.services.deduplication import find_duplicate_inquiry, upsert_company_and_contact
from app.services.email_parser import ParsedEmail
from app.services.inquiry_pipeline import classify_inquiry
from jev.attachments import extract_parts


@dataclass
class IngestionOutcome:
    duplicate: bool
    inquiry: Inquiry
    matched_by: str | None = None
    classification: Classification | None = None


def _attachments_with_content(parsed: ParsedEmail, settings: Settings) -> list[dict[str, Any]]:
    """附件元数据加上提取结果（extraction）。在独立的受限进程中读取，失败只体现为状态码，不影响导入。"""
    if not parsed.attachment_parts or not settings.jev_attachment_extraction:
        return parsed.attachments_meta
    results = extract_parts(parsed.attachment_parts, ocr=settings.jev_attachment_ocr)
    return [
        {**meta, "extraction": results[index]} if index in results else meta
        for index, meta in enumerate(parsed.attachments_meta)
    ]


def ingest_parsed_email(
    session: Session,
    parsed: ParsedEmail,
    *,
    source_type: str,
    source_filename: str | None = None,
    auto_classify: bool = True,
    settings: Settings | None = None,
) -> IngestionOutcome:
    existing, matched_by = find_duplicate_inquiry(
        session,
        message_id=parsed.message_id,
        content_hash=parsed.content_hash,
    )
    if existing is not None:
        return IngestionOutcome(duplicate=True, inquiry=existing, matched_by=matched_by)

    cfg = settings or get_settings()
    # 在第一次写库之前读取附件，避免读取期间占用 SQLite 写锁。
    attachments_meta = _attachments_with_content(parsed, cfg)
    if attachments_meta is not parsed.attachments_meta:
        # 读取附件可能需要几十秒，期间另一个请求可能已经导入了同一封邮件。
        existing, matched_by = find_duplicate_inquiry(
            session, message_id=parsed.message_id, content_hash=parsed.content_hash
        )
        if existing is not None:
            return IngestionOutcome(duplicate=True, inquiry=existing, matched_by=matched_by)
    company, contact = upsert_company_and_contact(session, parsed)
    inquiry = Inquiry(
        contact_id=contact.id,
        company_id=company.id if company is not None else None,
        source_type=source_type,
        source_filename=source_filename,
        message_id=parsed.message_id,
        content_hash=parsed.content_hash,
        sender_name=parsed.sender_name,
        sender_email=parsed.sender_email,
        sender_domain=parsed.sender_domain,
        parsed_company_name=parsed.company_name,
        parsed_phone=parsed.phone,
        subject=parsed.subject,
        body_text=parsed.body_text,
        raw_content=parsed.raw_content,
        attachments_meta=attachments_meta,
        received_at=parsed.received_at,
        processing_status="ingested",
        review_status="pending_review",
        sync_status="not_synced",
    )
    session.add(inquiry)
    session.flush()

    cls: Classification | None = None
    if auto_classify:
        cls = classify_inquiry(session, inquiry, settings=cfg)

    return IngestionOutcome(duplicate=False, inquiry=inquiry, classification=cls)
