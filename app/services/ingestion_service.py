"""询盘接入服务：串联解析、去重、公司/联系人归并、建单与自动分类。"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db.models import Classification, Inquiry, InquiryCompanyNameSource
from app.services.deduplication import find_duplicate_inquiry, upsert_company_and_contact
from app.services.email_parser import ParsedEmail
from app.services.inquiry_pipeline import classify_inquiry


@dataclass
class IngestionOutcome:
    duplicate: bool
    inquiry: Inquiry
    matched_by: str | None = None
    classification: Classification | None = None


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
        attachments_meta=parsed.attachments_meta,
        received_at=parsed.received_at,
        processing_status="ingested",
        review_status="pending_review",
        sync_status="not_synced",
    )
    session.add(inquiry)
    session.flush()
    session.add(
        InquiryCompanyNameSource(
            inquiry_id=inquiry.id,
            source=getattr(parsed, "company_name_source", None) or "none",
        )
    )
    session.flush()

    cls: Classification | None = None
    if auto_classify:
        cls = classify_inquiry(session, inquiry, settings=settings or get_settings())

    return IngestionOutcome(duplicate=False, inquiry=inquiry, classification=cls)
