"""Consented, de-identified structured-data export for the local InquiryOS store.

Design agreed by the owner (2026-12-24):

- Export is OFF by default. Nothing is exported until the local user explicitly agrees.
- The purpose is explained before agreeing (PURPOSE below, shown by the CLI, the MCP
  tools, the plugin README, and the Inquiry Intelligence settings page).
- Whether and when the user agreed (or turned it off) is recorded in a local consent file
  next to the database: <db>.export-consent.json plus an append-only history
  <db>.export-consent.jsonl.
- The user can turn export off again at any time.
- Exported records are de-identified following docs/RFQ_LABELING_SPEC.md section 2.
- Structured fields, Jev classifications, and human review corrections are kept.
- The inquiry database is opened read-only, and only when the user asks for an export
  while consent is on. Status and consent commands never open the database.
- The export is a local file chosen by the user. Nothing is uploaded or sent anywhere.

Automatic de-identification cannot prove that every name, company name, or address was
removed. The export says so and must be reviewed by a person before it is shared.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .labeling import PLACEHOLDERS, SPEC_VERSION, find_residual_identifiers

CONSENT_SCHEMA = "jev-export-consent-v1"
EXPORT_FORMAT = "jev-consented-deidentified-export-v1"
PURPOSE_VERSION = "export-purpose-v1"

PURPOSE: Dict[str, Any] = {
    "purpose_version": PURPOSE_VERSION,
    "default": "off",
    "summary_en": (
        "Optional local export of de-identified structured inquiry data (structured fields, Jev "
        "classifications, and human review corrections) to a local file that you choose. It is off "
        "by default. It runs only when you turn it on and ask for an export. It writes a local file "
        "only; nothing is uploaded or sent anywhere, and the inquiry database is only read, and only "
        "when you request an export while it is on. You can turn it off again at any time."
    ),
    "summary_zh": (
        "可选的本地导出：把脱敏后的结构化询盘数据（结构化字段、Jev 分类结果、人工审核纠偏）写入你指定的本地文件。"
        "默认关闭；只有你开启并主动要求导出时才会执行。只生成本地文件，不上传、不发送到任何地方；"
        "只在你开启后主动导出时以只读方式读取询盘库。你可以随时再次关闭。"
    ),
    "deidentification": (
        "Names, emails, phones, company names, and other identifiers are replaced following "
        "docs/RFQ_LABELING_SPEC.md section 2. Automatic checks cannot prove full de-identification; "
        "review the file before sharing it."
    ),
    "uploads": False,
}


class ConsentError(ValueError):
    """Raised when a consent or export request cannot be completed."""


class ConsentRequired(ConsentError):
    """Raised when an export is requested while consent is off."""


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Consent record (never opens the inquiry database)
# ---------------------------------------------------------------------------


def consent_path(db_path: str | Path) -> Path:
    p = Path(db_path)
    return p.with_name(p.name + ".export-consent.json")


def consent_history_path(db_path: str | Path) -> Path:
    p = Path(db_path)
    return p.with_name(p.name + ".export-consent.jsonl")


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


def read_consent(db_path: str | Path) -> Dict[str, Any]:
    """Return the consent state. Missing or unreadable consent means OFF. Does not open the database."""
    state = _default_state()
    path = consent_path(db_path)
    if not path.exists():
        state["recorded"] = False
        return state
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state["recorded"] = True
        state["warning"] = "Consent file is unreadable; export stays off."
        return state
    if not isinstance(data, dict) or data.get("schema") != CONSENT_SCHEMA:
        state["recorded"] = True
        state["warning"] = "Consent file has an unknown format; export stays off."
        return state
    for key in ("agreed_at", "disabled_at", "updated_at"):
        state[key] = data.get(key)
    # Enabled only if explicitly true AND the user agreed. Anything else is off.
    state["agreed"] = data.get("agreed") is True
    state["enabled"] = data.get("enabled") is True and state["agreed"]
    state["recorded"] = True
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


def _append_history(db_path: str | Path, event: Dict[str, Any]) -> None:
    path = consent_history_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")


def _save_state(db_path: str | Path, state: Dict[str, Any], event: str, channel: str) -> Dict[str, Any]:
    stored = {k: v for k, v in state.items() if k not in ("recorded", "warning")}
    stored["schema"] = CONSENT_SCHEMA
    stored["purpose_version"] = PURPOSE_VERSION
    _write_private(consent_path(db_path), json.dumps(stored, ensure_ascii=False, indent=2) + "\n")
    _append_history(
        db_path,
        {
            "event": event,
            "at": state["updated_at"],
            "enabled": state["enabled"],
            "purpose_version": PURPOSE_VERSION,
            "channel": channel,
        },
    )
    return read_consent(db_path)


def agree(db_path: str | Path, *, confirmed: bool, channel: str = "cli") -> Dict[str, Any]:
    """Turn export on after the user explicitly confirmed. Requires confirmed=True."""
    if confirmed is not True:
        raise ConsentError(
            "Export stays off: agreeing requires explicit confirmation (--i-agree on the CLI, "
            "agree=true in MCP, or ticking the confirmation box in the app)."
        )
    state = read_consent(db_path)
    now = _now()
    state.update({"enabled": True, "agreed": True, "agreed_at": now, "updated_at": now})
    return _save_state(db_path, state, "agreed", channel)


def disable(db_path: str | Path, *, channel: str = "cli") -> Dict[str, Any]:
    """Turn export off. Keeps the record of whether and when the user had agreed."""
    state = read_consent(db_path)
    now = _now()
    state.update({"enabled": False, "disabled_at": now, "updated_at": now})
    return _save_state(db_path, state, "disabled", channel)


def consent_history(db_path: str | Path) -> List[Dict[str, Any]]:
    path = consent_history_path(db_path)
    if not path.exists():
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


def status(db_path: str | Path) -> Dict[str, Any]:
    """Consent status plus the purpose explanation. Never opens the inquiry database."""
    state = read_consent(db_path)
    return {
        "consent": state,
        "export_enabled": state["enabled"],
        "default": "off",
        "purpose": PURPOSE,
        "history": consent_history(db_path),
        "database_opened": False,
    }


# ---------------------------------------------------------------------------
# De-identification (docs/RFQ_LABELING_SPEC.md section 2)
# ---------------------------------------------------------------------------

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+")
_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.IGNORECASE)
_DOMAIN_RE = re.compile(
    r"(?<![\w@./\-])(?:[A-Za-z0-9\-]+\.)+(?:com|net|org|cn|de|io|co|uk|jp|fr|it|es|nl|ru|in|biz|info|us|ca|au|kr|tw|hk|sg|ch|at|pl|se|eu|mx|br|tr)\b(?:/[^\s<>\"']*)?",
    re.IGNORECASE,
)
_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,3})?\b")
_ACCOUNT_LABEL_RE = re.compile(
    r"(?:account\s*(?:no\.?|number|#)|acct\.?\s*(?:no\.?)?|bank\s*account|账号|账户|帐号)\s*[:：#]?\s*[A-Z0-9][A-Z0-9\- ]{5,}[A-Z0-9]",
    re.IGNORECASE,
)
_HANDLE_RE = re.compile(
    r"(?:skype|telegram|whatsapp|wechat|weixin|qq|微信)\s*(?:id)?\s*[:：]\s*\+?[A-Za-z0-9_.\-]{3,}",
    re.IGNORECASE,
)
_ID_LABEL_RE = re.compile(
    r"(?:\b(?:PO|P\.O\.|order|invoice|quote|quotation|ref|reference|customer|cust|client|tax|VAT|registration|reg)\b"
    r"(?:\s*(?:no\.?|number|num\.?|#|id)\s*[:：#]?|\s*[:：#])\s*|订单号|订单编号|询价单号|客户编号|税号|注册号|合同号)"
    r"\s*[:：#]?\s*(?=[A-Z0-9\-/]*\d)[A-Z0-9][A-Z0-9\-/]{2,}"
    r"|\b(?:PO|P\.O\.|INV|REF)\s*[:：#\-]?\s*(?=[A-Z0-9\-/]*\d)[A-Z0-9][A-Z0-9\-/]{2,}",
    re.IGNORECASE,
)
_ADDRESS_LABEL_RE = re.compile(
    r"(?:address|addr\.?|ship\s*to|deliver(?:y)?\s*to|地址|收货地址|送货地址)\s*[:：]\s*[^\n]+",
    re.IGNORECASE,
)
_STREET_RE = re.compile(
    r"\b\d{1,5}[A-Za-z]?\s+(?:[A-Z][A-Za-z.\-]*\s+){1,4}(?:Street|St\.?|Road|Rd\.?|Avenue|Ave\.?|Boulevard|Blvd\.?|Lane|Ln\.?|Drive|Dr\.?)\b[^\n,;]*",
)
_CN_ADDRESS_RE = re.compile(r"[\u4e00-\u9fff]{2,}(?:省|市)[\u4e00-\u9fff\d]{1,}(?:区|县|镇)[\u4e00-\u9fff\d]{0,}(?:路|街|道)[\u4e00-\u9fff\d\-]{0,}号?")
_POSTCODE_LABEL_RE = re.compile(r"(?:zip|postal\s*code|postcode|邮编)\s*[:：]?\s*[A-Z0-9\- ]{3,10}", re.IGNORECASE)

_INTL_PHONE_RE = re.compile(r"(?<!\w)\+\d[\d\s\-().]{5,}\d")
_PHONE_LABEL = r"(?:tel|telephone|phone|mob|mobile|cell|fax|whatsapp|call|电话|手机|座机|传真|联系电话)"
_LABELED_PHONE_RE = re.compile(
    _PHONE_LABEL + r"\s*(?:no\.?)?\s*[:：.]?\s*\+?[\d\s\-().]{5,}\d",
    re.IGNORECASE,
)
_CN_MOBILE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_GROUPED_PHONE_RE = re.compile(r"(?<![\w\-.])\(?\d{2,4}\)?[\s\-.]\d{2,4}(?:[\s\-.]\d{2,5}){1,3}(?![\w\-])")

_PERSON_TITLE_RE = re.compile(r"\b(?:Mr|Mrs|Ms|Miss|Dr|Mx)\.?\s+[A-Z][\w'\-]+(?:\s+[A-Z][\w'\-]+)?")
_CN_PERSON_TITLE_RE = re.compile(r"[\u4e00-\u9fff]{1,2}(?:先生|女士|小姐)")
_GREETING_NAME_RE = re.compile(
    r"\b((?:Dear|Hi|Hello|Hey)\s+)([A-Z][a-z'\-]+(?:\s+[A-Z][a-z'\-]+)?)(?=\s*[,，!.\n]|$)"
)
_SIGNOFF_RE = re.compile(
    r"^\s*(?:--\s*|best regards|kind regards|regards|best|thanks(?:\s+and\s+regards)?|thank you|sincerely|cheers|mit freundlichen gr(?:ü|u)(?:ß|ss)en|顺祝|此致|祝好)\s*[,，!！.]?\s*$",
    re.IGNORECASE,
)
_COMPANY_SUFFIX_RE = re.compile(
    r"\b(?:[A-Z][\w&.'\-]*\s+){1,5}(?:Co\.,?\s*Ltd\.?|Ltd\.?|Limited|Inc\.?|LLC|L\.L\.C\.|GmbH|Corp\.?|Corporation|Company|S\.A\.|S\.r\.l\.|B\.V\.|PLC|Pte\.?\s*Ltd\.?)(?=\W|$)",
)
_COMPANY_SUFFIX_TAIL_RE = re.compile(
    r"[\s,]+(?:Co\.,?\s*Ltd\.?|Ltd\.?|Limited|Inc\.?|LLC|GmbH|Corp\.?|Corporation|Company|有限公司)\s*$",
    re.IGNORECASE,
)
_CN_COMPANY_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9（）()]{2,30}(?:有限公司|股份公司|集团|工厂)")
_COMPANY_INTRO_RE = re.compile(
    r"\b((?:[Ww]e are|[Tt]his is|[Ff]rom|[Cc]ompany\s*[:：])\s+)([A-Z][\w&.'\-]+(?:\s+[A-Z][\w&.'\-]+){0,4})",
)

_DATE_LIKE_RE = re.compile(r"^\s*\d{1,4}[\-./]\d{1,2}[\-./]\d{1,4}\s*$")

_GENERIC_GREETING_WORDS = {
    "sir", "madam", "team", "all", "there", "sales", "everyone", "sirs",
    "colleagues", "partner", "partners", "supplier", "suppliers", "friend", "friends",
}

_NON_PHONE_BEFORE_RE = re.compile(
    r"(?:qty|quantity|pcs|pieces|units|price|usd|eur|cny|rmb|\$|€|¥|model|part|drawing|tolerance|±|\+/-|hs\s*code|标准|数量|单价)\s*[:：]?\s*$",
    re.IGNORECASE,
)


def _digit_count(s: str) -> int:
    return sum(ch.isdigit() for ch in s)


class Redactor:
    """Replace identifiers in text with the placeholders from the RFQ labeling spec."""

    def __init__(self) -> None:
        self.known: List[Tuple[str, str]] = []  # (literal, placeholder)
        self.counts: Dict[str, int] = {}

    def add_known(self, value: Any, placeholder: str) -> None:
        if not isinstance(value, str):
            return
        value = value.strip()
        if len(value) < 2 or value in PLACEHOLDERS:
            return
        if "@" in value and placeholder == "[EMAIL]":
            self.known.append((value, "[EMAIL]"))
        m = re.match(r'^"?([^"<]+?)"?\s*<([^>]+)>$', value)
        if m:
            name = m.group(1).strip()
            self.known.append((m.group(2).strip(), "[EMAIL]"))
            if len(name) >= 2:
                self.known.append((name, "[PERSON]"))
                for part in name.split():
                    if len(part) >= 3 and part[0].isupper():
                        self.known.append((part, "[PERSON]"))
            return
        if "@" in value:
            return
        # A stored "company" that is really a sentence would erase business text; rely on patterns instead.
        if placeholder == "[COMPANY]" and (len(value) > 60 or re.search(r"[.!?]\s|\b(?:please|quote|we are|need)\b", value, re.IGNORECASE)):
            return
        self.known.append((value, placeholder))
        if placeholder == "[PERSON]":
            for part in value.split():
                if len(part) >= 3 and part[0].isupper():
                    self.known.append((part, "[PERSON]"))
        if placeholder == "[COMPANY]":
            short = _COMPANY_SUFFIX_TAIL_RE.sub("", value).strip(" ,.")
            if len(short) >= 3 and short != value:
                self.known.append((short, "[COMPANY]"))

    def _count(self, placeholder: str, n: int = 1) -> None:
        if n:
            self.counts[placeholder] = self.counts.get(placeholder, 0) + n

    def _sub(self, pattern: "re.Pattern[str]", text: str, placeholder: str) -> str:
        def repl(m: "re.Match[str]") -> str:
            self._count(placeholder)
            return placeholder

        return pattern.sub(repl, text)

    def _phones(self, text: str) -> str:
        def grouped(m: "re.Match[str]") -> str:
            s = m.group(0)
            if _digit_count(s) < 7 or _digit_count(s) > 15 or _DATE_LIKE_RE.match(s):
                return s
            before = text[max(0, m.start() - 16): m.start()]
            if _NON_PHONE_BEFORE_RE.search(before):
                return s
            self._count("[PHONE]")
            return "[PHONE]"

        text = self._sub(_LABELED_PHONE_RE, text, "[PHONE]")
        text = self._sub(_INTL_PHONE_RE, text, "[PHONE]")
        text = self._sub(_CN_MOBILE_RE, text, "[PHONE]")
        return _GROUPED_PHONE_RE.sub(grouped, text)

    def _signatures(self, text: str) -> str:
        lines = text.split("\n")
        for i, line in enumerate(lines):
            if _SIGNOFF_RE.match(line) and any(l.strip() for l in lines[i + 1:]):
                self._count("[SIGNATURE]")
                return "\n".join(lines[: i + 1] + ["[SIGNATURE]"])
        return text

    def text(self, value: Any) -> Any:
        if not isinstance(value, str) or not value:
            return value
        text = value
        # Label-based patterns first, so a known name inside "Skype: name" or "Beispiel Ltd"
        # does not hide the handle or company pattern.
        text = self._sub(_HANDLE_RE, text, "[HANDLE]")
        text = self._sub(_COMPANY_SUFFIX_RE, text, "[COMPANY]")
        text = self._sub(_CN_COMPANY_RE, text, "[COMPANY]")
        for literal, placeholder in sorted(set(self.known), key=lambda kv: -len(kv[0])):
            pat = re.escape(literal)
            # Do not match inside an existing placeholder such as [PERSON].
            if literal[0].isascii() and literal[0].isalnum():
                pat = r"(?<![\w\[])" + pat
            if literal[-1].isascii() and literal[-1].isalnum():
                pat = pat + r"(?![\w\]])"
            text, n = re.subn(pat, placeholder, text, flags=re.IGNORECASE)
            self._count(placeholder, n)
        text = self._signatures(text)
        text = self._sub(_EMAIL_RE, text, "[EMAIL]")
        text = self._sub(_URL_RE, text, "[URL]")
        text = self._phones(text)
        text = self._sub(_IBAN_RE, text, "[ACCOUNT]")
        text = self._sub(_ACCOUNT_LABEL_RE, text, "[ACCOUNT]")
        text = self._sub(_IP_RE, text, "[IP]")
        text = self._sub(_DOMAIN_RE, text, "[URL]")
        text = self._sub(_ADDRESS_LABEL_RE, text, "[ADDRESS]")
        text = self._sub(_STREET_RE, text, "[ADDRESS]")
        text = self._sub(_CN_ADDRESS_RE, text, "[ADDRESS]")
        text = self._sub(_POSTCODE_LABEL_RE, text, "[ADDRESS]")
        text = self._sub(_ID_LABEL_RE, text, "[ID]")
        text = self._sub(_PERSON_TITLE_RE, text, "[PERSON]")
        text = self._sub(_CN_PERSON_TITLE_RE, text, "[PERSON]")

        def greeting(m: "re.Match[str]") -> str:
            if m.group(2).lower() in _GENERIC_GREETING_WORDS:
                return m.group(0)
            self._count("[PERSON]")
            return m.group(1) + "[PERSON]"

        text = _GREETING_NAME_RE.sub(greeting, text)

        def intro(m: "re.Match[str]") -> str:
            if m.group(2).startswith("["):
                return m.group(0)
            self._count("[COMPANY]")
            return m.group(1) + "[COMPANY]"

        text = _COMPANY_INTRO_RE.sub(intro, text)
        return text

    def value(self, v: Any) -> Any:
        if isinstance(v, str):
            return self.text(v)
        if isinstance(v, dict):
            return {k: self.value(x) for k, x in v.items()}
        if isinstance(v, list):
            return [self.value(x) for x in v]
        return v


# ---------------------------------------------------------------------------
# Export document
# ---------------------------------------------------------------------------


def _json(value: Optional[str], default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except ValueError:
        return default


def open_readonly(db_path: str | Path) -> sqlite3.Connection:
    """Open an existing SQLite database read-only (mode=ro). Never creates or writes it."""
    if str(db_path) == ":memory:":
        raise ConsentError("Consented export needs a database file.")
    path = Path(db_path)
    if not path.exists():
        raise ConsentError(f"Inquiry database not found: {db_path}")
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


_PAYLOAD_ID_KEYS = (
    (("sender", "from", "sender_email", "reply_to", "cc", "to"), "[EMAIL]"),
    (("sender_name", "contact", "contact_name", "name", "contact_person"), "[PERSON]"),
    (("company", "company_name", "customer", "brand"), "[COMPANY]"),
    (("phone", "mobile", "tel", "fax"), "[PHONE]"),
    (("website", "domain", "url"), "[URL]"),
    (("address",), "[ADDRESS]"),
)


def payload_identifiers(payload: Any) -> List[Tuple[Any, str]]:
    out: List[Tuple[Any, str]] = []
    if not isinstance(payload, dict):
        return out
    scopes = [payload]
    for key in ("email", "crm", "contact", "customer"):
        if isinstance(payload.get(key), dict):
            scopes.append(payload[key])
    for scope in scopes:
        for keys, placeholder in _PAYLOAD_ID_KEYS:
            for key in keys:
                v = scope.get(key)
                if isinstance(v, list):
                    out.extend((x, placeholder) for x in v)
                else:
                    out.append((v, placeholder))
    return out


def _country(payload: Dict[str, Any]) -> Optional[str]:
    if not isinstance(payload, dict):
        return None
    crm = payload.get("crm") if isinstance(payload.get("crm"), dict) else {}
    for key in ("country", "region"):
        v = crm.get(key) or payload.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone() is not None


def build_inquiryos_export(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Build the de-identified export document from an open InquiryOS connection."""
    red = Redactor()
    inquiries = [dict(r) for r in conn.execute("SELECT * FROM inquiries ORDER BY id")]
    reviews_all = [dict(r) for r in conn.execute("SELECT * FROM reviews ORDER BY id")]

    for inq in inquiries:
        red.add_known(inq.get("sender"), "[EMAIL]")
        red.add_known(inq.get("company"), "[COMPANY]")
        for literal, placeholder in payload_identifiers(_json(inq.get("payload_json"), {})):
            red.add_known(literal, placeholder)
    for rv in reviews_all:
        red.add_known(rv.get("reviewer"), "[PERSON]")

    has_taxonomy = _table_exists(conn, "taxonomy_assignments")
    records = []
    for index, inq in enumerate(inquiries, start=1):
        payload = _json(inq.get("payload_json"), {})
        classifications = []
        for c in conn.execute(
            "SELECT scenario, version, is_latest, backend, envelope_json, created_at FROM classifications "
            "WHERE inquiry_id = ? ORDER BY scenario, version",
            (inq["id"],),
        ):
            env = _json(c["envelope_json"], {})
            classifications.append(
                {
                    "scenario": c["scenario"],
                    "version": c["version"],
                    "is_latest": bool(c["is_latest"]),
                    "backend": c["backend"],
                    "decision": red.value(env.get("decision")),
                    "confidence": env.get("confidence"),
                    "reason_codes": env.get("reason_codes"),
                    "evaluated": env.get("evaluated", False),
                    "evaluation_status": env.get("evaluation_status", "未评测"),
                    "created_at": c["created_at"],
                }
            )
        reviews = []
        for rv in reviews_all:
            if rv["inquiry_id"] != inq["id"]:
                continue
            reviews.append(
                {
                    "status": rv["status"],
                    "reviewer": "[PERSON]" if rv.get("reviewer") else None,
                    "corrected_fields": red.value(_json(rv["corrected_fields_json"], {})),
                    "effective_decision": red.value(_json(rv["effective_decision_json"], {})),
                    "note": red.text(rv.get("note")),
                    "created_at": rv["created_at"],
                }
            )
        latest_cls = next(
            (c for c in classifications if c["scenario"] == "inquiry_classification" and c["is_latest"]),
            None,
        )
        if reviews:
            effective = {"source": "human_reviewed", "decision": reviews[-1]["effective_decision"]}
        elif latest_cls is not None:
            effective = {"source": "ai_original", "decision": latest_cls["decision"]}
        else:
            effective = None
        taxonomy: Dict[str, Any] = {}
        if has_taxonomy:
            for t in conn.execute(
                "SELECT field, value, source, updated_at FROM taxonomy_assignments WHERE inquiry_id = ? ORDER BY field",
                (inq["id"],),
            ):
                taxonomy[red.text(t["field"])] = {
                    "value": red.text(t["value"]),
                    "source": t["source"],
                    "updated_at": t["updated_at"],
                }
        records.append(
            {
                "record_id": f"R-{index:04d}",
                "is_demo": bool(inq.get("is_demo")),
                "source_type": inq.get("source_type"),
                "language": payload.get("language") if isinstance(payload, dict) and isinstance(payload.get("language"), str) else None,
                "received_at": inq.get("received_at"),
                "country_or_region": red.text(_country(payload)),
                "crm_industry": red.text(inq.get("crm_industry")),
                "crm_stage": red.text(inq.get("crm_stage")),
                "input": {
                    "subject": red.text(inq.get("subject")),
                    "body": red.text(inq.get("body")),
                },
                "classifications": classifications,
                "reviews": reviews,
                "review_status": reviews[-1]["status"] if reviews else "unreviewed",
                "effective_classification": effective,
                "taxonomy": taxonomy,
            }
        )
    return make_document("inquiryos", records, red.counts)


