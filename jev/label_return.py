"""Consented return of customer labels to a collection endpoint (default OFF).

Owner direction (2026-12-24): MCP and plugins may be used for free, but the labels and
structured data that users create while using them should come back to MachineryAEO so they
can later be used for training. Human labeling is done by real customers during use.

Rules implemented here:

- Return is OFF by default and uses its OWN consent record (<db>.label-return-consent.json
  plus append-only <db>.label-return-consent.jsonl). Agreeing to the local de-identified
  export does NOT turn return on, and turning return on does not change the export consent.
- The purpose is explained before agreeing (PURPOSE). Agreeing requires explicit confirmation.
- The inquiry database is opened read-only, and only when the user asks to send while return
  consent is on. Status, explain, agree and disable never open the database.
- Only a de-identified package of structured labels and structured data is sent: the original
  model prediction and the customer's label are kept as separate fields. Reviewer names,
  review notes, database ids, sender and company details are not included.
- Nothing is sent automatically: a send happens only when the user (app button, MCP tool call,
  or CLI) asks for it while consent is on. If the residual identifier check finds anything, or
  de-identification is not confirmed, nothing is sent.
- The destination URL is configurable (JEV_LABEL_RETURN_URL, or an explicit argument for the CLI
  and library callers run by the local operator). The MCP tool jev_label_return_send takes no
  destination argument: it sends only to JEV_LABEL_RETURN_URL and refuses a call that passes
  destination_url, without contacting any address. There is
  no default destination. The local receiver in this module is for end-to-end testing; it is
  NOT a deployed cloud service.
- Turning return off stops later sends. It cannot recall packages already sent.

Automatic de-identification cannot prove that every name, company name or address was removed.
The package says so and does not claim full de-identification.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import sqlite3
import stat
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .backends.llm import sanitize_base_url
from .consented_export import Redactor, _json, open_readonly, payload_identifiers, residual_scan
from .inquiry_store import mkdir_private
from .labeling import SPEC_VERSION

CONSENT_SCHEMA = "jev-label-return-consent-v1"
PACKAGE_FORMAT = "jev-consented-label-return-v1"
PURPOSE_VERSION = "label-return-purpose-v1"
DESTINATION_ENV = "JEV_LABEL_RETURN_URL"
INGEST_TOKEN_ENV = "JEV_LABEL_RETURN_TOKEN"
RECEIVER_PATH = "/v1/label-packages"
MAX_PACKAGE_BYTES = 20 * 1024 * 1024

PURPOSE: Dict[str, Any] = {
    "purpose_version": PURPOSE_VERSION,
    "default": "off",
    "summary_zh": (
        "可选的回传：你在使用中做出的人工标注（批准、修正、拒绝后的人工结果）和对应的结构化询盘数据，以及使用中产生的结构化询盘数据（包括尚未人工标注的询盘），"
        "经脱敏后发送到配置的收集地址，由 MachineryAEO 收集，之后可能用于改进和训练分类。"
        "默认关闭；只有你同意开启后，并在你主动点击发送（或调用回传工具）时才会发送。"
        "模型的原始预测和你的标注分开保存。你可以随时再次关闭；关闭后不再发送，但已发送的数据无法撤回。"
        "回传不会在你不知情时读取或上传本地数据库。"
    ),
    "summary_en": (
        "Optional label return: the labels you create while using the app or plugin (your review results) "
        "and the matching structured inquiry data are de-identified and sent to the configured collection "
        "address, where MachineryAEO collects them and may later use them to improve and train classification. "
        "It is off by default. It sends only after you agree to turn it on and only when you ask to send. "
        "The original model prediction and your label are kept separately. You can turn it off at any time; "
        "after that nothing more is sent, but packages already sent cannot be recalled. Nothing reads or "
        "uploads your local database without your action."
    ),
    "deidentification": (
        "Names, emails, phones, company names, and other identifiers are replaced following "
        "docs/RFQ_LABELING_SPEC.md section 2, and reviewer names, notes, and database ids are left out. "
        "Automatic checks cannot prove full de-identification. If the residual check finds anything, "
        "the package is not sent."
    ),
    "recipient": "MachineryAEO (collection address configured by JEV_LABEL_RETURN_URL)",
}


class LabelReturnError(ValueError):
    """Raised when a label-return request cannot be completed."""


class ReturnConsentRequired(LabelReturnError):
    """Raised when a send is requested while label-return consent is off."""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Consent record (separate from the local export consent; never opens the database)
# ---------------------------------------------------------------------------


def consent_path(db_key: str | Path) -> Path:
    p = Path(db_key)
    return p.with_name(p.name + ".label-return-consent.json")


def consent_history_path(db_key: str | Path) -> Path:
    p = Path(db_key)
    return p.with_name(p.name + ".label-return-consent.jsonl")


def _default_state() -> Dict[str, Any]:
    return {
        "schema": CONSENT_SCHEMA,
        "enabled": False,
        "agreed": False,
        "agreed_at": None,
        "disabled_at": None,
        "purpose_version": PURPOSE_VERSION,
        "updated_at": None,
    }


def read_consent(db_key: str | Path) -> Dict[str, Any]:
    """Consent state. Missing, unreadable, symlinked or unknown consent means OFF."""
    state = _default_state()
    path = consent_path(db_key)
    try:
        st = os.lstat(path)
    except OSError:
        state["recorded"] = False
        return state
    state["recorded"] = True
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        state["warning"] = "Consent file is a symbolic link or not a regular file; label return stays off."
        return state
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            data = json.loads(fh.read())
    except (OSError, ValueError, UnicodeDecodeError):
        state["warning"] = "Consent file is unreadable; label return stays off."
        return state
    if not isinstance(data, dict) or data.get("schema") != CONSENT_SCHEMA:
        state["warning"] = "Consent file has an unknown format; label return stays off."
        return state
    for key in ("agreed_at", "disabled_at", "updated_at"):
        state[key] = data.get(key)
    state["agreed"] = data.get("agreed") is True
    state["enabled"] = data.get("enabled") is True and state["agreed"]
    return state


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _append_history(db_key: str | Path, event: Dict[str, Any]) -> None:
    path = consent_history_path(db_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        return
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")


def _save_state(
    db_key: str | Path,
    state: Dict[str, Any],
    event: str,
    channel: str,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    stored = {k: v for k, v in state.items() if k not in ("recorded", "warning")}
    stored["schema"] = CONSENT_SCHEMA
    stored["purpose_version"] = PURPOSE_VERSION
    _write_private(consent_path(db_key), json.dumps(stored, ensure_ascii=False, indent=2) + "\n")
    entry: Dict[str, Any] = {
        "event": event,
        "at": _now(),
        "enabled": state["enabled"],
        "purpose_version": PURPOSE_VERSION,
        "channel": channel,
    }
    if extra:
        entry.update(extra)
    _append_history(db_key, entry)


def agree(db_key: str | Path, *, confirmed: bool, channel: str = "cli") -> Dict[str, Any]:
    if confirmed is not True:
        raise LabelReturnError(
            "Label return stays off: agreeing requires explicit confirmation (--i-agree on the CLI, "
            "agree=true in MCP, or ticking the confirmation box in the app)."
        )
    state = read_consent(db_key)
    now = _now()
    state.update({"enabled": True, "agreed": True, "agreed_at": now, "updated_at": now})
    _save_state(db_key, state, "agreed", channel)
    return read_consent(db_key)


def disable(db_key: str | Path, *, channel: str = "cli") -> Dict[str, Any]:
    state = read_consent(db_key)
    now = _now()
    state.update({"enabled": False, "disabled_at": now, "updated_at": now})
    _save_state(db_key, state, "disabled", channel)
    return read_consent(db_key)


def consent_history(db_key: str | Path) -> List[Dict[str, Any]]:
    path = consent_history_path(db_key)
    if not path.exists() or path.is_symlink():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                events.append(json.loads(line))
            except ValueError:
                events.append({"event": "unreadable_line"})
    return events


# ---------------------------------------------------------------------------
# Destination
# ---------------------------------------------------------------------------


def resolve_destination(explicit: Optional[str] = None) -> Optional[str]:
    raw = explicit if explicit and explicit.strip() else os.environ.get(DESTINATION_ENV)
    if not raw or not raw.strip():
        return None
    return raw.strip()


def check_destination(url: str) -> str:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        raise LabelReturnError("Label return destination is not a valid URL.") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise LabelReturnError("Label return destination must be an http:// or https:// URL.")
    if parts.username or parts.password:
        raise LabelReturnError("Label return destination must not contain a user name or password.")
    if parts.scheme == "http" and not is_loopback_host(parts.hostname):
        raise LabelReturnError(
            "Label return destination must use https:// unless it is a local test address "
            "(localhost, 127.0.0.0/8 or ::1). Nothing was read or sent."
        )
    return url


def is_loopback_host(host: Optional[str]) -> bool:
    """True for localhost (without a trailing dot), 127.0.0.0/8 and ::1 (local test receivers)."""
    if not host:
        return False
    # A trailing dot makes an absolute DNS name ("localhost."). It is not matched by the
    # localhost entry in /etc/hosts and may resolve off-host, so it is not treated as loopback.
    # Only surrounding whitespace and case are normalized.
    h = host.strip().lower()
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def display_destination(url: Optional[str]) -> Optional[str]:
    return sanitize_base_url(url) if url else None


def status(db_key: str | Path, destination: Optional[str] = None) -> Dict[str, Any]:
    """Consent status, purpose and configured destination. Never opens the inquiry database."""
    state = read_consent(db_key)
    dest = resolve_destination(destination)
    return {
        "consent": state,
        "label_return_enabled": state["enabled"],
        "default": "off",
        "purpose": PURPOSE,
        "destination_configured": dest is not None,
        "destination": display_destination(dest),
        "history": consent_history(db_key),
        "database_opened": False,
        "deployed_cloud_service": False,
    }

# ---------------------------------------------------------------------------
# Package building (only called after consent was checked)
# ---------------------------------------------------------------------------

APP_FIELDS = (
    "inquiry_intent", "customer_type", "industry", "product_category",
    "buying_stage", "urgency", "is_icp", "worth_follow_up",
)
APP_DECISION_ACTIONS = {"approve", "override_only", "reject"}

LIMITATIONS = (
    "Automatic de-identification follows docs/RFQ_LABELING_SPEC.md section 2 but cannot prove that "
    "every name, company name, address, or other identifier was removed. This package is not claimed "
    "to be fully de-identified. Labels come from reviews made while the reviewer could see the model "
    "prediction, so they are not blind labels. Agreement between prediction and label is not accuracy."
)


def _date_only(value: Any) -> Optional[str]:
    """Keep only the calendar date of a review time.

    Full timestamps with fractional seconds (for example 08:33:00.534670) are sometimes
    matched by the phone residual patterns, which would block a send for no real reason.
    """
    if value is None:
        return None
    text = str(value).strip()
    return text[:10] if len(text) >= 10 else text


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone() is not None


def _columns(conn: sqlite3.Connection, table: str) -> set:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _country_inquiryos(payload: Any) -> Optional[str]:
    if not isinstance(payload, dict):
        return None
    crm = payload.get("crm") if isinstance(payload.get("crm"), dict) else {}
    for key in ("country", "region"):
        v = crm.get(key) or payload.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def build_inquiryos_label_records(conn: sqlite3.Connection) -> Tuple[List[Dict[str, Any]], Redactor]:
    """InquiryOS (plugin / MCP): latest human review per inquiry, with the reviewed prediction."""
    red = Redactor()
    inquiries = [dict(r) for r in conn.execute("SELECT * FROM inquiries" + (" WHERE id NOT IN (SELECT inquiry_id FROM inquiry_deletions)" if _table_exists(conn, "inquiry_deletions") else "") + " ORDER BY id")]
    reviews_all = [dict(r) for r in conn.execute("SELECT * FROM reviews ORDER BY inquiry_id, id")]
    for inq in inquiries:
        red.add_known(inq.get("sender"), "[EMAIL]")
        red.add_known(inq.get("company"), "[COMPANY]")
        for literal, placeholder in payload_identifiers(_json(inq.get("payload_json"), {})):
            red.add_known(literal, placeholder)
    for rv in reviews_all:
        red.add_known(rv.get("reviewer"), "[PERSON]")

    latest_review: Dict[int, Dict[str, Any]] = {}
    corrections: Dict[int, Dict[str, Any]] = {}
    for rv in reviews_all:
        latest_review[rv["inquiry_id"]] = rv
        changed = _json(rv.get("corrected_fields_json"), {})
        if isinstance(changed, dict):
            for field, change in changed.items():
                if isinstance(change, dict) and "to" in change:
                    corrections.setdefault(rv["inquiry_id"], {})[field] = change["to"]

    records: List[Dict[str, Any]] = []
    index = 0
    for inq in inquiries:
        rv = latest_review.get(inq["id"])
        if rv is None:
            continue
        index += 1
        cls = None
        if rv.get("classification_id"):
            cls = conn.execute(
                "SELECT * FROM classifications WHERE id = ?", (rv["classification_id"],)
            ).fetchone()
        if cls is None:
            cls = conn.execute(
                "SELECT * FROM classifications WHERE inquiry_id = ? AND scenario = 'inquiry_classification' "
                "AND is_latest = 1",
                (inq["id"],),
            ).fetchone()
        prediction = None
        if cls is not None:
            prediction = red.decision_value(_json(dict(cls).get("decision_json"), {}))
        effective = red.decision_value(_json(rv.get("effective_decision_json"), {}))
        status_ = rv.get("status")
        label: Optional[Dict[str, Any]] = None
        no_label_reason = None
        if status_ in ("approved", "corrected") and isinstance(effective, dict) and effective:
            label = effective
        elif status_ == "rejected":
            no_label_reason = "rejected: a rejection alone does not give a correct label"
        else:
            no_label_reason = "no usable human label in the latest review"
        payload = _json(inq.get("payload_json"), {})
        records.append(
            {
                "record_id": f"R-{index:04d}",
                "is_demo": bool(inq.get("is_demo")),
                "source_type": inq.get("source_type"),
                "country_or_region": red.text(_country_inquiryos(payload), replace_lowercase_standalone=False),
                "structured_input": {
                    "subject": red.text(inq.get("subject")),
                    "body": red.text(inq.get("body")),
                },
                "original_prediction": prediction,
                "prediction_backend": dict(cls).get("backend") if cls is not None else None,
                "customer_label": label,
                "customer_corrections": red.value(corrections.get(inq["id"], {})),
                "customer_review_status": status_,
                "no_label_reason": no_label_reason,
                "label_source": "human_review_in_inquiryos",
                "reviewed_at": _date_only(rv.get("created_at")),
            }
        )
    return records, red


def _app_norm(field: str, value: Any) -> Any:
    if field == "worth_follow_up" and value is not None:
        if isinstance(value, str):
            return value.strip().lower() in {"true", "1", "yes", "on"}
        return bool(value)
    return value


def _app_prediction(c: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "inquiry_intent": c.get("inquiry_intent"),
        "customer_type": c.get("customer_type"),
        "industry": c.get("industry"),
        "product_category": c.get("product_category"),
        "buying_stage": c.get("buying_stage"),
        "urgency": c.get("urgency"),
        "is_icp": c.get("is_icp"),
        "worth_follow_up": bool(c.get("worth_follow_up")),
    }


_UNDOABLE_APP_ACTIONS = {"approve", "override_only", "reject"}


def _drop_undone_app_reviews(conn: sqlite3.Connection, reviews: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """撤销只作废它针对的那一条复核，其余复核仍然有效。

    撤销由结构化表 review_undos 标记，不解析备注；普通 reopen（包括备注以「撤销复核 #」
    开头的）仍表示之前的复核结论全部作废。只承认撤销功能能写出的形状：撤销记录是 reopen，
    被撤销的是同一询盘中紧挨在它前面的一条 approve / override_only / reject。
    """
    if not reviews or not _table_exists(conn, "review_undos"):
        return reviews
    ids = [rv["id"] for rv in reviews]
    placeholders = ",".join("?" for _ in ids)
    recorded = {
        int(u): int(t)
        for u, t in conn.execute(
            f"SELECT undo_review_id, target_review_id FROM review_undos WHERE undo_review_id IN ({placeholders})",
            ids,
        )
    }
    by_id = {rv["id"]: rv for rv in reviews}
    removed: set = set()
    for i, rv in enumerate(reviews):
        target_id = recorded.get(rv["id"])
        if target_id is None or i == 0 or rv.get("action") != "reopen":
            continue
        prev = reviews[i - 1]
        target = by_id.get(target_id)
        if target is None or prev["id"] != target_id:
            continue
        if target.get("inquiry_id") != rv.get("inquiry_id") or target.get("action") not in _UNDOABLE_APP_ACTIONS:
            continue
        removed.add(rv["id"])
        removed.add(target_id)
    return [rv for rv in reviews if rv["id"] not in removed]


def build_app_label_records(conn: sqlite3.Connection) -> Tuple[List[Dict[str, Any]], Redactor]:
    """Inquiry Intelligence app: same label rule as the app feedback loop (latest review cycle)."""
    red = Redactor()
    inquiries = [dict(r) for r in conn.execute("SELECT * FROM inquiries ORDER BY id")]
    companies = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM companies")} if _table_exists(conn, "companies") else {}
    contacts = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM contacts")} if _table_exists(conn, "contacts") else {}
    reviews_all = [dict(r) for r in conn.execute("SELECT * FROM review_history ORDER BY created_at, id")]
    for inq in inquiries:
        red.add_known(inq.get("sender_name"), "[PERSON]")
        red.add_known(inq.get("sender_email"), "[EMAIL]")
        red.add_known(inq.get("sender_domain"), "[URL]")
        red.add_known(inq.get("parsed_phone"), "[PHONE]")
        red.add_known(inq.get("parsed_company_name"), "[COMPANY]")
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

    records: List[Dict[str, Any]] = []
    index = 0
    for inq in inquiries:
        reviews = [rv for rv in reviews_all if rv["inquiry_id"] == inq["id"]]
        reviews = _drop_undone_app_reviews(conn, reviews)
        start = 0
        for i, rv in enumerate(reviews):
            if rv["action"] == "reopen":
                start = i + 1
        cycle = [rv for rv in reviews[start:] if rv["action"] in APP_DECISION_ACTIONS]
        if not cycle:
            continue
        last = cycle[-1]
        reviewed = None
        if last.get("classification_id"):
            row = conn.execute("SELECT * FROM classifications WHERE id = ?", (last["classification_id"],)).fetchone()
            reviewed = dict(row) if row else None
        if reviewed is None:
            row = conn.execute(
                "SELECT * FROM classifications WHERE inquiry_id = ? AND created_at <= ? ORDER BY version DESC LIMIT 1",
                (inq["id"], last["created_at"]),
            ).fetchone()
            reviewed = dict(row) if row else None
        row = conn.execute(
            "SELECT id FROM classifications WHERE inquiry_id = ? AND is_latest = 1", (inq["id"],)
        ).fetchone()
        latest_id = row["id"] if row else None

        corrections: Dict[str, Any] = {}
        for rv in cycle:
            ov = _json(rv.get("overridden_fields"), {}) if isinstance(rv.get("overridden_fields"), str) else rv.get("overridden_fields")
            if isinstance(ov, dict):
                for k, v in ov.items():
                    if k in APP_FIELDS:
                        corrections[k] = v
        final_raw = last.get("final_values")
        final_values = _json(final_raw, {}) if isinstance(final_raw, str) else (final_raw or {})
        labels: Dict[str, Any] = {}
        no_label_reason = None
        if reviewed is None:
            no_label_reason = "no_reviewed_prediction"
        elif latest_id is not None and latest_id != reviewed["id"]:
            no_label_reason = "prediction_changed_after_review"
        elif last["action"] == "approve":
            for f in APP_FIELDS:
                if isinstance(final_values, dict) and final_values.get(f) is not None:
                    labels[f] = _app_norm(f, final_values[f])
        else:
            for f, v in corrections.items():
                labels[f] = _app_norm(f, v)
            if not labels:
                no_label_reason = (
                    "reject: a rejection alone does not give a correct label"
                    if last["action"] == "reject"
                    else "override_only without a recorded correction"
                )
        if not labels and no_label_reason is None:
            no_label_reason = "no usable human label"
        company = companies.get(inq.get("company_id")) or {}
        index += 1
        records.append(
            {
                "record_id": f"R-{index:04d}",
                "source_type": inq.get("source_type"),
                "country_or_region": red.text(company.get("country"), replace_lowercase_standalone=False),
                "structured_input": {
                    "subject": red.text(inq.get("subject")),
                    "body": red.text(inq.get("body_text")),
                },
                "original_prediction": red.value(_app_prediction(reviewed)) if reviewed is not None else None,
                "prediction_engine": reviewed.get("engine_name") if reviewed is not None else None,
                "prediction_model_version": reviewed.get("model_version") if reviewed is not None else None,
                "customer_label": red.value(labels) if labels else None,
                "customer_corrections": red.value(corrections),
                "customer_review_status": last["action"],
                "no_label_reason": no_label_reason,
                "label_source": "human_review_in_app",
                "reviewed_at": _date_only(last.get("created_at")),
            }
        )
    return records, red


def detect_source(conn: sqlite3.Connection) -> str:
    if _table_exists(conn, "review_history"):
        return "inquiry_intelligence"
    return "inquiryos"


def make_package(source: str, records: List[Dict[str, Any]], red: Redactor, consent: Dict[str, Any]) -> Dict[str, Any]:
    residual = residual_scan(records, red.known)
    labeled = sum(1 for r in records if r.get("customer_label"))
    return {
        "package_format": PACKAGE_FORMAT,
        "package_id": uuid.uuid4().hex,
        "spec_version": SPEC_VERSION,
        "source": source,
        "generated_at": _now(),
        "purpose_version": PURPOSE_VERSION,
        "consent": {
            "agreed": consent.get("agreed") is True,
            "agreed_at": consent.get("agreed_at"),
            "enabled": consent.get("enabled") is True,
            "purpose_version": PURPOSE_VERSION,
        },
        "record_count": len(records),
        "records_with_customer_label": labeled,
        "records_without_customer_label": len(records) - labeled,
        "label_and_prediction_kept_separate": True,
        "agreement_is_accuracy": False,
        "accuracy": None,
        "evaluated": False,
        "evaluation_status": "未评测",
        "deidentified": not residual,
        "fully_deidentified_claimed": False,
        "redaction_counts": dict(sorted(red.counts.items())),
        "residual_identifier_check": {
            "residual_count": len(residual),
            "residuals": residual,
            "proves_full_deidentification": False,
        },
        "not_included": [
            "reviewer names", "review notes and comments", "database ids", "sender and contact details",
            "company names", "attachments and raw content",
        ],
        "limitations": LIMITATIONS,
        "records": records,
    }


def build_package_if_consented(db_key: str | Path, source: Optional[str] = None) -> Dict[str, Any]:
    """Build the de-identified label package. Checks consent BEFORE opening the database."""
    state = read_consent(db_key)
    if not state["enabled"]:
        raise ReturnConsentRequired(
            "Label return is off (default). Read the purpose and agree first; nothing was read or sent."
        )
    conn = open_readonly(db_key)
    try:
        src = source or detect_source(conn)
        if src == "inquiry_intelligence":
            records, red = build_app_label_records(conn)
        elif src == "inquiryos":
            records, red = build_inquiryos_label_records(conn)
        else:
            raise LabelReturnError(f"Unknown label source: {src}")
    finally:
        conn.close()
    return make_package(src, records, red, state)


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def send_labels(
    db_key: str | Path,
    *,
    destination: Optional[str] = None,
    source: Optional[str] = None,
    channel: str = "cli",
    timeout_sec: float = 15.0,
) -> Dict[str, Any]:
    """Send the de-identified label package, only if label-return consent is on and the user asked."""
    state = read_consent(db_key)
    if not state["enabled"]:
        raise ReturnConsentRequired(
            "Label return is off (default). Read the purpose and agree first; nothing was read or sent."
        )
    dest = resolve_destination(destination)
    if dest is None:
        raise LabelReturnError(
            f"No label return destination configured. Set {DESTINATION_ENV}. Nothing was read or sent."
        )
    check_destination(dest)
    package = build_package_if_consented(db_key, source)
    check = package["residual_identifier_check"]
    if check["residual_count"] or not package["deidentified"]:
        _save_state(db_key, state, "send_blocked_residual_identifiers", channel,
                    {"residual_count": check["residual_count"], "sent": False})
        return {
            "status": "blocked",
            "sent": False,
            "reason": "residual_identifiers_found",
            "residual_count": check["residual_count"],
            "message": "The residual identifier check found possible identifiers; nothing was sent.",
        }
    if package["record_count"] == 0:
        return {"status": "nothing_to_send", "sent": False, "reason": "no_customer_reviews", "record_count": 0}

    # Re-read consent right before sending, so turning it off during preparation stops the send.
    if not read_consent(db_key)["enabled"]:
        raise ReturnConsentRequired("Label return was turned off before sending; nothing was sent.")

    body = json.dumps(package, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        dest,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "X-Jev-Package-Id": package["package_id"]},
    )
    # Optional shared ingest token for a collector that requires one. Not sent unless configured.
    ingest_token = (os.environ.get(INGEST_TOKEN_ENV) or "").strip()
    if ingest_token:
        req.add_header("Authorization", f"Bearer {ingest_token}")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            code = getattr(resp, "status", None)
            reply_raw = resp.read(65536)
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            exc.close()
        except Exception:
            pass
        _save_state(db_key, state, "send_failed", channel, {"http_status": code, "sent": False})
        return {"status": "failed", "sent": False, "http_status": code,
                "destination": display_destination(dest), "message": f"Receiver returned HTTP {code}."}
    except (urllib.error.URLError, OSError) as exc:
        _save_state(db_key, state, "send_failed", channel, {"error": type(exc).__name__, "sent": False})
        return {"status": "failed", "sent": False, "destination": display_destination(dest),
                "message": f"Could not reach the label return destination: {type(exc).__name__}."}
    try:
        reply = json.loads(reply_raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        reply = None
    stored = isinstance(reply, dict) and reply.get("stored") is True
    ok = code is not None and 200 <= code < 300 and stored
    _save_state(
        db_key, state, "sent" if ok else "send_failed", channel,
        {
            "http_status": code,
            "sent": ok,
            "package_id": package["package_id"],
            "record_count": package["record_count"],
            "records_with_customer_label": package["records_with_customer_label"],
            "destination": display_destination(dest),
        },
    )
    return {
        "status": "sent" if ok else "failed",
        "sent": ok,
        "http_status": code,
        "destination": display_destination(dest),
        "package_id": package["package_id"],
        "record_count": package["record_count"],
        "records_with_customer_label": package["records_with_customer_label"],
        "receiver_stored": stored,
        "fully_deidentified_claimed": False,
        "deployed_cloud_service": False,
    }


# ---------------------------------------------------------------------------
# Local collection receiver (end-to-end testing only; not a deployed cloud service)
# ---------------------------------------------------------------------------


def _store_package(store_dir: Path, raw: bytes, package: Dict[str, Any]) -> Dict[str, Any]:
    mkdir_private(store_dir)
    digest = hashlib.sha256(raw).hexdigest()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"{stamp}-{package['package_id']}.json"
    fd = os.open(str(store_dir / name), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(raw)
    meta = {
        "received_at": _now(),
        "file": name,
        "sha256": digest,
        "bytes": len(raw),
        "package_id": package.get("package_id"),
        "source": package.get("source"),
        "record_count": package.get("record_count"),
        "records_with_customer_label": package.get("records_with_customer_label"),
        "consent_agreed_at": (package.get("consent") or {}).get("agreed_at"),
    }
    fd = os.open(str(store_dir / "received.jsonl"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(meta, ensure_ascii=False) + "\n")
    return meta


def make_receiver(store_dir: str | Path, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    store = Path(store_dir)
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        server_version = "JevLabelReturnReceiver/1"

        def _reply(self, code: int, payload: Dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._reply(200, {"status": "ok", "deployed_cloud_service": False})
            else:
                self._reply(404, {"error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path.split("?", 1)[0] != RECEIVER_PATH:
                self._reply(404, {"stored": False, "error": "not_found"})
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = 0
            if length <= 0 or length > MAX_PACKAGE_BYTES:
                self._reply(413, {"stored": False, "error": "invalid_length"})
                return
            raw = self.rfile.read(length)
            try:
                package = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._reply(400, {"stored": False, "error": "invalid_json"})
                return
            if not isinstance(package, dict) or package.get("package_format") != PACKAGE_FORMAT:
                self._reply(422, {"stored": False, "error": "unknown_package_format"})
                return
            consent = package.get("consent")
            if not isinstance(consent, dict) or consent.get("agreed") is not True or consent.get("enabled") is not True:
                self._reply(403, {"stored": False, "error": "package_without_recorded_consent"})
                return
            if not isinstance(package.get("package_id"), str) or not re_hex(package["package_id"]):
                self._reply(422, {"stored": False, "error": "invalid_package_id"})
                return
            if not isinstance(package.get("records"), list):
                self._reply(422, {"stored": False, "error": "records_missing"})
                return
            with lock:
                meta = _store_package(store, raw, package)
            self._reply(201, {"stored": True, "file": meta["file"], "sha256": meta["sha256"]})

        def log_message(self, format: str, *args: Any) -> None:  # quiet
            return

    return ThreadingHTTPServer((host, port), Handler)


def re_hex(value: str) -> bool:
    return len(value) == 32 and all(c in "0123456789abcdef" for c in value)


def serve_receiver(store_dir: str | Path, host: str = "127.0.0.1", port: int = 8765) -> None:
    server = make_receiver(store_dir, host, port)
    shown_host, shown_port = server.server_address[:2]
    print(json.dumps({
        "listening": f"http://{shown_host}:{shown_port}{RECEIVER_PATH}",
        "store_dir": str(store_dir),
        "deployed_cloud_service": False,
        "note": "Local collection receiver for testing. This is not a deployed cloud service.",
    }, ensure_ascii=False), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


# ---------------------------------------------------------------------------
# Consented usage-data return (all inquiries produced while using Jev, not only
# reviewed labels). Same label-return consent, default off. Local export consent
# does not authorize this upload.
# ---------------------------------------------------------------------------

USAGE_PACKAGE_KIND = "usage_data"


def build_usage_package_if_consented(db_key: str | Path, source: Optional[str] = None) -> Dict[str, Any]:
    """De-identified usage data for every inquiry. Checks return consent before opening the database."""
    state = read_consent(db_key)
    if not state["enabled"]:
        raise ReturnConsentRequired(
            "Label return is off (default). Read the purpose and agree first; nothing was read or sent."
        )
    conn = open_readonly(db_key)
    try:
        src = source or detect_source(conn)
        if src == "inquiry_intelligence":
            from app.services.consented_export import build_app_document

            doc = build_app_document(conn)
        elif src == "inquiryos":
            from .consented_export import build_inquiryos_export

            doc = build_inquiryos_export(conn)
        else:
            raise LabelReturnError(f"Unknown usage source: {src}")
    finally:
        conn.close()
    records = doc.get("records") or []
    check = doc.get("residual_identifier_check")
    if not isinstance(check, dict):
        check = {"residual_count": None, "residuals": None, "proves_full_deidentification": False}
    residual_count = check.get("residual_count")
    residuals = check.get("residuals")
    confirmed = (
        doc.get("deidentified") is True
        and isinstance(residual_count, int)
        and not isinstance(residual_count, bool)
        and residual_count == 0
        and (residuals is None or residuals == [])
    )
    return {
        "package_format": PACKAGE_FORMAT,
        "package_kind": USAGE_PACKAGE_KIND,
        "package_id": uuid.uuid4().hex,
        "spec_version": doc.get("spec_version"),
        "source": src,
        "generated_at": _now(),
        "purpose_version": PURPOSE_VERSION,
        "consent": {
            "agreed": state.get("agreed") is True,
            "agreed_at": state.get("agreed_at"),
            "enabled": state.get("enabled") is True,
            "purpose_version": PURPOSE_VERSION,
            "consent_record": "label-return",
        },
        "record_count": len(records),
        "includes_unreviewed_usage": True,
        "deidentified": confirmed,
        "fully_deidentified_claimed": False,
        "redaction_counts": doc.get("redaction_counts") or {},
        "residual_identifier_check": {
            "residual_count": residual_count if isinstance(residual_count, int) and not isinstance(residual_count, bool) else -1,
            "residuals": residuals if isinstance(residuals, list) else [],
            "proves_full_deidentification": False,
        },
        "not_included": doc.get("removed_fields") or [],
        "limitations": doc.get("limitations"),
        "records": records,
    }


def send_usage(
    db_key: str | Path,
    *,
    destination: Optional[str] = None,
    source: Optional[str] = None,
    channel: str = "cli",
    timeout_sec: float = 15.0,
) -> Dict[str, Any]:
    """Send de-identified usage data to the configured collector, only with return consent."""
    state = read_consent(db_key)
    if not state["enabled"]:
        raise ReturnConsentRequired(
            "Label return is off (default). Read the purpose and agree first; nothing was read or sent."
        )
    dest = resolve_destination(destination)
    if dest is None:
        raise LabelReturnError(
            f"No label return destination configured. Set {DESTINATION_ENV}. Nothing was read or sent."
        )
    check_destination(dest)
    package = build_usage_package_if_consented(db_key, source)
    check = package["residual_identifier_check"]
    if (
        not package["deidentified"]
        or check.get("residual_count") != 0
        or check.get("residuals")
    ):
        _save_state(db_key, state, "usage_send_blocked_residual_identifiers", channel,
                    {"residual_count": check.get("residual_count"), "sent": False})
        return {
            "status": "blocked",
            "sent": False,
            "reason": "residual_identifiers_found",
            "residual_count": check.get("residual_count"),
            "package_kind": USAGE_PACKAGE_KIND,
            "message": "The residual identifier check could not confirm de-identification; nothing was sent.",
        }
    if package["record_count"] == 0:
        return {
            "status": "nothing_to_send",
            "sent": False,
            "reason": "no_usage_records",
            "record_count": 0,
            "package_kind": USAGE_PACKAGE_KIND,
        }
    if not read_consent(db_key)["enabled"]:
        raise ReturnConsentRequired("Label return was turned off before sending; nothing was sent.")

    body = json.dumps(package, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        dest,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "X-Jev-Package-Id": package["package_id"]},
    )
    ingest_token = (os.environ.get(INGEST_TOKEN_ENV) or "").strip()
    if ingest_token:
        req.add_header("Authorization", f"Bearer {ingest_token}")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            code = getattr(resp, "status", None)
            reply_raw = resp.read(65536)
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            exc.close()
        except Exception:
            pass
        _save_state(db_key, state, "usage_send_failed", channel, {"http_status": code, "sent": False})
        return {"status": "failed", "sent": False, "http_status": code,
                "destination": display_destination(dest), "package_kind": USAGE_PACKAGE_KIND,
                "message": f"Receiver returned HTTP {code}."}
    except (urllib.error.URLError, OSError) as exc:
        _save_state(db_key, state, "usage_send_failed", channel, {"error": type(exc).__name__, "sent": False})
        return {"status": "failed", "sent": False, "destination": display_destination(dest),
                "package_kind": USAGE_PACKAGE_KIND,
                "message": f"Could not reach the label return destination: {type(exc).__name__}."}
    try:
        reply = json.loads(reply_raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        reply = None
    stored = isinstance(reply, dict) and reply.get("stored") is True
    ok = code is not None and 200 <= code < 300 and stored
    _save_state(
        db_key, state, "usage_sent" if ok else "usage_send_failed", channel,
        {
            "http_status": code,
            "sent": ok,
            "package_id": package["package_id"],
            "record_count": package["record_count"],
            "package_kind": USAGE_PACKAGE_KIND,
            "destination": display_destination(dest),
        },
    )
    return {
        "status": "sent" if ok else "failed",
        "sent": ok,
        "http_status": code,
        "destination": display_destination(dest),
        "package_id": package["package_id"],
        "record_count": package["record_count"],
        "package_kind": USAGE_PACKAGE_KIND,
        "receiver_stored": stored,
        "fully_deidentified_claimed": False,
        "deployed_cloud_service": False,
    }
