"""去重与公司/联系人归并服务（Stage 2）。"""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Company, Contact, Inquiry
from app.services.email_parser import ParsedEmail


def find_duplicate_inquiry(
    session: Session,
    *,
    message_id: str | None,
    content_hash: str,
) -> tuple[Inquiry | None, str | None]:
    """优先按 message_id 查重，其次按 content_hash 查重。"""
    if message_id:
        existing = session.execute(
            select(Inquiry).where(Inquiry.message_id == message_id)
        ).scalar_one_or_none()
        if existing is not None:
            return existing, "message_id"

    existing = session.execute(
        select(Inquiry).where(Inquiry.content_hash == content_hash)
    ).scalar_one_or_none()
    if existing is not None:
        return existing, "content_hash"

    return None, None


def _company_has_reviewed_inquiry(session: Session, company_id: int) -> bool:
    """该公司下是否已有审核通过或已同步的询盘。"""
    row = session.execute(
        select(Inquiry.id)
        .where(
            Inquiry.company_id == company_id,
            (Inquiry.review_status == "approved") | (Inquiry.sync_status == "synced"),
        )
        .limit(1)
    ).first()
    return row is not None


def upsert_company_and_contact(
    session: Session,
    parsed: ParsedEmail,
) -> tuple[Company | None, Contact]:
    """按域名归并企业公司（免费邮箱不建域名公司），按邮箱归并联系人。"""
    company: Company | None = None

    if not parsed.is_free_email and parsed.sender_domain:
        company = session.execute(
            select(Company).where(Company.domain == parsed.sender_domain)
        ).scalar_one_or_none()
        if company is None:
            company = Company(
                name=parsed.company_name or parsed.sender_domain,
                domain=parsed.sender_domain,
            )
            session.add(company)
            session.flush()
        elif parsed.company_name and parsed.company_name_source in {"explicit", "signature"}:
            domain_style = {
                parsed.sender_domain.lower(),
                parsed.sender_domain.split(".")[0].lower(),
                re.sub(r"[-_]+", " ", parsed.sender_domain.split(".")[0]).strip().title().lower(),
            }
            if company.name.lower() in domain_style and not _company_has_reviewed_inquiry(session, company.id):
                # 首次命名：共享公司名仍是域名推导的占位名时，允许后续签名/显式公司名补全。
                # 但若该公司已有审核通过或已同步的询盘，则不再改写共享名称，
                # 否则这些询盘再次同步时会在未经重新审核的情况下带上新名称。
                company.name = parsed.company_name
    elif parsed.is_free_email and parsed.company_name and parsed.company_name_source in {"explicit", "signature"}:
        company = session.execute(
            select(Company).where(Company.domain.is_(None), Company.name == parsed.company_name)
        ).scalar_one_or_none()
        if company is None:
            company = Company(name=parsed.company_name, domain=None)
            session.add(company)
            session.flush()

    contact = session.execute(
        select(Contact).where(Contact.email == parsed.sender_email)
    ).scalar_one_or_none()
    if contact is None:
        contact = Contact(
            company_id=company.id if company is not None else None,
            full_name=parsed.sender_name,
            email=parsed.sender_email,
            phone=parsed.phone,
            is_free_email=parsed.is_free_email,
        )
        session.add(contact)
        session.flush()
    else:
        if company is not None and contact.company_id is None:
            contact.company_id = company.id
        if parsed.sender_name and not contact.full_name:
            contact.full_name = parsed.sender_name
        if parsed.phone and not contact.phone:
            contact.phone = parsed.phone

    return company, contact