def _walk_strings(v: Any) -> Iterable[str]:
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for x in v.values():
            yield from _walk_strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from _walk_strings(x)


def residual_scan(records: Any) -> List[Dict[str, str]]:
    """Run the labeling-spec residual identifier patterns over exported records."""
    found: List[Dict[str, str]] = []
    seen = set()
    for s in _walk_strings(records):
        for item in find_residual_identifiers(s):
            key = (item["kind"], item["match"])
            if key not in seen:
                seen.add(key)
                found.append(item)
    return found


def make_document(source: str, records: List[Dict[str, Any]], counts: Dict[str, int]) -> Dict[str, Any]:
    residual = residual_scan(records)
    return {
        "export_format": EXPORT_FORMAT,
        "spec_version": SPEC_VERSION,
        "source": source,
        "deidentified": True,
        "uploaded": False,
        "generated_at": _now(),
        "record_count": len(records),
        "redaction_counts": dict(sorted(counts.items())),
        "kept": [
            "structured fields (subject/body after redaction, country or region, CRM industry and stage, dates)",
            "classifications (all versions, with confidence and evaluation status)",
            "human review corrections, effective classification, and taxonomy values",
        ],
        "removed_fields": [
            "sender", "company", "contact details", "source file names and locations", "content hashes",
            "database ids", "attachments and raw content",
        ],
        "limitations": (
            "Automatic de-identification follows docs/RFQ_LABELING_SPEC.md section 2 but cannot prove "
            "that every name, company name, address, or other identifier was removed. A person must "
            "review this file before it is shared. Demo records are fictional and are not real customer data."
        ),
        "residual_identifier_check": {
            "patterns": "jev.labeling.find_residual_identifiers",
            "residual_count": len(residual),
            "residuals": residual,
            "proves_full_deidentification": False,
        },
        "records": records,
    }


