"""Consented de-identified export for the Inquiry Intelligence app database.

Uses the shared consent record and redaction from `jev.consented_export`:
off by default, purpose explained on the settings page, agreement and opt-out recorded
with time, database opened read-only only when the user asks for an export while consent
is on, and the result is a local download. Nothing is uploaded.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy.engine import Engine

from app.db.session import _sqlite_file
from jev.consented_export import (
    ConsentError,
    ConsentRequired,
    Redactor,
    _json,
    make_document,
    open_readonly,
    read_consent,
)

__all__ = ["ConsentError", "ConsentRequired", "consent_db_key", "build_app_document_if_consented"]


def consent_db_key(engine: Engine) -> str:
    """Key for the consent sidecar. File databases use their path; in-memory databases use a marker."""
    path = _sqlite_file(engine.url.database)
    if path is None:
        return "inquiry_intelligence_memory.db"
    return str(Path(path))


def build_app_document(conn) -> dict[str, Any]:
    red = Redactor()
    inquiries = [dict(r) for r in conn.execute("SELECT * FROM inquiries ORDER BY id")]
    companies = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM companies")}
    contacts = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM contacts")}
    reviews_all = [dict(r) for r in conn.execute("SELECT * FROM review_history ORDER BY id")]

    for inq in inquiries:
        red.add_known(inq.get("sender_name"), "[PERSON]")
        red.add_known(inq.get("sender_email"), "[EMAIL]")
        red.add_known(inq.get("sender_domain"), "[URL]")
        red.add_known(inq.get("parsed_phone"), "[PHONE]")
        company = companies.get(inq.get("company_id"))
        if company:
            red.add_known(company.get("name"), "[COMPANY]")
            red.add_known(company.get("domain"), "[URL]")
        contact = contacts.get(inq.get("contact_id"))
        if contact:
            red.add_known(contact.get("full_name"), "[PERSON]")
            red.add_known(contact.get("email"), "[EMAIL]")
            red.add_known(contact.get("phone"), "[PHONE]")
    for rv in reviews_all:
        red.add_known(rv.get("reviewer_name"), "[PERSON]")

    records = []
    for index, inq in enumerate(inquiries, start=1):
        company = companies.get(inq.get("company_id")) or {}
        classifications = []
        for c in conn.execute(
            "SELECT * FROM classifications WHERE inquiry_id = ? ORDER BY version, id", (inq["id"],)
        ):
            raw = _json(c["raw_engine_output"], {})
            classifications.append(
                {
                    "version": c["version"],
                    "is_latest": bool(c["is_latest"]),
                    "engine_name": c["engine_name"],
                    "model_version": c["model_version"],
                    "inquiry_intent": c["inquiry_intent"],
                    "customer_type": c["customer_type"],
                    "industry": red.text(c["industry"]),
                    "product_category": c["product_category"],
                    "buying_stage": c["buying_stage"],
                    "urgency": c["urgency"],
                    "is_icp": c["is_icp"],
                    "worth_follow_up": bool(c["worth_follow_up"]),
                    "overall_confidence": c["overall_confidence"],
                    "field_confidences": _json(c["field_confidences"], {}),
                    "reason_codes": _json(c["reason_codes"], []),
                    "ai_lead_score": c["ai_lead_score"],
                    "ai_priority": c["ai_priority"],
                    "is_simulation": raw.get("is_simulation") if isinstance(raw, dict) else None,
                    "evaluation_status": raw.get("evaluation_status") if isinstance(raw, dict) else None,
                    "created_at": c["created_at"],
                }
            )
        reviews = []
        for rv in reviews_all:
            if rv["inquiry_id"] != inq["id"]:
                continue
            reviews.append(
                {
                    "action": rv["action"],
                    "reviewer": "[PERSON]" if rv.get("reviewer_name") else None,
                    "overridden_fields": red.value(_json(rv["overridden_fields"], {})),
                    "previous_values": red.value(_json(rv["previous_values"], {})),
                    "final_values": red.value(_json(rv["final_values"], {})),
                    "recalculated_lead_score": rv["recalculated_lead_score"],
                    "recalculated_priority": rv["recalculated_priority"],
                    "comment": red.text(rv.get("comment")),
                    "created_at": rv["created_at"],
                }
            )
        records.append(
            {
                "record_id": f"R-{index:04d}",
                "source_type": inq.get("source_type"),
                "received_at": inq.get("received_at"),
                "country_or_region": red.text(company.get("country")),
                "company_industry": red.text(company.get("industry")),
                "processing_status": inq.get("processing_status"),
                "review_status": inq.get("review_status"),
                "current_lead_score": inq.get("current_lead_score"),
                "current_priority": inq.get("current_priority"),
                "has_attachments": bool(_json(inq.get("attachments_meta"), [])),
                "input": {
                    "subject": red.text(inq.get("subject")),
                    "body": red.text(inq.get("body_text")),
                },
                "classifications": classifications,
                "reviews": reviews,
            }
        )
    return make_document("inquiry_intelligence", records, red.counts, red.known)


def build_app_document_if_consented(db_key: str) -> dict[str, Any]:
    state = read_consent(db_key)
    if not state["enabled"]:
        raise ConsentRequired("Consented export is off (default). Agree on the settings page first.")
    conn = open_readonly(db_key)
    try:
        doc = build_app_document(conn)
    finally:
        conn.close()
    doc["consent"] = {"agreed": state["agreed"], "agreed_at": state["agreed_at"], "enabled": True}
    return doc