def check_output(db_path: str | Path, output: str | Path) -> Path:
    out = Path(output)
    db = Path(db_path)
    resolved = out.resolve()
    protected = {consent_path(db_path).resolve(), consent_history_path(db_path).resolve(), db.resolve()}
    if resolved in protected:
        raise ConsentError("Export output must not overwrite the database or the consent record.")
    if resolved.name == db.name or resolved.name.startswith(db.name + "-") or resolved.name.startswith(db.name + "."):
        raise ConsentError("Export output must not overwrite the database or its side files.")
    if resolved.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
        raise ConsentError("Export output must be a data file (for example .json), not a database file.")
    if out.exists():
        raise ConsentError(f"Export output already exists: {out}. Choose a new file name.")
    return out


def write_document(out: Path, doc: Dict[str, Any]) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(out), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")


def render_document(doc: Dict[str, Any]) -> bytes:
    return (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def export_inquiryos(db_path: str | Path, output: str | Path) -> Dict[str, Any]:
    """Write a de-identified InquiryOS export to a local file, only if the user agreed and export is on.

    Checks consent before opening the database. Opens the database read-only.
    """
    state = read_consent(db_path)
    if not state["enabled"]:
        raise ConsentRequired(
            "Consented export is off (default). Read the purpose and agree first: "
            "'python3 -m jev export-consent explain', then 'python3 -m jev export-consent agree --i-agree'."
        )
    out = check_output(db_path, output)
    conn = open_readonly(db_path)
    try:
        doc = build_inquiryos_export(conn)
    finally:
        conn.close()
    doc["consent"] = {"agreed": state["agreed"], "agreed_at": state["agreed_at"], "enabled": True}
    write_document(out, doc)
    return {
        "status": "ok",
        "output": str(out),
        "record_count": doc["record_count"],
        "uploaded": False,
        "residual_identifier_count": doc["residual_identifier_check"]["residual_count"],
        "review_required": True,
    }


def build_inquiryos_document_if_consented(db_path: str | Path) -> Dict[str, Any]:
    """Return the de-identified document (for a browser download) only if consent is on."""
    state = read_consent(db_path)
    if not state["enabled"]:
        raise ConsentRequired("Consented export is off (default). Agree first.")
    conn = open_readonly(db_path)
    try:
        doc = build_inquiryos_export(conn)
    finally:
        conn.close()
    doc["consent"] = {"agreed": state["agreed"], "agreed_at": state["agreed_at"], "enabled": True}
    return doc
