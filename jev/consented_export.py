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
import stat
import tempfile
import unicodedata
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
    try:
        st = os.lstat(path)
    except OSError:
        state["recorded"] = False
        return state
    # A symlinked (or otherwise non-regular) consent file is not trusted: OFF (L1).
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        state["recorded"] = True
        state["warning"] = "Consent file is a symbolic link or not a regular file; export stays off."
        return state
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            data = json.loads(fh.read())
    except (OSError, ValueError, UnicodeDecodeError):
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
    if path.is_symlink():
        return
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")


def _save_state(db_path: str | Path, state: Dict[str, Any], event: str, channel: str) -> Dict[str, Any]:
    stored = {k: v for k, v in state.items() if k not in ("recorded", "warning", "consent_file")}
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
    r"(?:account\s*(?:no\b\.?|number\b|#)|acct\.?\s*(?:no\b\.?)?|bank\s*account|账号|账户|帐号)\s*[:：#]?\s*[A-Z0-9][A-Z0-9\- ]{5,}[A-Z0-9]",
    re.IGNORECASE,
)
_AT_MENTION_RE = re.compile(
    r"(?<![A-Za-z0-9_.])@(?P<name>[" + "王李张刘陈杨黄赵吴周徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾肖田董袁潘于蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛闫段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向汤" + r"][\u4e00-\u9fff]{1,2}?|[A-Za-z][A-Za-z'\-]{1,30})"
)
_HANDLE_RE = re.compile(
    r"(?:skype|telegram|whatsapp|wechat|weixin|qq|微信)\s*(?:id|号)?\s*[:：]\s*\+?[A-Za-z0-9_.\-]{3,}"
    r"|(?:whatsapp|wechat|weixin|微信)\s*(?:id|号)?\s+is\s+[A-Za-z][A-Za-z0-9_.\-]{2,}"
    r"|(?:whatsapp|wechat|weixin|微信|加微信)\s+[A-Za-z][A-Za-z0-9_.\-]*\d[A-Za-z0-9_.\-]*",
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
    # With a colon, the rest of the line is the address. Without a colon, only when what follows
    # looks like an address (starts with a digit, or contains a street word), so business phrases
    # such as "ship to our warehouse" or "delivery to be confirmed" stay.
    r"(?:\b(?:address|addr\.?|ship\s*to|deliver(?:y)?\s*to)\b\s*[:：]\s*[^\n]+"
    r"|\b(?:address|ship\s*to|deliver(?:y)?\s*to)\b\s+(?:\d|[^\n]{0,40}?(?:street|road|avenue|lane|stra(?:ss|ß)e|str\.|weg)\b)[^\n]*"
    r"|(?:地址|收货地址|送货地址|交货地址)\s*[:：]?\s*[^\n]+)",
    re.IGNORECASE,
)
_STREET_RE = re.compile(
    r"\b\d{1,5}[A-Za-z]?\s+(?:[A-Z][A-Za-z.\-]*\s+){1,4}(?:Street|St\.?|Road|Rd\.?|Avenue|Ave\.?|Boulevard|Blvd\.?|Lane|Ln\.?|Drive|Dr\.?)\b[^\n,;]*",
)
_CN_ADDRESS_RE = re.compile(
    r"(?:[\u4e00-\u9fff]{2,}市)?[\u4e00-\u9fff]{1,8}(?:区|县)[\u4e00-\u9fff]{1,10}(?:街道|镇|乡)[\u4e00-\u9fff]{1,10}(?:社区|村|小区)"
    r"|(?:[\u4e00-\u9fff]{2,}(?:省|自治区))?\s*[\u4e00-\u9fff]{2,}市\s*(?:[\u4e00-\u9fff\d]{1,8}(?:区|县|镇)\s*)?"
    r"[\u4e00-\u9fff\d]{0,12}?(?:路|街|道|巷|大道)\s*\d*\s*(?:号|弄)?"
    r"(?:\s*\d+\s*(?:号楼|栋|幢|座|楼|层|室|单元))*"
    r"|[\u4e00-\u9fff]{2,}(?:区|县)\s*[\u4e00-\u9fff\d]{1,12}(?:路|街|道|巷|大道)\s*\d+\s*号?(?:\s*\d+\s*(?:号楼|栋|楼|层|室))*"
)
_POSTCODE_LABEL_RE = re.compile(
    r"(?:zip|postal\s*code|postcode|邮编)\s*[:：]?\s*[A-Z0-9\- ]{3,10}"
    r"|\bPLZ\.?\s*[:：]?\s*\d{4,5}\b"
    r"|(?<![\w\-])(?<!quantity )(?<!qty )(?<!order )\d{5},\s*(?!(?:pieces|pcs|units|sets|items|parts)\b)[A-ZÄÖÜ][a-zäöüß\-]+\b",
    re.IGNORECASE,
)
_OBF_AT = (
    r"(?:\(\s*(?:at|ät)\s*\)|\[\s*(?:at|ät)\s*\]|\{\s*(?:at|ät)\s*\}|<\s*(?:at|ät)\s*>"
    r"|（\s*(?:at|ät)\s*）|【\s*(?:at|ät)\s*】|\s+(?:at|ät)\s+|\s*[@＠]\s*)"
)
_OBF_DOT = (
    r"(?:\(\s*dot\s*\)|\[\s*dot\s*\]|\{\s*dot\s*\}|<\s*dot\s*>|（\s*dot\s*）|【\s*dot\s*】"
    r"|\s+dot\s+|\(\s*punkt\s*\)|\[\s*punkt\s*\]|\s*[.．]\s*)"
)
_OBF_AT_BRACKETED = (
    r"(?:\(\s*(?:at|ät|[aA])\s*\)|\[\s*(?:at|ät|[aA])\s*\]|\{\s*(?:at|ät|[aA])\s*\}|<\s*(?:at|ät|[aA])\s*>"
    r"|（\s*(?:at|ät|[aA])\s*）|【\s*(?:at|ät|[aA])\s*】|\s*[@＠#]\s*)"
)
_OBF_AT_BARE = r"(?:\s+(?:at|ät)\s+)"
# Words that come before " at " in ordinary sentences ("Look at example dot com").
_OBF_NOT_LOCAL = (
    r"(?!(?:look|looking|see|check|arrive|arrived|arriving|meet|meeting|start|starts|starting|begin|"
    r"available|stay|staying|work|working|stop|aim|aimed|glance|view|views)\s+at\s)"
)
_OBFUSCATED_EMAIL_RE = re.compile(
    # Needs at least one obfuscation marker or spacing, so plain emails stay with _EMAIL_RE.
    # The local part may already be [PERSON] when a known first name was replaced earlier.
    r"(?<![\w.\[])" + _OBF_NOT_LOCAL + r"(?:\[PERSON\]|[A-Za-z0-9._%+\-]+)"
    r"(?:\s*" + _OBF_AT_BRACKETED + r"\s*[A-Za-z0-9\-]+(?:\s*" + _OBF_DOT + r"\s*[A-Za-z0-9\-]+)+"
    r"|\s*" + _OBF_AT_BARE + r"\s*[A-Za-z0-9\-]+(?:\s*" + _OBF_DOT + r"\s*[A-Za-z0-9\-]+)+"
    r"|\s*@\s*[A-Za-z0-9\-]+(?:\s*" + _OBF_DOT + r"\s*[A-Za-z0-9\-]+)+)",
    re.IGNORECASE,
)
_DE_STREET_RE = re.compile(
    r"\b(?:[A-ZÄÖÜ][\wÄÖÜäöüß.\-]*\s+){0,3}[A-ZÄÖÜ]?[\wÄÖÜäöüß\-]*"
    r"(?:stra(?:ß|ss)e|str\.|weg|gasse|platz|allee)\s*\d+\s*[a-zA-Z]?\b",
    re.IGNORECASE,
)
_POSTCODE_CITY_RE = re.compile(
    r"(?<![\w\-])(?:\d{5}|\d{6})\s+[A-ZÄÖÜ][a-zäöüß\-]+(?:\s+[A-ZÄÖÜ][a-zäöüß\-]+)?\b"
    r"|\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b"
    r"|\b\d{5}-\d{4}\b"
)
_LOCAL_PHONE_RE = re.compile(r"(?<![\w\-.+])\(?0\d{1,4}\)?[\s\-.]?\d{3,4}[\s\-.]?\d{3,8}(?:[\s\-.]?\d{2,5})?(?![\w\-])")
_SIGNOFF_TAIL_RE = re.compile(
    r"(?:^|[\s,，.!?！？;；])(?:--\s*|best regards|kind regards|warm regards|regards|best wishes|best|"
    r"thanks(?:\s*(?:and|&)\s*regards)?|thank you|many thanks|sincerely(?:\s+yours)?|cheers|"
    r"yours\s+(?:faithfully|sincerely|truly)|br|"
    r"mit freundlichen gr(?:ü|u)(?:ß|ss)en|顺祝商祺|此致|祝好)\s*[,，!！.]?\s*$",
    re.IGNORECASE,
)
_VAT_RE = re.compile(
    r"\b(?:VAT|USt[\s.\-]*Id(?:Nr)?\.?|UID|MwSt|BTW|TVA|tax\s*id|TIN|EIN)\s*[-/]?\s*(?:nr\.?|no\.?|number|id|reg\.?|registration)?\s*[:：#]?\s*(?:is\s+|lautet\s+)?(?:[A-Z]{2,3}\s?)?\d[A-Z0-9\-/]{4,}"
    r"|\b(?:EORI|DUNS|D-U-N-S)\s*(?:no\.?|number|id)?\s*[:：#]?\s*(?:[A-Z]{2}\s?)?\d[\d\s\-]{5,}\d"
    r"|(?:增值税号|纳税人识别号|统一社会信用代码)\s*[:：]?\s*[A-Z0-9]{6,}",
    re.IGNORECASE,
)
_NAME_WORD = r"[^\W\d_](?:[^\W\d_]|['\-])*"
_NAME_SEQ = (
    r"(?:" + _NAME_WORD + r")"
    r"(?:\s+[^\W\d_]\.)?"  # middle initial, "Peter J. Novak"
    r"(?:[ \t]+" + _NAME_WORD + r"){0,2}"
)
_PERSON_CUE = (
    r"(?:(?:my|our)\s+)?(?:colleague|contact\s+person|contact|attn|attention|fao|sender|"
    r"for\s+the\s+attention\s+of|"
    r"(?:sales|service|project|application|support|account)\s+(?:engineer|manager|representative|rep|contact)|"
    r"engineer|purchasing|procurement|cc|c\.c\.)"
    r"|(?:please\s+|kindly\s+)?(?:contact|ask|call|reach\s+out\s+to|reach|speak\s+(?:to|with)|talk\s+to|"
    r"liaise\s+with|update|tell|inform|notify|let|remind|advise|ping|loop\s+in|copy|include|add|invite|"
    r"e-?mail|fax|sms|slack|dingtalk|ding\s*talk|teams|skype|telegram|signal|imessage|line|"
    r"bring|introduce|assign|text|wechat|whatsapp|remove|share|help|meet|join|forward|bcc|mention)"
    r"|(?:our|the)\s+buyer\s+is"
)
_PERSON_CUE_RE = re.compile(
    r"\b(" + _PERSON_CUE + r")"
    # Separator: spaces, or a label separator such as ":", ".", ".:", " - ".
    r"((?:\s*[:：]\s*|\.\s*:?\s*|\s+[-–—]\s+|\s+))(" + _NAME_SEQ + r")\b",
    re.IGNORECASE,
)
_PERSON_LABEL_RE = re.compile(
    r"\b((?:contact\s+person|contact\s+name|contacts|contact|attn|attention|name|buyer|from|cc|c\.c\.|"
    r"fao|sender|for\s+the\s+attention\s+of)"
    r"\s*(?:[:：]|\.\s*:|\s+[-–—])\s*)"
    r"(" + _NAME_SEQ + r")",
    re.IGNORECASE,
)
# "Anja Weiss from purchasing": a full name followed by a department.
_NAME_FROM_DEPT_RE = re.compile(
    r"\b(" + _NAME_WORD + r"[ \t]+" + _NAME_WORD + r")(?=[ \t]+(?:from|of|in|at)[ \t]+(?:the[ \t]+)?"
    r"(?:purchasing|procurement|sales|engineering|quality|buying|sourcing|purchase)\b)",
    re.IGNORECASE,
)
_CN_PERSON_LABEL_RE = re.compile(
    r"((?:联系人|联络人|收件人|对接人|负责人|姓名|采购|请联系|可联系|请找|联系)\s*[:：]?\s*)"
    r"([\u4e00-\u9fff](?:[ \t\u3000]*[·•]?[ \t\u3000]*[\u4e00-\u9fff]){1,2}?)"
    r"(?=[\s，,。.!！;；:：\[]|报价|谢谢|$|[\u4e00-\u9fff]?(?:负责|是))"
)
_CN_SELF_INTRO_RE = re.compile(r"((?:我是|我叫|本人是)\s*)([\u4e00-\u9fff]{2,3})(?=[\s，,。.!！]|$)")
_CN_COMPANY_PERSON_RE = re.compile(r"(\[COMPANY\]\s*的\s*)([\u4e00-\u9fff]{2,3})(?=[\s，,。.!！]|$)")
_CN_COMPANY_TAIL_RE = re.compile(
    r"(?:[\u4e00-\u9fff]{2,3}(?:省|市))?[\u4e00-\u9fff]{2,10}?"
    r"(?:精密机械|机械制造|机械|精密|科技|实业|制造|电子|模具|五金|设备|器材|材料|配件|自动化|电气|塑胶|塑料|钣金|传动|液压|仪器|仪表)"
    r"(?=的|[\s，,。；;：:]|$)"
)
_CN_COMPANY_INTRO_RE = re.compile(r"((?:我们是|我来自|来自|这里是)\s*)([\u4e00-\u9fff]{3,20}?)(?=的|，|,|。|\s|$)")
_NOT_PERSON_WORDS = {
    "sales", "team", "support", "us", "me", "the", "our", "your", "please", "purchasing", "service",
    "customer", "department", "office", "manager", "supplier", "monday", "tuesday", "wednesday",
    "thursday", "friday", "saturday", "sunday", "january", "february", "march", "april", "may",
    "june", "july", "august", "september", "october", "november", "december",
    # Business words that can follow a contact cue without being a name.
    "for", "about", "if", "when", "regarding", "to", "with", "before", "after", "once", "again",
    "surface", "surfaces", "details", "detail", "info", "information", "number", "numbers",
    "email", "phone", "address", "person", "persons", "list", "form", "page", "us", "him", "her",
    "them", "me", "you", "someone", "anyone", "back", "directly", "below", "above", "asap",
    "today", "tomorrow", "next", "week", "via", "by", "on", "at", "in", "is", "are", "will",
    "would", "can", "should", "and", "or", "of", "we", "they", "he", "she", "it", "this", "that",
    "center", "centre", "point", "points", "line", "person's", "engineer", "engineering",
    "quality", "procurement", "regarding", "soon", "later", "now", "here", "there", "first",
    "out", "drawings", "drawing", "attached", "bracket", "brackets", "documents", "document",
    "back", "quotation", "quote", "quotes", "samples", "sample", "prices", "price", "offer",
    "regarding", "about", "lead", "time", "delivery", "date", "dates", "specs", "specifications",
    # Technical or business terms seen after "contact"/"ask" (over-redaction reported on ee4b7ca).
    "angle", "angles", "iso", "din", "see", "accounts", "payable", "receivables", "fedex", "ups",
    "dhl", "tnt", "lens", "lenses", "pressure", "area", "areas", "point", "materials", "material",
    "follow", "follows", "following", "germany", "china", "europe", "usa", "from",
    "interested", "available", "ready", "looking", "waiting", "happy", "keen", "willing",
    "unable", "away", "busy", "unavailable", "located", "based", "new", "not", "also",
    "asked", "reviewed", "sent", "confirmed", "replied", "requested", "wants", "needs",
    "said", "wrote", "called", "emailed", "approved", "signed", "checked", "updated",
    "forwarded", "provided", "submitted", "ordered", "created", "prepared", "handled",
    "managed", "reported", "shared", "assigned", "recommended", "suggested",
    "was", "has", "have", "had", "did", "does", "do", "could", "might", "must", "shall",
    "know", "knows",
    "meeting", "meetings", "call", "calls", "channel", "channels", "group", "groups",
    "message", "messages", "chat", "chats", "item", "items",
}

def _fold(value: str) -> str:
    """Case-fold and normalize spelling variants: ß/ss, umlauts (ü/ue), accents (é/e)."""
    v = value.casefold().replace("ß", "ss")
    v = unicodedata.normalize("NFKD", v)
    v = "".join(ch for ch in v if not unicodedata.combining(ch))
    return v.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")


def _fold_pattern(literal: str) -> str:
    """Regex matching a literal and its spelling variants (Weisz/Weiss/Weiß, Muller/Müller)."""
    folded = _fold(literal)
    out = []
    i = 0
    alts = {
        "ss": "(?:ss|ß)", "ae": "(?:ae|ä|a)", "oe": "(?:oe|ö|o)", "ue": "(?:ue|ü|u)",
        "a": "[aàáâãäå]", "e": "[eèéêë]", "i": "[iìíîï]", "o": "[oòóôõöø]", "u": "[uùúûü]",
        "c": "[cç]", "n": "[nñ]", "y": "[yýÿ]",
    }
    while i < len(folded):
        two = folded[i:i + 2]
        if two in ("ss", "ae", "oe", "ue"):
            out.append(alts[two])
            i += 2
            continue
        ch = folded[i]
        out.append(alts.get(ch, re.escape(ch)) if ch.isalnum() else re.escape(ch))
        i += 1
    return "".join(out)


_INTL_PHONE_RE = re.compile(r"(?<!\w)\+\d[\d\s\-().]{5,}\d")
_PHONE_LABEL = r"(?:tel|telephone|phone|mob|mobile|cell|fax|whatsapp|call|电话|手机|座机|传真|联系电话)"
_LABELED_PHONE_RE = re.compile(
    _PHONE_LABEL + r"\s*(?:no\.?)?\s*[:：.]?\s*\+?[\d\s\-().]{5,}\d",
    re.IGNORECASE,
)
_CN_MOBILE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_GROUPED_PHONE_RE = re.compile(r"(?<![\w\-.])\(?\d{2,4}\)?[\s\-.]\d{2,4}(?:[\s\-.]\d{2,5}){1,3}(?![\w\-])")

_PERSON_TITLE_RE = re.compile(r"\b(?:Mr|Mrs|Ms|Miss|Dr|Mx)\.?\s+[A-Z][\w'\-]+(?:\s+[A-Z][\w'\-]+)?")
_CN_PERSON_TITLE_RE = re.compile(r"(?P<name>[\u4e00-\u9fff]{1,2})(?P<title>先生|女士|小姐)")
_GREETING_NAME_RE = re.compile(
    r"\b((?:Dear|Hi|Hello|Hey)\s+)([A-Z][a-z'\-]+(?:\s+[A-Z][a-z'\-]+)?)(?=\s*[,，!.\n]|$)"
)
_SIGNOFF_RE = re.compile(
    r"^\s*(?:--\s*|best regards|kind regards|regards|best|thanks(?:\s*(?:and|&)\s*regards)?|thank you|sincerely|cheers|"
    r"yours\s+(?:faithfully|sincerely|truly)|br|mit freundlichen gr(?:ü|u)(?:ß|ss)en|mit freundlichem gr(?:ü|u)(?:ß|ss)|"
    r"viele gr(?:ü|u)(?:ß|ss)e|lg|cordialement|saludos|谢谢|顺祝|此致|敬礼|祝好)\s*[,，!！.]?\s*$",
    re.IGNORECASE,
)
_COMPANY_SUFFIX_RE = re.compile(
    r"\b(?:[A-Z][\w&.'\-]*\s+){1,5}(?:Co\.,?\s*Ltd\.?|Co\.|Ltd\.?|Limited|Inc\.?|LLC|L\.L\.C\.|GmbH|Corp\.?|Corporation|Company|S\.A\.|S\.r\.l\.|B\.V\.|PLC|Pte\.?\s*Ltd\.?|Sp\.\s*z\s*o\.?\s*o\.?|S\.p\.A\.|s\.r\.o\.|"
    r"A/S|ApS|Oy|AB|AS|NV|N\.V\.|AG|KG|GmbH\s*&\s*Co\.\s*KG|Kft\.?|Ltd\.\s*Şti\.?)(?=\W|$)",
)
# "Novak Co confirmed." is a company even when the abbreviation has no period.
_COMPANY_CO_BARE_RE = re.compile(
    r"\b[A-Z][\w&.'\-]*(?:\s+[A-Z][\w&.'\-]*){0,4}\s+Co\b(?!\.)"
)
# A Latin name after a messaging cue, including "微信 Novak."
_CHANNEL_LATIN_NAME_RE = re.compile(
    r"(?P<cue>微信|加微信|企微|企业微信|(?i:whatsapp|wechat|weixin|line))"
    r"(?P<gap>\s+)"
    r"(?P<name>[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})?)"
    r"(?=\W|$)"
)
_COMPANY_SUFFIX_TAIL_RE = re.compile(
    r"[\s,]+(?:Co\.,?\s*Ltd\.?|Ltd\.?|Limited|Inc\.?|LLC|GmbH|Corp\.?|Corporation|Company|有限公司)\s*$",
    re.IGNORECASE,
)
_CN_COMPANY_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9（）()]{2,30}(?:有限公司|股份公司|贸易公司|集团|工厂)")
_COMPANY_INTRO_RE = re.compile(
    r"\b((?:[Ww]e are|[Tt]his is|[Ff]rom|[Cc]ompany\s*[:：])\s+)([A-Z][\w&.'\-]+(?:\s+[A-Z][\w&.'\-]+){0,4})",
)

_PO_BOX_RE = re.compile(
    r"\b(?:P\.?\s?O\.?\s*Box|Postfach|POB)\s*(?:no\.?\s*)?\d[\d\s\-]{0,12}\d|\b(?:P\.?\s?O\.?\s*Box|Postfach|POB)\s*(?:no\.?\s*)?\d",
    re.IGNORECASE,
)
_COUNTRY_POSTCODE_RE = re.compile(
    r"\b(?:D|A|CH|F|I|E|B|NL|L|PL|CZ|DK|S|N|FIN|H|IRL|P)-\d{4,5}[ \t]+[A-ZÄÖÜ][\wÄÖÜäöüß\-]+(?:[ \t]+[A-ZÄÖÜ][\wÄÖÜäöüß\-]+)?"
)
_CITY_POSTCODE_RE = re.compile(
    r"\b[A-ZÄÖÜ][a-zäöüß\-]+(?:\s+[A-ZÄÖÜ][a-zäöüß\-]+)?,?\s+\d{5}(?:-\d{4})?\b(?!\s*(?:pcs|pieces|units|sets|kg|mm|USD|EUR))"
)
_US_CITY_STATE_ZIP_RE = re.compile(
    # "Suite 5" only as part of an address (after a comma or a replaced street), not on its own.
    r"(?:,\s*|\[ADDRESS\]\s*)(?:Suite|Ste\.?|Unit|Apt\.?)\s*#?\s*\d+[A-Za-z]?\b"
    r"|,\s*[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?\s*,?\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?\b"
    r"|\b[A-Z][a-z]+,?\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?\b"
)
_EU_STREET_RE = re.compile(
    r"\b(?:Via|Viale|Piazza|Corso|Rue|Calle|Straat|Ulica)\s+(?:[A-ZÀ-Ö][\wÀ-öø-ÿ'\-]*|d[ei]|de|la|del|du|des|le)"
    r"(?:\s+(?:[A-ZÀ-Öa-z][\wÀ-öø-ÿ'\-]*)){0,3}?\s+\d+\s*[a-zA-Z]?\b",
)
_INLINE_SIGNOFF_RE = re.compile(
    r"((?:^|[\s,，.!?！？;；])(?:best regards|kind regards|warm regards|regards|best wishes|best|"
    r"thanks\s*(?:and|&)\s*regards|thanks|thank you|many thanks|sincerely(?:\s+yours)?|cheers|"
    r"yours\s+(?:faithfully|sincerely|truly)|br)\s*[,，]\s*|--\s*)(\S[^\n]*)$",
    re.IGNORECASE | re.MULTILINE,
)
_ISO_TIMESTAMP_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?"
)

_NOT_CITY_WORDS = {
    "quantity", "order", "orders", "part", "parts", "model", "drawing", "invoice", "quote", "item",
    "items", "batch", "lot", "revision", "rev", "delivery", "price", "total", "number", "no", "po",
    "ref", "reference", "code", "article", "material", "version", "qty", "position", "pos", "st",
    "serial", "type", "series", "project", "contract", "customer", "our", "the", "and", "for",
}

_DATE_LIKE_RE = re.compile(r"^\s*\d{1,4}[\-./]\d{1,2}[\-./]\d{1,4}\s*$")

_GENERIC_GREETING_WORDS = {
    "sir", "madam", "team", "all", "there", "sales", "everyone", "sirs",
    "colleagues", "partner", "partners", "supplier", "suppliers", "friend", "friends",
}

# Words that may follow a [PERSON] placeholder without being a surname.
_NOT_SURNAME_WORDS = _NOT_PERSON_WORDS | _GENERIC_GREETING_WORDS | {
    "iso", "cnc", "cad", "pdf", "rfq", "din", "astm", "en", "usd", "eur", "gmbh", "ltd", "inc",
    "street", "road", "company", "purchasing", "department", "mr", "mrs", "ms", "dr",
}



_NON_PHONE_BEFORE_RE = re.compile(
    r"(?:qty|quantity|pcs|pieces|units|price|usd|eur|cny|rmb|\$|€|¥|model|part|drawing|tolerance|±|\+/-|hs\s*code|标准|数量|单价)\s*[:：]?\s*$",
    re.IGNORECASE,
)


def _digit_count(s: str) -> int:
    return sum(ch.isdigit() for ch in s)


def _is_cjk(value: str) -> bool:
    return bool(value) and all("\u4e00" <= ch <= "\u9fff" for ch in value)


# Characters that do not belong to a Chinese given name (verbs, particles, pronouns).
_CN_NAME_STOP_CHARS = set(
    "是的了在和与或请我们你您他她它们这那有需要为将会可说到去来也都很还不没就又再把被让给"
    "负负责报价谢想问做用能对从向往已正才只如若因所以但并及其之乎者于上下中大小多少个件台套"
)

_KNOWN_PLACEHOLDER_PRIORITY = {"[PERSON]": 0, "[COMPANY]": 1, "[EMAIL]": 2, "[URL]": 3}


def _known_order(known: Iterable[Tuple[str, str]]) -> List[Tuple[str, str]]:
    """Longest first; ties broken deterministically, preferring [PERSON] over [EMAIL]."""
    return sorted(
        set(known),
        key=lambda kv: (-len(kv[0]), kv[0].casefold(), kv[0], _KNOWN_PLACEHOLDER_PRIORITY.get(kv[1], 9), kv[1]),
    )


# Horizontal whitespace, including no-break, narrow, thin and zero-width spaces.
_HS = r"[ \t\u00a0\u202f\u2009\u2007\u2008\u200a\u200b\u2060\u3000\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u00ad]"
_HS_CHARS = " \t\u00a0\u202f\u2009\u2007\u2008\u200a\u200b\u2060\u3000\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u00ad"
_H = _HS + r"*"
_MIDDLE_INITIAL_BETWEEN_RE = re.compile(
    # Each initial is one letter, optionally dotted, and not part of a word such as "or".
    r"\[PERSON\](?:" + _HS + r"+[^\W\d_]\.?(?!" + r"[^\W\d_]" + r")){1,4}" + _HS + r"*\[PERSON\]"
)
_NOT_A_LABELLED_NAME = {
    "unknown", "none", "n/a", "na", "anonymous", "customer", "buyer", "supplier", "sender",
}
_SIGNOFF_WORDS = {"best", "regards", "thanks", "thank", "cheers", "sincerely", "br"}
_PERSON_ANCHOR_RE = re.compile(r"\[(?:PERSON|EMAIL)\]")
_SURNAME_PARTICLES = {
    "van", "von", "de", "da", "di", "do", "del", "della", "der", "den", "dos", "das", "du",
    "la", "le", "ter", "ten", "zu", "zur", "vom", "bin", "ibn", "al", "af", "av", "y", "e",
}
_APOS = "'\u2019\u0060\u00b4\u02bc"
_SURNAME_WORD_RE = re.compile(
    r"(?:[^\W\d_][" + _APOS + r"])?[^\W\d_]+(?:[-" + _APOS + r"][^\W\d_]+)*|[" + _APOS + r"][^\W\d_]+"
)
_LABEL_WORDS_NOT_SURNAME = {
    "contact", "contacts", "sender", "from", "attn", "attention", "name", "buyer", "cc", "fao",
    "subject", "email", "phone", "tel", "company",
    "send", "sent", "give", "gave", "forward", "pass", "hand", "mail", "as",
    "let", "tell", "inform", "notify", "update", "kindly",
    "remind", "advise", "ping", "loop", "copy", "include", "add", "invite",
    "thanks", "thank", "email", "fax", "sms", "slack", "dingtalk", "teams", "skype", "telegram", "signal", "imessage",
    "line", "reach", "mention",
    "bring", "introduce", "assign", "text", "wechat", "whatsapp",
    "remove", "share", "help", "meet", "join", "forward", "bcc",
    "sales", "quality", "logistics", "production", "finance", "sourcing",
    "engineering", "technical", "purchasing", "procurement", "purchaser", "service", "support",
    "account", "operations", "manager", "engineer", "buyer",
    "warehouse", "shipping", "export", "import", "department", "control", "team", "office",
}
_SURNAME_BEFORE_RE = re.compile(
    r"(?<![\w\]])(?P<sur>[A-ZÀ-Þ][^\W\d_]*(?:['\u2019\-][^\W\d_]+)*)(?P<sep>,[ \t]*|[ \t]+|"
    + _HS + r"*[/" + r";|:\uff1a\u00b7]" + _HS + r"*|[ \t]*[\-\u2013\u2014][ \t]*)\[PERSON\]"
)
# "(Weiss) Anja": the surname in brackets written before the given name.
_SURNAME_BEFORE_WRAPPED_RE = re.compile(
    r"(?<![\w\]])[(\uff08\[]" + _HS + r"*(?P<sur>[A-ZÀ-Þ][^\W\d_]*(?:['\u2019\-][^\W\d_]+)*)" + _HS
    + r"*[)\uff09\]]" + _HS + r"*\[PERSON\]"
)
# "Weiss ([PERSON])", "Weiss（[PERSON]）": the surname written before the given name in brackets.
_SURNAME_BEFORE_PAREN_RE = re.compile(
    r"(?<![\w\]])(?P<sur>[^\W\d_][^\W\d_'\u2019\-]*(?:['\u2019\-][^\W\d_]+)*)" + _HS + r"*[(\uff08]" + _HS
    + r"*\[PERSON\]" + _HS + r"*[)\uff09]"
)
_NOT_SURNAME_EXTRA = {
    "from", "here", "there", "gmbh", "ltd", "inc", "co", "company", "llc", "kg", "ag", "bv",
    "will", "shall", "would", "may", "might", "must", "has", "have", "had", "was", "were",
    "said", "says", "asked", "wrote", "sent", "called", "left", "joined", "works", "is",
    "mentions", "mentioned", "emailed", "told", "met", "spoke", "talked",
    "dear", "hi", "hello", "hey", "thanks", "regards", "best", "attn", "attention", "contact",
    "colleague", "sender", "buyer", "name", "tel", "fax", "mobile", "phone", "email", "web",
    "fao", "cc", "attn.", "to", "by", "from:", "sincerely", "cheers", "ask", "call", "re",
    "fw", "fwd", "subject", "signature", "signed", "your", "our", "attn",
    # Contractions are not surnames: "I'm Sarah Connor" (surname-before rule).
    "herr", "herrn", "frau", "heer", "mevrouw", "monsieur", "madame", "mme", "mmes", "mlle", "mlles",
    "mademoiselle", "bonjour", "bonsoir", "merci", "sig", "sr", "sra",
    "i'm", "i\u2019m", "it's", "it\u2019s", "he's", "she's", "that's", "we're", "you're", "they're",
    "i've", "we've", "let's",
    # Ordinary words that follow a first name in running text, not surnames.
    "know", "replied", "replies", "reply", "yesterday", "nicht", "style", "styles", "also", "then",
    "just", "still", "already", "not", "only", "very", "too", "well", "about", "confirmed",
    "confirm", "confirms", "approved", "approves", "reviewed", "mentioned", "noted", "likes",
    "wants", "needs", "knows", "thinks", "prefers", "handles", "managed", "visited", "agreed",
    "suggested", "recommended", "forwarded", "answered", "responded", "helped", "checked",
    "ordered", "requested", "received", "ships", "shipped", "delivered", "quoted", "informed",
    "told", "asked", "did", "does", "done", "got", "gets", "went", "came", "comes", "goes",
    "as",
    "auch", "nicht", "heute", "morgen", "gestern", "schon", "noch", "und", "oder", "aber",
    "hat", "ist", "wird", "kann", "mir", "uns", "das", "die", "der", "ein", "eine",
}
# Lowercase words that are ordinary verbs; when one follows a lowercase word after the
# first name, that word is a verb too ("Anja weiss nicht", German "weiss" = "knows").
_LOWER_VERB_FOLLOWERS = {
    "nicht", "auch", "noch", "schon", "dass", "das", "es", "er", "sie", "wir", "ich", "ob",
    "not", "that", "it", "this", "nothing", "anything",
}


def _looks_like_surname(word: str, capitalized_required: bool) -> bool:
    w = word.strip("'\u2019-.")
    if len(w) < 2 and not w.startswith(("'", "\u2019")):
        return False
    low = w.casefold()
    if low in _NOT_SURNAME_WORDS or low in _NOT_SURNAME_EXTRA or low in _SURNAME_PARTICLES:
        return False
    if capitalized_required and not w[0].isupper():
        return False
    return True


_LOWER_AFTER_INITIAL_NOT_SURNAME = {
    "think", "hope", "believe", "guess", "suppose", "understand", "agree", "want", "need",
    "can", "am", "have", "will", "would", "shall", "see", "saw", "know", "mean", "assume",
    "suggest", "recommend", "confirm", "attach", "send", "sent", "write", "wrote", "look",
    "wonder", "thought", "wanted", "needed", "was", "had", "did", "do", "got", "get",
}


def _is_apostrophe_surname(word: str) -> bool:
    """"d'Arcy", "d\u2019Arcy", "O'Brien": a lowercase first letter followed by an apostrophe."""
    return bool(re.match(r"[^\W\d_][" + _APOS + r"][^\W\d_]", word))


_INITIAL_RE = re.compile(
    r"(?:[^\W\d_]\.(?=[^\W\d_]\.)"  # "J." in "J.R."
    r"|[^\W\d_]\.?(?![^\W\d_]|['\u2019\-][^\W\d_]))"
)


def _skip_hs(text: str, j: int) -> int:
    n = len(text)
    while j < n and text[j] in _HS_CHARS:
        j += 1
    return j


def _quoted_nickname_end(text: str, j: int) -> Optional[int]:
    """'[PERSON] "Jim" Novak': end of the quoted nickname plus following spaces, or None."""
    close = {'"': '"', "\u201c": "\u201d", "\u2018": "\u2019", "'": "'"}.get(text[j])
    if close is None:
        return None
    m = re.compile(re.escape(text[j]) + r"[^\W\d_]+" + re.escape(close)).match(text, j)
    if not m:
        return None
    k = _skip_hs(text, m.end())
    if k == m.end() or k >= len(text) or not text[k].isupper():
        return None
    w = _SURNAME_WORD_RE.match(text, k)
    if not w or not _looks_like_surname(w.group(0), capitalized_required=True):
        return None
    return k


def _surname_after(text: str, pos: int, anchor: str) -> Tuple[int, List[str]]:
    """Length of the surname phrase right after an anchor at pos, and its surname words."""
    n = len(text)
    i = pos
    sep_kind = None
    close_paren = None
    nickname = False
    # "[[PERSON]] Weiss": a bracket that closed around the replaced given name.
    if i < n and text[i] in "]\uff3d" and i + 1 < n:
        k = i + 1
        consumed_len, surnames = _surname_after(text, k, anchor)
        if consumed_len:
            return (k - pos) + consumed_len, surnames
    # Leftover apostrophe start: "[PERSON]'Brien".
    if i < n and text[i] in _APOS:
        m = _SURNAME_WORD_RE.match(text, i)
        if m and _looks_like_surname(m.group(0), capitalized_required=True):
            return m.end() - pos, [m.group(0)]
        return 0, []
    # Separator: spaces (incl. no-break/zero-width), ". " or "." , ", ", newline,
    # "(", "/", " - ", " \u2013 ", ";", "_".
    j = _skip_hs(text, i)
    spaced = j > i
    had_space_after_dot = False
    if j < n and text[j] == "\uff0e":
        text = text[:j] + "." + text[j + 1:]
    if j < n and text[j] == "." and not (j + 1 < n and text[j + 1] == "."):
        sep_kind = "dot"
        j += 1
        k = _skip_hs(text, j)
        had_space_after_dot = k > j
        j = k
    elif j < n and text[j] == ",":
        k = _skip_hs(text, j + 1)
        # "[PERSON], Weiss": only a capitalized word after the comma.
        if k < n and text[k].isupper():
            sep_kind = "comma"
            j = k
        else:
            return 0, []
    elif j < n and text[j] == "\n":
        k = j + 1
        while k < n and text[k] in _HS_CHARS:
            k += 1
        if k < n and text[k].isupper():
            sep_kind = "newline"
            j = k
        else:
            return 0, []
    elif j < n and text[j] in "(\uff08":
        # "[PERSON] (Weiss)", "[PERSON] (Jim) Novak"
        k = _skip_hs(text, j + 1)
        if k < n and (text[k].isalpha() or text[k] in "'\u2019"):
            sep_kind = "paren"
            close_paren = ")" if text[j] == "(" else "\uff09"
            j = k
        else:
            return 0, []
    elif (j < n and text[j] in "\"\u201c\u2018'" ) and sep_kind is None and _quoted_nickname_end(text, j) is not None:
        sep_kind = "space"
        j = _quoted_nickname_end(text, j)
        consumed_any = True
    elif j < n and text[j] in "[\uff3b<":
        close = {"[": "]", "\uff3b": "\uff3d", "<": ">"}[text[j]]
        k = _skip_hs(text, j + 1)
        w_ = _SURNAME_WORD_RE.match(text, k) if k < n else None
        if w_ and w_.group(0)[0].isupper() and _looks_like_surname(w_.group(0), capitalized_required=True):
            k2 = _skip_hs(text, w_.end())
            if k2 < n and text[k2] == close and w_.group(0).upper() not in {
                "PERSON", "COMPANY", "EMAIL", "URL", "PHONE", "ADDRESS", "SIGNATURE",
            }:
                sep_kind = "wrapped"
                close_paren = close
                j = k
            else:
                return 0, []
        else:
            return 0, []
    elif j < n and (text[j] in "/;|:\uff1a&\u00b7\u2013\u2014_" or (text[j] == "-" and spaced)):
        k = _skip_hs(text, j + 1)
        if k < n and text[k].isalpha() and (
            spaced or k > j + 1 or text[j] in "/_;|:\uff1a&\u00b7\u2013\u2014"
        ):
            # Capitalized only, so "and/or", "sales/support" style text is not touched.
            # "peter_novak": underscore with a lowercase surname.
            w_ = _SURNAME_WORD_RE.match(text, k)
            if text[k].isupper() or (text[j] == "_" and w_ is not None and w_.group(0).islower()
                                     and len(w_.group(0)) >= 3 and _looks_like_surname(w_.group(0), capitalized_required=False)):
                sep_kind = "punct"
                j = k
            else:
                return 0, []
        else:
            return 0, []
    elif spaced:
        sep_kind = "space"
    else:
        # "[PERSON]-Schmidt" is handled by the hyphen rule.
        return 0, []
    surnames: List[str] = []
    consumed_any = False
    initials = 0
    particles = 0
    if sep_kind == "paren":
        # A nickname in brackets: "[PERSON] (Jim) Novak" -> skip "(Jim)".
        m = _SURNAME_WORD_RE.match(text, j)
        if m:
            k = _skip_hs(text, m.end())
            if k < n and text[k] == close_paren:
                k2 = _skip_hs(text, k + 1)
                if k2 > k + 1 and k2 < n and text[k2].isupper() and _looks_like_surname(
                    (_SURNAME_WORD_RE.match(text, k2) or m).group(0), capitalized_required=True
                ) and _SURNAME_WORD_RE.match(text, k2):
                    j = k2
                    consumed_any = True
                    nickname = True
    if sep_kind in ("space", "dot", "comma", "newline") or consumed_any:
        # Middle initials, dotted or not: "J.", "J", "J. R.", "J R", "J.R.", "J.R", "J.Novak".
        while initials < 5:
            m = _INITIAL_RE.match(text, j)
            dotted_joined = None
            if m and m.end() < n and text[m.end()] in ".\uff0e" and len(m.group(0)) == 1:
                dotted_joined = m.end() + 1  # "J." matched as "J" because a letter follows the dot
            if not m:
                break
            if dotted_joined is not None:
                k = dotted_joined
                while k < n and (text[k] in _HS_CHARS or text[k] == "\n"):
                    k += 1
            else:
                k = _skip_hs(text, m.end())
                if k == m.end() and text[m.end() - 1] == "\n":
                    pass
                nl = k
                while nl < n and text[nl] == "\n":
                    nl += 1
                    while nl < n and text[nl] in _HS_CHARS:
                        nl += 1
                if nl > k and nl < n and (text[nl].isupper() or text[nl].isalpha()):
                    k = nl
            if dotted_joined is None and k == m.end() and not text[m.end() - 1] == ".":
                break  # undotted initial must be followed by whitespace
            if k >= n:
                break
            # Undotted "A" is the English article, and undotted "I" is the pronoun.
            if dotted_joined is None and not m.group(0).endswith(".") and m.group(0) in ("A", "I"):
                break
            # Only an initial if a surname (or particle or second initial) follows.
            nxt_initial = initials < 4 and _INITIAL_RE.match(text, k) is not None and (
                _skip_hs(text, _INITIAL_RE.match(text, k).end()) > _INITIAL_RE.match(text, k).end()
                or text[_INITIAL_RE.match(text, k).end() - 1] == "."
            )
            w = _SURNAME_WORD_RE.match(text, k)
            if not w and not nxt_initial:
                break
            if w and not nxt_initial:
                ww = w.group(0)
                # "Anja I think": the pronoun "I" is not a middle initial.
                if m.group(0) in ("I", "i") and not m.group(0).endswith(".") and ww.islower():
                    break
                if ww.islower() and ww in _LOWER_AFTER_INITIAL_NOT_SURNAME:
                    break
                if not (ww[0].isupper() or ww.islower() or _is_apostrophe_surname(ww)):
                    break
                if ww.casefold() in _SURNAME_PARTICLES:
                    pass
                elif not _looks_like_surname(ww, capitalized_required=False):
                    break
            initials += 1
            j = k
            consumed_any = True
    # Particles.
    while particles < 3:
        m = re.compile(r"[^\W\d_]+").match(text, j)
        if not m or m.group(0).casefold() not in _SURNAME_PARTICLES:
            break
        k = _skip_hs(text, m.end())
        if k >= n or not (text[k].isalpha()):
            break
        j = k
        particles += 1
    m = _SURNAME_WORD_RE.match(text, j)
    if not m:
        return 0, []
    word = m.group(0)
    if sep_kind in ("comma", "newline", "punct"):
        ok = _looks_like_surname(word, capitalized_required=not (sep_kind == "punct" and word.islower()))
    elif sep_kind == "wrapped":
        ok = _looks_like_surname(word, capitalized_required=True)
        if ok:
            k = _skip_hs(text, m.end())
            if not (k < n and text[k] == close_paren):
                ok = False
    elif sep_kind == "paren":
        ok = _looks_like_surname(word, capitalized_required=True)
        if ok and not nickname:
            k = _skip_hs(text, m.end())
            if not (k < n and text[k] == close_paren):
                ok = False
            else:
                # "[PERSON] (purchasing)" is a department, not a surname.
                if word.casefold() in _NOT_PERSON_WORDS or word.islower():
                    ok = False
    elif sep_kind == "dot":
        # "[PERSON].novak" or "[PERSON]. Novak"
        ok = _looks_like_surname(word, capitalized_required=False) and len(word) >= 2
        if ok and had_space_after_dot and word[0].isupper() and not consumed_any:
            # Sentence boundary: "[PERSON]. Peter Novak ..." starts a new full name.
            # Do not take its given name and leave the surname.
            k = _skip_hs(text, m.end())
            if k > m.end() and k < n and text[k].isupper():
                w2 = _SURNAME_WORD_RE.match(text, k)
                if w2 and w2.group(0)[0].isupper() and len(w2.group(0)) >= 2:
                    ok = False
            # Middle initial starting the next sentence? "[PERSON]. J Novak" is not a new name start.
    elif particles or consumed_any:
        ok = _looks_like_surname(word, capitalized_required=False) and (
            word[0].isupper() or word.islower() or _is_apostrophe_surname(word)
        )
    elif word[0].isupper():
        ok = _looks_like_surname(word, capitalized_required=True)
    elif _is_apostrophe_surname(word):
        ok = _looks_like_surname(word, capitalized_required=False)
    else:
        # Lowercase surname: only when the first name itself was written in lowercase
        # ("peter novak"), which we cannot see any more; accept lowercase words that are
        # not ordinary words.
        ok = word.islower() and len(word) >= 3 and _looks_like_surname(word, capitalized_required=False)
        if ok:
            k = _skip_hs(text, m.end())
            if k > m.end():
                w2 = re.compile(r"[^\W\d_]+").match(text, k)
                if w2 and w2.group(0).islower() and w2.group(0) in _LOWER_VERB_FOLLOWERS:
                    ok = False
    if not ok:
        return 0, []
    surnames.append(word.lstrip("'\u2019"))
    j = m.end()
    if sep_kind in ("paren", "wrapped") and not consumed_any:
        k = _skip_hs(text, j)
        j = k + 1  # include the closing bracket
    elif sep_kind == "paren" and consumed_any:
        pass
    return j - pos, surnames


# --- Additional identifier shapes (ee4b7ca review follow-up) ---
_INITIAL_SURNAME_RE = re.compile(
    r"\b((?:attn|attention|fao|contact|for\s+the\s+attention\s+of)\s*[:：.]?\s*)"
    r"(?:[^\W\d_]\.\s*){1,2}[^\W\d_][^\W\d_'\-]+",
    re.IGNORECASE,
)
_CN_SURNAME_TITLE_RE = re.compile(
    r"(?<![\u4e00-\u9fff])([\u4e00-\u9fff](?:工程师|经理|工|总))"
    r"(?=负责|明天|今天|后天|说|来|会|将|已|要|请|您好|你好|电话|回复|，|,|。|：|:|\s|$)"
)
_CN_NOT_SURNAME_TITLE = {"员工", "技工", "开工", "完工", "施工", "人工", "加工", "木工", "电工", "焊工",
                        "钳工", "总工", "民工", "劳工", "职工", "总总", "请经理", "请工程师", "请工", "请总",
                        "经理", "工程师"}
_CN_ROLE_PAREN_RE = re.compile(
    r"(?<![\u4e00-\u9fff])([\u4e00-\u9fff]{2,3})(?=[（(](?:采购|销售|业务|经理|工程师|负责人|技术|项目|外贸|跟单)[）)])"
)
_CN_NOT_PERSON_PAREN = {
    "铝板", "样品", "钢板", "铝材", "板材", "材料", "产品", "图纸", "报价", "订单", "零件", "配件",
    "模具", "样件", "样板", "铜板", "不锈钢", "铝型材", "型材", "管材", "塑料", "五金", "钣金",
    "铸件", "铝锭", "原料", "库存", "现货", "货物", "包装", "标签", "合同", "发票", "文件",
}
_CN_GENERIC_AFTER_CITY = {
    "工厂", "模具", "仓库", "交货", "啤酒", "公司", "厂家", "供应商", "客户", "市场", "展会",
    "分公司", "办事处", "门店", "车间", "物流", "港口", "海关", "机场", "地铁",
}
_CN_CITIES = (
    "北京|上海|天津|重庆|深圳|广州|苏州|宁波|东莞|佛山|无锡|杭州|南京|青岛|大连|厦门|成都|武汉|长沙|郑州|"
    "西安|合肥|济南|烟台|潍坊|常州|台州|温州|嘉兴|中山|珠海|昆山|江阴|张家港|太仓|沈阳|哈尔滨|长春|石家庄|"
    "太原|南昌|福州|南宁|昆明|贵阳|兰州|泉州|徐州|扬州|镇江|南通|泰州|盐城|湖州|金华|绍兴|惠州|江门|肇庆|"
    "淄博|临沂|洛阳|芜湖|保定|唐山|廊坊|沧州|邯郸|威海|济宁|德州|聊城|滨州|菏泽|泰安|枣庄|日照|东营|漳州|"
    "莆田|宁德|龙岩|三明|南平|株洲|湘潭|衡阳|岳阳|常德|柳州|桂林|绵阳|宜昌|襄阳|宝鸡|咸阳"
)
_CN_CITY_COMPANY_RE = re.compile(
    r"(?<![\u4e00-\u9fff])((?:" + _CN_CITIES + r")[\u4e00-\u9fff]{2,6}?)"
    r"(?=[ \t\u3000]*(?:需要|需|要|询价|求购|采购|想|希望|要求|咨询|订购|求))"
)
_SELF_INTRO_RE = re.compile(
    r"\b((?:I\s+am|I['’]m|This\s+is|this\s+is|My\s+name\s+is)\s+)"
    r"([A-Z][^\W\d_]+(?:\s+[A-Z][^\W\d_]+){1,2})(?=\s*(?:from|of|at|with|,|\.|!|$|\n|here))"
)
_NAME_HERE_RE = re.compile(
    r"(?<![\w])([A-Z][^\W\d_]+\s+[A-Z][^\W\d_]+)(\s+here\b)"
)
_GREETING_PHRASE_WORDS = {
    "good", "morning", "afternoon", "evening", "day", "night", "welcome", "greetings", "happy",
}
# Salutations in German and other languages: "Sehr geehrter Herr Müller,".
_SALUTATION_NAME_RE = re.compile(
    r"\b((?:(?:sehr\s+geehrte[r]?|liebe[r]?|hallo|guten\s+(?:tag|morgen|abend)|geachte|beste|"
    r"estimado|estimada|gentile|egregio|bonjour|cher|chère|caro|cara|dear)\s*,?\s+"
    r"(?:herrn?|herren|frau|heer|mevrouw|sr\.?|sra\.?|sig\.?|sig\.ra|monsieur|mme|madame)\.?\s+))"
    r"((?:(?!(?:und|and)\b)[A-ZÀ-Þ][^\W\d_]*(?:['\u2019\-][^\W\d_]+)*)(?:\s+(?:(?:van|von|de|da|di|del|der|den|la|le)\s+)?"
    r"(?!(?:und|and)\b)[A-ZÀ-Þ][^\W\d_]*(?:['\u2019\-][^\W\d_]+)*)?)"
    r"((?:\s+(?:und|and)\s+(?:(?:herrn?|frau)\s+)?"
    r"(?:(?:van|von|de|da|di|del|der|den|la|le)\s+)?"
    r"[A-ZÀ-Þa-zà-þ][^\W\d_]*(?:['\u2019\-][^\W\d_]+)*)?)",
    re.IGNORECASE,
)
# "Contact: Novak, Peter and Weiss, Anja": further "Last, First" pairs in the same list.
_LISTED_LAST_FIRST_RE = re.compile(
    r"((?:\[PERSON\](?:,\s*[A-ZÀ-Þ][^\W\d_]+)?|\[PERSON\],\s*\[PERSON\])\s*(?:,|and|or|oder|&|und|/|;)\s*)"
    r"([A-ZÀ-Þ][^\W\d_]+(?:['\u2019\-][^\W\d_]+)*),\s*([A-ZÀ-Þ][^\W\d_]+(?:['\u2019\-][^\W\d_]+)*)\b"
)
_EMAIL_PLACEHOLDER_DOMAIN_RE = re.compile(
    r"\[EMAIL\]\s*@\s*[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+"
)

# --- Names without a contact cue, and names with joined middle initials ---
# These are contextual heuristics shared by redaction and the residual check.
# They do not prove that every identifier has been removed.
_CTX_UP = "A-ZÀ-ÖØ-Þ"
_CTX_LO = "a-zß-öø-ÿ"
_CTX_L = _CTX_UP + _CTX_LO
_CTX_WORD = (
    rf"(?:[dD]['’ʼ])?(?:[{_CTX_UP}]['’ʼ\x60´][{_CTX_UP}][{_CTX_L}]+|[{_CTX_UP}][{_CTX_L}]+)(?:[-'’ʼ][{_CTX_L}]+)*"
)
_CTX_ATOM = rf"(?:{_CTX_WORD}|[{_CTX_UP}][.．]|[{_CTX_UP}](?![\w]))"
_CTX_PARTICLE = r"(?:van|von|de|da|di|del|della|der|den|la|le|du|dos)"
_CTX_CHAIN_RE = re.compile(
    rf"(?<![\w\[\]@./'’\-]){_CTX_ATOM}"
    rf"(?:(?:{_HS}+{_CTX_PARTICLE}(?={_HS})){{0,3}}{_HS}+{_CTX_ATOM}"
    rf"|(?<=[.．]){_CTX_ATOM})*"
)
_CTX_TOKEN_RE = re.compile(rf"{_CTX_WORD}|[{_CTX_UP}][.．]?|{_CTX_PARTICLE}")

_CTX_LEAD_WORDS = set("""
please thanks thank regards signed email e-mail mail also however then yesterday today tomorrow
as let tell inform notify kindly update remind advise ping loop copy include add invite
thanks thank email fax sms slack dingtalk teams skype telegram signal imessage line reach mention bring introduce assign text wechat whatsapp remove share help meet join forward bcc
yes no and but so if when after before now later meanwhile finally additionally otherwise
dear hi hello hey bonjour merci kindly note update ps re fw fwd attn attention contact
mr mrs ms miss dr monsieur madame mme mlle herr herrn frau
""".split())

_CTX_GENERIC = set("""
the a an this that these those our your their his her its my we they he she it i you who what
which everyone everybody someone somebody anyone anybody nobody each every all both some many
none other another same such here there team teams staff department departments office offices
sales support service services customer customers client clients supplier suppliers vendor vendors
buyer buyers manufacturer manufacturers factory factories plant plants company companies group
purchasing procurement purchase purchases purchasing-team engineering engineer engineers quality
control assurance inspection inspector inspectors production manufacturing logistics shipping
shipment shipments transport transportation delivery deliveries customs warehouse warehouses
finance financial accounting accounts account payable receivables management manager managers
director directors admin administration hr human resources technical technician technicians
maintenance operations operation marketing legal security reception headquarters headquarter
board committee partner partners contractor contractors carrier carriers forwarder forwarders
agent agents distributor distributors oem odms odm
steel stainless carbon aluminum aluminium alloy alloys brass copper iron titanium zinc plastic
plastics rubber metal metals sheet sheets plate plates material materials product products part
parts component components spare spares machine machines machinery equipment equipment-maker
heavy mechanical engineering construction vehicle vehicles truck trucks excavator excavators
injection molding moulding mould moulds mold molds casting cast forging machining cnc laser
cutting welding assembly assemblies tooling tool tools hardware hydraulic hydraulics pneumatic
electrical electronic electronics power motor motors engine engines pump pumps valve valves
bearing bearings gear gears transmission industrial industry industries precision standard
standards specification specifications spec specs drawing drawings design designs prototype
prototypes sample samples testing test tests certificate certification certificates inspection
order orders quotation quotations quote quotes invoice invoices payment payments contract
contracts agreement agreements price prices pricing cost costs discount tax taxes tariff tariffs
offer offers request requests inquiry inquiries enquiry rfq po project projects batch batches
stock inventory goods cargo freight container containers package packages packaging packing
document documents documentation report reports data information details detail system systems
software platform website email emails message messages letter letters form forms
new old good morning afternoon evening night welcome hello happy best kind warm many
first second third final next last previous current upcoming original revised updated
north northern south southern east eastern west western central united states state states
kingdom union european europe asia asian africa american america china chinese germany german
france french italy italian japan japanese korea korean india indian canada canadian mexico
brazil australia russia spain netherlands belgium switzerland austria poland turkey vietnam
thailand singapore malaysia indonesia taiwan hong kong uk usa us eu uae
new-york york london paris berlin tokyo beijing shanghai shenzhen guangzhou suzhou ningbo
monday tuesday wednesday thursday friday saturday sunday week weeks month months year years
january february march april may june july august september october november december
spring summer autumn winter holiday holidays christmas
type grade class model series category option version revision size color colour black white
red blue green yellow gray grey duplex high low medium large small quick express air sea
road rail ocean international national local global general public private government
bank banks insurance authority authorities ministry council agency court embassy
fedex dhl ups tnt maersk siemens bosch alibaba amazon
iso din astm ansi ce rohs reach cad pdf
client cliente clientèle directeur directrice direction équipe equipe équipe monsieur madame
kunde kundin kunden customer service-team
bonjour salut cordialement
one two three total net gross minimum maximum
""".split()) | _NOT_PERSON_WORDS | _GENERIC_GREETING_WORDS | _NOT_SURNAME_WORDS

_CTX_ACTION = (
    r"follow\s+up|call|contact|reply|respond|send|confirm|check|review|sign|visit|arrange|handle|"
    r"provide|quote|join|attend|reach|email|e-mail|write|get\s+back|take\s+care|be\s+in\s+touch|"
    r"assist|help|discuss|approve|update|inform|coordinate|prepare|return|come|meet|share|forward|"
    r"process|inspect|pay|pick\s+up|let\s+(?:you|us|me|them)\s+know|be\s+responsible|"
    r"be\s+in\s+charge|be\s+away|be\s+on\s+leave"
)
_CTX_PAST = (
    r"confirmed|approved|signed|replied|responded|wrote|written|called|sent|asked|said|agreed|"
    r"reviewed|requested|checked|forwarded|informed|answered|visited|joined|accepted|rejected|"
    r"declined|authorized|authorised|verified|submitted|ordered|paid|recommended|suggested|"
    r"mentioned|noted|acknowledged|contacted|emailed|notified|advised|clarified|promised|"
    r"cancelled|canceled|followed\s+up|left|returned"
)
_CTX_PRESENT = (
    r"confirms|approves|signs|replies|responds|writes|calls|sends|asks|says|agrees|reviews|"
    r"requests|checks|handles|recommends|suggests|needs|wants|prefers|knows|thinks|works|"
    r"will\s+follow\s+up"
)
_CTX_PRED_RE = re.compile(
    rf"(?:{_HS}*\((?:purchasing|procurement|sales|engineering|quality|buying|sourcing|purchase|service|support)\)"
    rf"|{_HS}+from{_HS}+\[COMPANY\])?"
    rf"[\"'”’)]?{_HS}+"
    rf"(?:(?:also|then|already|just|later|soon|personally|kindly|still|now|today|tomorrow|yesterday){_HS}+)*"
    rf"(?:"
    rf"(?:will|would|can|could|shall|should|may|might|must){_HS}+(?:not{_HS}+)?"
    rf"(?:(?:also|then|soon|later|directly|personally|still){_HS}+)?(?:{_CTX_ACTION})"
    rf"|(?:has|have|had){_HS}+(?:(?:not|already|also|just|now){_HS}+)?(?:{_CTX_PAST})"
    rf"|is{_HS}+(?:also{_HS}+)?(?:on{_HS}+(?:leave|vacation|holiday|business{_HS}+trip)|away|"
    rf"out{_HS}+of{_HS}+(?:the{_HS}+)?office|responsible|in{_HS}+charge|sick|unavailable)"
    rf"|(?:{_CTX_PAST})|(?:{_CTX_PRESENT})"
    rf")\b",
    re.IGNORECASE,
)

_CTX_SIGN_RE = re.compile(
    rf"(?<!\w)(?P<cue>(?i:best\s+regards|kind\s+regards|warm\s+regards|regards|best\s+wishes|"
    rf"many\s+thanks|thanks|thank\s+you|sincerely|cheers|signed(?:\s+by)?|cordialement))"
    rf"(?P<sep>{_HS}*[,:：]?{_HS}*)"
)
_CTX_OBJECT_RE = re.compile(
    rf"(?<!\w)(?i:email|e-mail|mail|notify|inform|let|met|meet|meeting\s+with|according\s+to|"
    rf"approved\s+by|signed\s+by|sent\s+by|reviewed\s+by|confirmed\s+by){_HS}+"
)
_CTX_SUBJECT_RE = re.compile(
    rf"{_HS}*(?:[-–—:|]){_HS}*(?i:quotation|quote|rfq|inquiry|enquiry|order|purchase\s+order|"
    rf"request|follow[- ]up|meeting)\b"
)

_CTX_FRENCH_RE = re.compile(
    rf"(?<![\w.．])(?P<title>M[.．]|MM[.．]|Mmes?\.?|Mlles?\.?|Monsieur|Madame|Mademoiselle)"
    rf"(?P<sep>{_HS}*)(?P<name>{_CTX_WORD}(?:{_HS}+(?:(?:de|du|des|la|le|van|von){_HS}+)?{_CTX_WORD}){{0,1}})"
    rf"(?![\w])"
)
_CTX_GERMAN_PAIR_RE = re.compile(
    rf"(?<!\w)(?P<title>(?:Herrn?|Frau|Monsieur|Madame|M[.．]|Mme){_HS}+(?:und|oder|and|et){_HS}+"
    rf"(?:Herrn?|Frau|Monsieur|Madame|M[.．]|Mme){_HS}+(?:(?:Dr|Prof)\.?{_HS}+)?)"
    rf"(?P<name>{_CTX_WORD}(?:{_HS}+{_CTX_WORD})?)(?![\w])"
)
_CTX_SECOND_TITLE_RE = re.compile(
    rf"(?<!\w)(?P<title>(?:Herrn?|Frau){_HS}+(?:(?:Dr|Prof)\.?{_HS}+)?)"
    rf"(?P<name>{_CTX_WORD})(?![\w])"
)

_CTX_LWORD = rf"(?:[dD]['’ʼ])?(?:[{_CTX_L}]['’ʼ\x60´][{_CTX_L}]{{2,}}|[{_CTX_L}]{{2,}})(?:[-'’ʼ][{_CTX_L}]+)*"
_CTX_CUED_INITIAL_RE = re.compile(
    r"(?<![\w\[])(?P<cue>(?i:" + _PERSON_CUE + r"|contacts|contact\s+name|name|buyer|from))"
    r"(?P<sep>\s*[:：]\s*|\.\s*:?\s*|[ \t]+[-–—][ \t]+|[ \t]+)"
    rf"(?P<name>(?P<first>{_CTX_LWORD})"
    rf"(?P<initials>(?:(?:{_HS}+|[,，]{_HS}*|\r?\n{_HS}*|[.．]{_HS}*|(?<=[.．]))"
    rf"[{_CTX_L}](?:[.．]|(?={_HS}|\r?\n))){{1,5}})"
    rf"(?:{_HS}+|\r?\n{_HS}*|(?<=[.．]))"
    rf"(?P<sur>(?:{_CTX_PARTICLE}{_HS}+){{0,3}}{_CTX_LWORD}))"
    r"(?![\w])"
)
_CTX_ATTACHED_RE = re.compile(rf"\[PERSON\](?P<name>{_CTX_WORD})(?![\w])")

_CTX_CN_SURNAMES = (
    "王李张刘陈杨黄赵吴周徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾肖田董袁潘于蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛闫段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向汤"
)
_CTX_CN_RE = re.compile(
    rf"(?<![\u4e00-\u9fff])(?P<name>[{_CTX_CN_SURNAMES}][\u4e00-\u9fff]{{1,2}}?)"
    r"(?=(?:明天|今天|后天|稍后|下午|上午|下周|已经|已|会|将)"
    r"(?:会|将|再)?(?:来电|回电|联系|回复|确认|跟进|打电话|拜访|发邮件))"
)
_CTX_CN_GENERIC = set("""
苏州 工厂 客户 我们 你们 他们 采购 仓库 上海 宁波 铝板 钢板 样品 产品 货物 物流 公司 厂家
供应商 工程师 经理 销售 财务 质检 车间 部门 团队 人员 同事 老板 领导 对方 双方 各方
金工 白班 高工 马达 钢材 石材 方向 方案 方式 方管 金钱 金额 黄金 黄铜 白色 高峰 高压
周末 周期 周一 周二 周三 周四 周五 周六 周日 夏天 夏季 龙门 龙头 田地 林业 木材
""".split())


_CTX_GENERIC |= set("""
operator operators driver drivers accountant accountants salesperson salespeople salesmen
salesman worker workers supervisor supervisors planner planners dispatcher dispatchers
mechanic mechanics welder welders buyer-team crew crews personnel colleague colleagues
representative representatives rep reps specialist specialists consultant consultants
crane cranes forklift forklifts vessel vessels ship ships boat boats bus buses train trains
trailer trailers loader loaders bulldozer bulldozers tractor tractors generator generators
compressor compressors robot robots sensor sensors controller controllers unit units
device devices tool toolset fixture fixtures housing housings bearing bearing
nothing everything anything something later earlier recently currently
merci bonjour directrice directeurs responsable responsables
""".split())


def _ctx_is_name_word(word: str) -> bool:
    w = re.sub(r"['’ʼ]s$", "", word)
    if len(w) < 2:
        return False
    letters = [c for c in w if c.isalpha()]
    if letters and all(c.isupper() for c in letters):
        return False
    if not (w[0].isupper() or _is_apostrophe_surname(w)):
        return False
    low = w.casefold()
    if low in _CTX_GENERIC or low in _NOT_SURNAME_EXTRA or low in _LABEL_WORDS_NOT_SURNAME:
        return False
    return True


def _ctx_trim_chain(text: str, start: int, end: int):
    """Return a plausible personal-name span from a chain of capitalized words."""
    chunk = text[start:end]
    tokens = list(_CTX_TOKEN_RE.finditer(chunk))
    if not tokens:
        return None
    while tokens and tokens[0].group(0).casefold().strip(".．") in _CTX_LEAD_WORDS:
        tokens.pop(0)
    if not tokens:
        return None
    # A possessive ends the name.
    possessive = False
    for i, t in enumerate(tokens):
        w = t.group(0)
        if re.search(r"['’ʼ]s$", w):
            tokens = tokens[:i + 1]
            possessive = True
            break
    words = [t.group(0) for t in tokens]
    if len(words) > 6:
        return None
    name_words = 0
    for i, w in enumerate(words):
        base = re.sub(r"['’ʼ]s$", "", w) if i == len(words) - 1 else w
        if w in {"van", "von", "de", "da", "di", "del", "della", "der", "den", "la", "le", "du", "dos"}:
            if i == 0 or i == len(words) - 1:
                return None
            continue
        if re.fullmatch(rf"[{_CTX_UP}][.．]?", w):
            if i == len(words) - 1:
                return None
            continue
        if not _ctx_is_name_word(base):
            return None
        name_words += 1
    if not name_words:
        return None
    s = start + tokens[0].start()
    last = tokens[-1]
    e = start + last.end()
    if possessive:
        e -= 2
    return s, e, name_words


def _ctx_surname(name: str) -> Optional[str]:
    parts = re.findall(_CTX_WORD, name)
    if not parts:
        return None
    return re.sub(r"['’ʼ]s$", "", parts[-1])


_CTX_COORDINATED_SALUTATION_RE = re.compile(
    rf"(?<!\w)(?P<prefix>(?i:sehr\s+geehrte[r]?|liebe[r]?|hallo|guten\s+(?:tag|morgen|abend)|dear|bonjour|cher|chère)"
    rf"{_HS}+(?:Herrn?|Frau|Monsieur|Madame|Mme|Mlle|M[.．]){_HS}+)"
    rf"(?P<first>{_CTX_WORD})(?P<middle>{_HS}+(?:und|oder|and|et){_HS}+"
    rf"(?:Herrn?|Frau|Monsieur|Madame|Mme|Mlle|M[.．]){_HS}+)(?P<second>{_CTX_WORD})(?![\w])"
)


_CTX_GIVEN_NAMES = set("""
alex alexander alexandra alice amy ana andrew anja anna anne brian carlos catherine chen
chloe chloé chris christopher claire daniel david diego edward elena emma eric erik
francois françois george giovanni giulia greta hans henry hiroshi jacques james jan jane
janis jean john jonas jose joseph josé juan julia karen kate kenji kevin klaus laura li
linda lisa luca luis luke marco maria marie mark marta martin mary matthew michael ming
nancy natalie nicole olivia pablo paul pedro peter pierre rachel rebecca richard robert
ruth sarah simon sophia sophie stephen steven susan thomas tom tomasz wei william
""".lower().split())
_CTX_OTHER_CASE_RE = re.compile(
    rf"(?<![\w\[\]@./'’\-])(?P<first>[{_CTX_L}]{{2,}}){_HS}+(?P<sur>[{_CTX_L}]{{2,}})(?![\w\]@])"
)
_CTX_INTRO_REVERSED_RE = re.compile(
    rf"(?i:\b(?:it's|it’s|it is|this is|i'm|i’m|i am)){_HS}+"
    rf"(?P<name>(?P<sur>{_CTX_WORD}),{_HS}*(?P<first>{_CTX_WORD}))(?={_HS}*(?:$|[.!?\n]))"
)


# Standalone full names: an entire field, line, or sentence containing only a name.
_STANDALONE_GIVEN_NAMES = _CTX_GIVEN_NAMES | set("""
may april june august joy hope faith lily daisy iris ivy jade amber pearl ruby

aaron abdul adam adrian agnes ahmed alan albert alberto alicia amanda amir andrea andreas
andrei angela angelica anita anthony antonio arthur ashley aubrey august austin barbara
beatrice benjamin bernard betty bill bob brandon brenda brian bruno carl carla carmen carol
caroline casey catherine charles charlotte cheryl christian christina christine cindy
claudia colin connor cynthia daisy damian danielle danny dean deborah denise dennis diana
dominic donald donna doris douglas dylan edgar edith edward eileen elena elias elizabeth
ella ellen emily emmanuel eric erica esther ethan eva evan evelyn fabio fatima felix
fernando fiona florence frances francis frank fred gabriel gabriella gary gemma geoffrey
gerald gina giorgio grace greg gregory hannah harold harry hassan heather hector helen
helena hugo ian ibrahim ilena ingrid irene isaac isabel isabella ivan jack jacob jacqueline
jake jamie jared jason javier jeff jeffrey jennifer jeremy jerry jessica jill jim jimmy
joan joanna joe joel johann johanna jonathan jordan jorge josef joshua joyce judith
julian julien julius justin karl katarina katherine kathleen katrina keith kelly kenneth
kim kyle lara larry laurent lawrence leah leo leon leonard lewis liam lillian lina
logan louis louise lucas lucy ludwig luigi lukas lydia madeline maggie malcolm manuel
marc marcel marcus margaret margot mario mark marlene martha martin mateo matteo max
maxim megan melissa mia michelle miguel mike milan mohamed mohammed monica muhammad
nadia naomi nathan neil nicholas nick nicola nigel nikolai nina noah nora norman
oliver omar oscar otto owen pamela patricia patrick paula pedro peggy peter philip
phillip rachel rafael ralph ramon randy raul raymond rebecca renata rene ricardo rita
robin roger roland roman ron ronald rosa rose ruby rudolf russell ryan sabine sally
samuel sandra sara scott sean sebastian serge sergei shane sharon shirley sienna silvia
sofia solomon sonia stanley stefan stella stephanie steve stuart sylvia tanya tara
teresa terry theo theodore timothy tina tobias todd tony tracy trevor tyler ulrich
ursula valerie vanessa vera veronica victor victoria vincent viola walter wayne wendy
will wilhelm wolfgang xavier yasmin yuki yusuf zachary zoe zara
""".split())

_STANDALONE_BUSINESS = set("""
lead time times period periods weight weights volume volumes quantity quantities
heat treatment treatments surface coating coatings powder powder-coating finishing
finish finishes plating polishing grinding milling turning drilling bending stamping
extrusion extrusions forming forming-process galvanized galvanizing anodized anodizing
urgent urgently commercial packing package packaging transfer transfers terms term
conditions condition warranty warranties guarantee guarantees certificate certificates
catalog catalogue catalogs catalogues brochure manual manuals guide guides instruction
instructions requirement requirements requirements-list item items units unit pieces
pcs bracket brackets bolt bolts nut nuts screw screws fastener fasteners fitting fittings
flange flanges pipe pipes tube tubes shaft shafts axle axles wheel wheels tire tires
tyre tyres track tracks blade blades bucket buckets crane cranes forklift forklifts
loader loaders bulldozer bulldozers tractor tractors trailer trailers vessel vessels
railway rail automotive automobile automobiles agricultural agriculture mining mineral
energy solar wind renewable battery batteries generator generators compressor compressors
automation automated automatic manual-tools robotics robot robots sensor sensors
controller controllers control-panel panel panels cable cables wire wires switch switches
circuit circuits equipment-parts works workshop workshops facility facilities
agricultural double single triple three four five six seven eight nine ten
acting phase pressure temperature tolerance tolerances dimension dimensions length width
height depth thickness diameter capacity capacity-rating rating ratings
made custom customized customised premium economy basic advanced professional
certified certified-product approved pending completed complete confirmed confirmed-order
available unavailable ready received received-order sent shipped shipped-order
follow follow-up up update updates status statuses progress progress-report
thank thanks regards sincerely cheers goodbye bye
please kindly need needs needed want wanted looking looking-for
bill lading freight-forwarding supply supplies chain chains trading trade trades
gold silver bronze bronze-alloy nickel cobalt chromium chrome manganese
hard hardened soft cold hot rolled rolled-steel flat round square rectangular
solid hollow seamless welded welded-steel perforated corrugated
inner outer internal external front rear left right top bottom upper lower
main auxiliary secondary primary additional extra optional optional-parts
replacement replacements repair repairs maintenance-parts overhaul
safety protective protection protection-equipment
medical food pharmaceutical textile textiles wood wooden timber glass ceramic
ceramics concrete cement chemical chemicals gas oil fuel
meeting meetings call calls visit visits appointment appointments schedule schedules
schedule-change change changes issue issues problem problems question questions
answer answers response responses feedback feedback-form
general-information overview summary summary-report attachment attachments attached
enclosed enclosure enclosures reference references ref
annual monthly weekly daily yearly quarterly
winter-sale spring-sale black-friday
john-deere deere caterpillar komatsu hitachi volvo doosan kubota
republic island islands federation emirates arabia arabia-saudi
san santa sao são los las el al abu new-zealand
factory-direct direct original-equipment
after before during within without with without
not no yes ok okay done
""".split())

_STANDALONE_PLACES = {
    p.strip() for p in """
american samoa; bouvet island; british virgin islands; burkina faso; cabo verde; cayman islands;
central african republic; christmas island; cook islands; costa rica; czech republic;
côte d'ivoire; dominican republic; el salvador; equatorial guinea; faroe islands;
french guiana; french polynesia; hong kong; new caledonia; new zealand; norfolk island;
north korea; north macedonia; papua new guinea; puerto rico; russian federation; san marino;
saudi arabia; sierra leone; slovak republic; solomon islands; south africa; south georgia;
south korea; south sudan; sri lanka; united arab emirates; united kingdom; united states;
western sahara; saint lucia; saint martin; saint barthélemy; saint helena; saint kitts;
saint vincent; sao tome; são tomé; timor-leste; viet nam; north america; south america;
latin america; middle east; southeast asia; south east asia; east asia; central asia;
western europe; eastern europe; northern europe; southern europe; new york; los angeles;
san francisco; san diego; san jose; são paulo; sao paulo; rio de janeiro; buenos aires;
mexico city; abu dhabi; tel aviv; kuala lumpur; ho chi minh; ho chi minh city; cape town;
johannesburg; new delhi; hong kong island; las vegas; washington dc; salt lake city;
kansas city; st louis; saint louis; santa clara; silicon valley; british columbia;
new south wales; western australia; south australia; north carolina; south carolina;
north dakota; south dakota; west virginia; new jersey; new mexico; new hampshire;
rhode island; district of columbia; lower saxony; north rhine-westphalia; baden-württemberg;
inner mongolia; hong kong sar; john deere; general electric; general motors; rolls royce;
rolls-royce; mercedes benz; mercedes-benz; land rover; alfa romeo; black friday;
new year; chinese new year; labor day; labour day; independence day
""".replace("\n", " ").split(";") if p.strip()
}

_STANDALONE_PARTICLES = {
    "van", "von", "de", "da", "di", "del", "della", "der", "den", "la", "le", "du", "dos",
    "das", "bin", "ibn", "al",
}
_STANDALONE_TOKEN_RE = re.compile(rf"[{_CTX_L}]+(?:[-'’ʼ\x60´][{_CTX_L}]+)*[.．]?")
_STANDALONE_COLOR_SURNAMES = {"black", "white", "red", "blue", "green", "yellow", "gray", "grey"}


def _standalone_trim(text: str, start: int, end: int) -> Tuple[int, int]:
    pairs = {'"': '"', "'": "'", "“": "”", "‘": "’", "«": "»", "[": "]", "(": ")",
             "（": "）", "【": "】", "<": ">", "「": "」"}
    while start < end:
        while start < end and text[start].isspace():
            start += 1
        while end > start and (text[end - 1].isspace() or text[end - 1] in ",;:!?，。；：！？、"):
            end -= 1
        if end > start and text[end - 1] in ".．":
            # Keep the dot only internally; a final suffix dot can be left outside.
            end -= 1
            continue
        if start < end and text[start] in "-–—*•·>":
            start += 1
            continue
        if end - start >= 2 and text[start] in pairs and text[end - 1] == pairs[text[start]]:
            start += 1
            end -= 1
            continue
        break
    return start, end


def _standalone_full_name(text: str, start: int, end: int) -> bool:
    s = text[start:end]
    if not s or len(s) > 120:
        return False
    normalized = " ".join(s.casefold().split())
    if normalized in _STANDALONE_PLACES:
        return False
    tokens = list(_STANDALONE_TOKEN_RE.finditer(s))
    if len(tokens) < 2 or len(tokens) > 6:
        return False
    if tokens[0].start() != 0 or tokens[-1].end() != len(s):
        return False
    for a, b in zip(tokens, tokens[1:]):
        gap = s[a.end():b.start()]
        if gap:
            if not all(c in _HS_CHARS for c in gap):
                return False
        elif not a.group(0).endswith((".", "．")):
            return False

    words = [t.group(0) for t in tokens]
    if words[-1].casefold() in {"jr", "sr", "ii", "iii"} and len(words) >= 3:
        words = words[:-1]

    core = []
    for i, w in enumerate(words):
        if w in _STANDALONE_PARTICLES:
            if i == 0 or i == len(words) - 1:
                return False
            continue
        core.append(w)
    if len(core) < 2 or len(core) > 4:
        return False

    letters_words = [w.rstrip(".．") for w in core]
    title = all(
        (w[0].isupper() and (len(w) == 1 or any(c.islower() for c in w)))
        or (len(w) > 2 and w[0] in "dD" and w[1] in "'’ʼ" and w[2].isupper())
        for w in letters_words
    )
    lower = all(w.islower() for w in letters_words)
    upper = all(w.isupper() for w in letters_words)
    if not (title or lower or upper):
        return False

    first = letters_words[0].casefold()
    known_first = first in _STANDALONE_GIVEN_NAMES
    if not known_first:
        # Unfamiliar given names are recognized only with another signal of a personal name:
        # a middle initial, a surname particle, or an apostrophe surname. This preserves
        # ordinary capitalized business headings such as "Business Hours".
        distinctive = any(
            len(w.rstrip(".．")) == 1 or w in _STANDALONE_PARTICLES
            or re.match(rf"[{_CTX_L}]['’ʼ\x60´][{_CTX_UP}]", w)
            for w in words
        )
        if not title or not distinctive:
            return False

    full_words = 0
    for i, w in enumerate(core):
        base = w.rstrip(".．")
        low = base.casefold()
        if len(base) == 1:
            if i == len(core) - 1:
                return False
            if i == 0 and not w.endswith((".", "．")):
                return False
            continue
        if w.endswith((".", "．")):
            return False
        full_words += 1
        if re.search(r"['’ʼ]s$", base):
            return False
        if i == 0 and known_first:
            # Some given names are also ordinary words (Will, May, Mark, Grace).
            continue
        if i > 0 and known_first and low in _STANDALONE_COLOR_SURNAMES:
            continue
        pieces = [low] + re.split(r"[-'’ʼ]", low)
        if any(
            p in _CTX_GENERIC or p in _STANDALONE_BUSINESS or p in _NOT_SURNAME_EXTRA
            or p in _LABEL_WORDS_NOT_SURNAME or p in _CTX_LEAD_WORDS
            for p in pieces
        ):
            return False
    if full_words < 1:
        return False
    # A single-letter first initial must be followed by a full surname.
    if full_words == 1 and not (len(letters_words[0]) == 1 and len(core) == 2):
        return False
    return True


_STANDALONE_ROLES = set("""
purchasing procurement purchase purchaser sales service support engineering engineer engineers
quality buying sourcing manager managers director directors representative rep
assistant coordinator supervisor specialist technician officer owner founder ceo cto
coo cfo president head lead chief executive general project account accounts
accountant finance logistics production operations technical buyer supplier agent
department team office contact person customer export import international regional
senior junior mr ms
""".split())


def _standalone_name_spans(text: str) -> List[Tuple[int, int]]:
    spans: List[Tuple[int, int]] = []

    def check(start: int, end: int) -> bool:
        s, e = _standalone_trim(text, start, end)
        if _standalone_full_name(text, s, e):
            spans.append((s, e))
            return True
        return False

    def segment(start: int, end: int) -> None:
        s, e = _standalone_trim(text, start, end)
        if s >= e or e - s > 400:
            return
        if check(s, e):
            return
        chunk = text[s:e]
        # "Novak, Peter": surname first.
        rev = re.fullmatch(rf"({_CTX_WORD})[,，]{_HS}*({_CTX_WORD})", chunk)
        if rev and rev.group(2).casefold() in _STANDALONE_GIVEN_NAMES:
            reversed_name = rev.group(2) + " " + rev.group(1)
            if _standalone_full_name(reversed_name, 0, len(reversed_name)):
                spans.append((s, e))
                return
        # A standalone name followed by its business role.
        role = re.fullmatch(
            rf"({_CTX_WORD}(?:{_HS}+[{_CTX_L}][{_CTX_L}'’ʼ\-.]*){{1,4}}?)"
            rf"(?:{_HS}*\((?P<paren>[^()\n]{{2,40}})\)|[,，]{_HS}*(?P<comma>.+))",
            chunk,
        )
        if role:
            role_text = (role.group("paren") or role.group("comma") or "").strip()
            role_words = re.findall(r"[A-Za-z]+", role_text.casefold())
            if role_words and any(w in _STANDALONE_ROLES for w in role_words) and all(
                w in _STANDALONE_ROLES or w in _CTX_GENERIC or w in _STANDALONE_BUSINESS
                for w in role_words
            ):
                if check(s + role.start(1), s + role.end(1)):
                    return

        # A standalone list of full names.
        seps = list(re.finditer(rf"{_HS}*(?:[,，;/&、]|{_HS}+(?:and|or){_HS}+){_HS}*", chunk))
        if not seps:
            return
        parts = []
        pos = s
        for sep in seps:
            parts.append((pos, s + sep.start()))
            pos = s + sep.end()
        parts.append((pos, e))
        cleaned = [_standalone_trim(text, a, b) for a, b in parts]
        if len(cleaned) >= 2:
            # Repeated surname-first pairs: "Novak, Peter, Weiss, Anja".
            if len(cleaned) >= 4 and len(cleaned) % 2 == 0 and all(
                sep.group(0).strip() in {",", "，"} for sep in seps
            ):
                reversed_pairs = []
                for k in range(0, len(cleaned), 2):
                    x, y = cleaned[k], cleaned[k + 1]
                    sur, first = text[x[0]:x[1]], text[y[0]:y[1]]
                    candidate = first + " " + sur
                    if (
                        re.fullmatch(_CTX_WORD, sur) and re.fullmatch(_CTX_WORD, first)
                        and first.casefold() in _STANDALONE_GIVEN_NAMES
                        and _standalone_full_name(candidate, 0, len(candidate))
                    ):
                        reversed_pairs.append((x[0], y[1]))
                    else:
                        break
                else:
                    spans.extend(reversed_pairs)
                    return
            spans.extend((a, b) for a, b in cleaned if _standalone_full_name(text, a, b))

    start = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        boundary = ch in "\r\n。！？"
        if ch in ".．!?" and (i + 1 == n or text[i + 1].isspace()):
            # Do not split after an initial: "Peter J. Novak", "P. Novak".
            initial = (
                ch in ".．" and i > 0 and text[i - 1].isalpha()
                and (i == 1 or not text[i - 2].isalpha())
            )
            if not initial:
                boundary = True
        if boundary:
            segment(start, i)
            start = i + 1
        i += 1
    segment(start, n)
    return spans


def _contextual_name_spans(text: str, include_cued: bool = True, cued_only: bool = False) -> List[Tuple[int, int]]:
    """Spans of likely personal names. Shared by redaction and residual scanning."""
    spans: List[Tuple[int, int]] = []

    def add(s: int, e: int) -> None:
        if e > s:
            spans.append((s, e))

    if include_cued:
        for m in _CTX_CUED_INITIAL_RE.finditer(text):
            first, sur, initials = m.group("first"), m.group("sur"), m.group("initials")
            sur_last = sur.split()[-1]
            if first.casefold() in _CTX_GENERIC or first.casefold() in _CTX_LEAD_WORDS:
                continue
            if sur_last.casefold() in _CTX_GENERIC or sur_last.casefold() in _NOT_SURNAME_EXTRA:
                continue
            if sur_last.casefold() in _LOWER_AFTER_INITIAL_NOT_SURNAME:
                continue
            dotted = "." in initials or "．" in initials
            if not dotted:
                letters = [c for c in initials if c.isalpha()]
                # Only extend the existing rules for undotted initials when I or A is an initial.
                if not any(c in ("I", "A") for c in letters):
                    continue
                if not sur_last[0].isupper():
                    continue
                tail = text[m.end():]
                if not (re.match(r"\s*(?:$|[.,;:!?，。；：！？)\]])", tail) or _CTX_PRED_RE.match(tail)
                        or re.match(rf"{_HS}+(?:about|regarding|for|from|at|on|before|after)\b", tail)):
                    continue
            if sur_last.islower() and first[0].isupper() and not dotted:
                continue
            # Consistent capitalization: title case, all caps, or all lowercase.
            if first.islower() and not sur_last.islower():
                continue
            if first.isupper() and len(first) > 1 and not sur_last.isupper():
                continue
            add(m.start("name"), m.end("name"))

    if cued_only:
        return sorted(set(spans))

    for m in _CTX_ATTACHED_RE.finditer(text):
        if _ctx_is_name_word(m.group("name")):
            add(m.start(), m.end())

    for pattern in (_CTX_FRENCH_RE, _CTX_GERMAN_PAIR_RE, _CTX_SECOND_TITLE_RE):
        for m in pattern.finditer(text):
            title = m.group("title")
            if pattern is _CTX_FRENCH_RE:
                if not m.group("sep") and not title.endswith((".", "．")):
                    continue
                before = text[:m.start()]
                # Measurements such as "5 M. Duplex ..." are not French salutations.
                if re.search(r"\d[\d.,]*\s*$", before):
                    continue
                if title in ("M.", "M．", "MM.", "MM．"):
                    french_greeting = re.search(
                        r"(?i)(?:bonjour|bonsoir|salut|merci|cher|chère|chers|cordialement|"
                        r"contactez|contacter|avec|pour|chez|à|et)\s*$", before
                    )
                    # Outside a French greeting, still accept "M. Dupont" but not a
                    # measurement or a generic capitalized business term.
                    if not french_greeting and re.search(r"(?i)\b(?:mm|cm|km|m|meters?|metres?|length|width|height)\s*$", before):
                        continue
            if pattern is _CTX_SECOND_TITLE_RE:
                before = text[:m.start()]
                # Only the second person in "Herr Müller und Frau Schmidt".
                if not re.search(r"(?:\[PERSON\]|[A-ZÀ-ÖØ-Þ][\w'’-]+)\s+(?:und|oder|and)\s+$", before):
                    continue
                if not re.search(r"(?i)(?:herrn?|frau)\b", before):
                    continue
            name = m.group("name")
            toks = list(_CTX_TOKEN_RE.finditer(name))
            kept = []
            for t in toks:
                w = t.group(0)
                if w in {"de", "du", "des", "la", "le", "van", "von"}:
                    kept.append(t)
                    continue
                base = re.sub(r"['’ʼ]s$", "", w)
                if not _ctx_is_name_word(base):
                    break
                kept.append(t)
                if base != w:
                    break
            while kept and kept[-1].group(0) in {"de", "du", "des", "la", "le", "van", "von"}:
                kept.pop()
            if not kept:
                continue
            end = kept[-1].end()
            if re.search(r"['’ʼ]s$", kept[-1].group(0)):
                end -= 2
            add(m.start("name"), m.start("name") + end)

    for m in _CTX_CHAIN_RE.finditer(text):
        trimmed = _ctx_trim_chain(text, m.start(), m.end())
        if not trimmed:
            continue
        s, e, count = trimmed
        possessive = re.match(r"['’ʼ]s\b", text[e:])
        before = text[:s]
        if possessive:
            after = text[e + possessive.end():]
            if re.match(
                rf"{_HS}+(?:team|office|colleagues?|assistant|manager|department|company|email|"
                r"phone|number|request|approval|signature|reply|message|staff|order|quote|quotation)\b",
                after, re.IGNORECASE,
            ):
                if not re.search(r"(?i)\b(?:the|our|your|their|this|that)\s+$", before):
                    add(s, e)
            continue

        pred = _CTX_PRED_RE.match(text, e)
        if pred:
            # "The Supplier confirmed", "our local ..." : determiners indicate a role or thing.
            if count == 1:
                if re.search(
                    r"(?i)\b(?:the|our|your|their|his|her|its|my|this|that|these|those|a|an|"
                    r"each|every|local|whole|entire|in|from|at|to|of)\s+$", before
                ):
                    continue
                # A single capitalized word after a redacted placeholder may be a department.
            add(s, e)
            # Coordinated subjects: "Novak and Weiss confirmed it."
            # or "Peter Novak, Sarah Connor and Jan Berg will call."
            cursor = s
            for _ in range(5):
                prefix = text[:cursor]
                sep = re.search(rf"(?:{_HS}*,{_HS}*(?:(?:and|or){_HS}+)?|{_HS}+(?:and|or|&){_HS}+)$", prefix)
                if not sep:
                    break
                previous = None
                for pm in _CTX_CHAIN_RE.finditer(text, max(0, sep.start() - 120), sep.start()):
                    if pm.end() == sep.start():
                        previous = pm
                if previous is None:
                    break
                pt = _ctx_trim_chain(text, previous.start(), previous.end())
                if not pt:
                    break
                ps, pe, pc = pt
                # Do not treat a comma-separated single word as a person unless both are single names.
                if "," in sep.group(0) and pc < 2:
                    break
                if pc != count and pc < 2:
                    break
                add(ps, pe)
                cursor = ps
            continue

        if count == 1 and re.search(r"(?i)\blet\s+$", before) and re.match(rf"{_HS}+know\b", text[e:]):
            add(s, e)
            continue

        if count >= 2:
            # "Peter Novak from [COMPANY]." at the end of a sentence.
            if re.match(rf"{_HS}+from{_HS}+\[COMPANY\]{_HS}*(?:$|[.,;!?\n])", text[e:]):
                add(s, e)
                continue
            # Subject line: "Sarah Connor - quotation".
            if (not before.strip() or re.search(r"(?:^|\n)\s*$", before)) and _CTX_SUBJECT_RE.match(text, e):
                add(s, e)
                continue
            # Object of a verb that takes a person: "Email Peter Novak".
            obj = None
            for om in _CTX_OBJECT_RE.finditer(text, max(0, s - 30), s):
                if om.end() == s:
                    obj = om
            if obj is not None:
                cue = obj.group(0).strip().casefold()
                tail = text[e:]
                if cue == "let":
                    if re.match(rf"{_HS}+know\b", tail):
                        add(s, e)
                elif re.match(r"\s*(?:$|[.,;:!?)\n])", tail) or re.match(
                    rf"{_HS}+(?:about|regarding|for|at|on|before|after|tomorrow|today|yesterday|directly|please)\b", tail
                ):
                    add(s, e)

    for m in _CTX_SIGN_RE.finditer(text):
        if not m.group("sep"):
            continue
        chain = _CTX_CHAIN_RE.match(text, m.end())
        if not chain:
            continue
        trimmed = _ctx_trim_chain(text, chain.start(), chain.end())
        if not trimmed:
            continue
        s, e, count = trimmed
        if s != m.end():
            continue
        tail = text[e:]
        if not (re.match(r"\s*(?:$|[.!?;,\n])", tail) or _CTX_PRED_RE.match(tail)):
            continue
        cue = m.group("cue").casefold()
        # A single word is accepted only after an explicit signature cue.
        if count >= 2 or cue.startswith("signed") or "regards" in cue:
            add(s, e)

    # Lowercase or uppercase full names are ambiguous; require a common given name
    # and a following personal action.
    for m in _CTX_OTHER_CASE_RE.finditer(text):
        first, sur = m.group("first"), m.group("sur")
        if first.casefold() not in _CTX_GIVEN_NAMES:
            continue
        if not ((first.islower() and sur.islower()) or (first.isupper() and sur.isupper())):
            continue
        if sur.casefold() in _CTX_GENERIC or sur.casefold() in _NOT_SURNAME_EXTRA:
            continue
        if sur.casefold() in _LOWER_AFTER_INITIAL_NOT_SURNAME or sur.casefold() in {
            "ist", "und", "der", "die", "das", "nicht", "has", "have", "said", "sent",
            "will", "would", "can", "could", "was", "were", "are", "is", "the",
        }:
            continue
        tail = text[m.end():]
        if _CTX_PRED_RE.match(tail) or re.match(r"\s+(?i:ist\s+im\s+urlaub)\b", tail):
            add(m.start(), m.end())

    # "It's Novak, Peter."
    for m in _CTX_INTRO_REVERSED_RE.finditer(text):
        if _ctx_is_name_word(m.group("sur")) and _ctx_is_name_word(m.group("first")) \
                and m.group("first").casefold() in _CTX_GIVEN_NAMES:
            add(m.start("name"), m.end("name"))

    spans.extend(_standalone_name_spans(text))

    for m in _CTX_CN_RE.finditer(text):
        name = m.group("name")
        if name in _CTX_CN_GENERIC or name in _CN_NOT_PERSON_PAREN:
            continue
        if re.fullmatch(_CN_CITIES, name) or any(name.startswith(c) for c in _CN_CITIES.split("|")):
            continue
        if name in {"高工", "总工", "技工"} or name.endswith(("工", "工程师", "经理")):
            continue
        if any(ch in name for ch in "厂库货品板料件司"):
            continue
        add(m.start("name"), m.end("name"))

    # Merge overlapping spans.
    merged: List[Tuple[int, int]] = []
    for s, e in sorted(set(spans)):
        if merged and s < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(e, merged[-1][1]))
        else:
            merged.append((s, e))
    return merged


def _cn_company_is_generic(g: str) -> bool:
    """"苏州工厂", "我们的工厂": a city or generic word plus "工厂" is not a company name."""
    if not g.endswith("工厂"):
        return False
    stem = g[:-2]
    return bool(
        stem in _CN_GENERIC_AFTER_CITY
        or re.fullmatch(r"(?:" + _CN_CITIES + r")?", stem)
        or stem in ("我们的", "你们的", "这个", "那个", "该", "本", "新", "老", "附近的", "当地", "一家", "贵", "我", "你")
    )


_CN_GENERIC_INDUSTRY_TERMS = (
    "重型机械", "重型设备", "机械设备", "工程设备", "工程机械", "交通运输设备",
    "运输设备", "精密机械", "数控设备", "注塑设备", "农业机械", "工业设备",
    "自动化设备", "液压设备", "电气设备",
)
_CN_GENERIC_INDUSTRY_PREFIXES = (
    "", "我们是", "我来自", "来自", "这里是", "我们需要", "需要", "我们采购", "采购", "我们生产", "生产", "我们提供",
    "提供", "寻找", "我们寻找", "供应", "我们供应", "购买", "需要购买",
)
_CN_GENERIC_INDUSTRY_PHRASES = {
    prefix + term
    for prefix in _CN_GENERIC_INDUSTRY_PREFIXES
    for term in _CN_GENERIC_INDUSTRY_TERMS
}
_CN_GENERIC_INDUSTRY_NOUNS = set(_CN_GENERIC_INDUSTRY_TERMS) | {
    "工程车", "重型车", "特种车", "商用车", "专用车", "矿用设备", "矿山机械",
    "起重设备", "起重机械", "挖掘机", "装载机", "推土机", "叉车", "吊车",
    "数控机床", "机床", "精密零件", "机械零件", "工业零件", "备件", "配件",
    "钣金", "钣金件", "钣金加工", "注塑", "注塑件", "注塑加工", "机加工",
    "数控加工", "精密加工", "铸件", "锻件", "冲压件", "模具", "五金", "五金件",
    "液压件", "传动件", "自动化", "机械", "设备", "器材", "材料",
}
_CN_GENERIC_LEAD_PREFIXES = (
    "我们需要", "我们采购", "我们生产", "我们提供", "我们寻找", "我们供应", "我们购买",
    "我们想要", "我们想买", "我们咨询", "我们询问", "我们了解", "我们是", "我来自",
    "需要购买", "需要采购", "想要采购", "想要购买", "请问一下", "请教一下",
    "请问", "想问", "咨询", "询问", "了解", "需要", "想要", "希望", "采购", "购买",
    "求购", "寻找", "供应", "提供", "生产", "制造", "加工", "定制", "来自", "这里是",
    "我们", "你们", "他们", "们", "关于", "针对", "对于", "包括", "涉及", "主要", "以及",
    "还有", "或者", "和", "与", "及", "跟",
)
_CN_CONJ_SPLIT_RE = re.compile(r"(?:以及|还有|或者|[和与及跟或、])")


def _cn_company_tail_is_generic(value: str) -> bool:
    """Return True when a _CN_COMPANY_TAIL_RE match is only generic industry phrasing."""
    if value in _CN_GENERIC_INDUSTRY_PHRASES:
        return True
    rest = value
    changed = True
    while changed:
        changed = False
        for prefix in _CN_GENERIC_LEAD_PREFIXES:
            if rest.startswith(prefix) and len(rest) > len(prefix):
                rest = rest[len(prefix):]
                changed = True
                break
    parts = [p for p in _CN_CONJ_SPLIT_RE.split(rest) if p]
    return bool(parts) and all(p in _CN_GENERIC_INDUSTRY_NOUNS for p in parts)


class Redactor:
    """Replace identifiers in text with the placeholders from the RFQ labeling spec."""

    def __init__(self) -> None:
        self.known: List[Tuple[str, str]] = []  # (literal, placeholder)
        self.counts: Dict[str, int] = {}

    def add_known(self, value: Any, placeholder: str) -> None:
        if not isinstance(value, str):
            return
        value = value.strip()
        if not value or value in PLACEHOLDERS:
            return
        if len(value) < 2 and not (placeholder in ("[PERSON]", "[EMAIL]") and _is_cjk(value)):
            return
        if "@" in value and placeholder == "[EMAIL]":
            self.known.append((value, "[EMAIL]"))
            self._add_domain(value)
        m = re.match(r'^"?([^"<]+?)"?\s*<([^>]+)>$', value)
        if m:
            name = m.group(1).strip()
            self.known.append((m.group(2).strip(), "[EMAIL]"))
            self._add_domain(m.group(2).strip())
            if len(name) >= 2 or _is_cjk(name):
                self.known.append((name, "[PERSON]"))
                for part in name.split():
                    if len(part) >= 3 and part[0].isupper():
                        self.known.append((part, "[PERSON]"))
            return
        if "@" in value:
            return
        # InquiryOS stores the sender as given. A sender without "<...>" or "@" is a name
        # ("Anja"), not an email address: register it as a person so it is replaced by
        # [PERSON] and the adjacent-surname rules apply.
        if placeholder == "[EMAIL]":
            placeholder = "[PERSON]"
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
                first = short.split()[0].strip(" ,.")
                # "Nordwind Maschinenbau" -> "Nordwind", only when distinctive enough.
                if len(first) >= 5 and first != short and first[0].isupper() and first.lower() not in _KNOWN_COMPANY_GENERIC:
                    self.known.append((first, "[COMPANY]"))
        if placeholder == "[URL]":
            self._add_domain(value)

    def _add_domain(self, value: str) -> None:
        domain = value.strip().lower()
        domain = re.sub(r"^(?:https?://)?(?:www\.)?", "", domain).split("/")[0]
        if "@" in domain:
                domain = domain.split('@', 1)[1].strip(' <>"')
        labels = [x for x in domain.split(".") if x]
        if len(labels) >= 2:
            self.known.append((".".join(labels), "[URL]"))
            stem = ".".join(labels[:-1])
            # "nordwind-maschinenbau.de" -> "nordwind-maschinenbau"
            if len(stem) >= 5 and ("-" in stem or len(stem) >= 8) and stem not in _KNOWN_STOPWORDS_EARLY:
                self.known.append((stem, "[URL]"))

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
            if _IP_RE.fullmatch(s.strip()):
                return s
            before = text[max(0, m.start() - 16): m.start()]
            if _NON_PHONE_BEFORE_RE.search(before):
                return s
            self._count("[PHONE]")
            return "[PHONE]"

        def local(m: "re.Match[str]") -> str:
            s = m.group(0)
            if _digit_count(s) < 9 or _digit_count(s) > 15:
                return s
            before = text[max(0, m.start() - 16): m.start()]
            if _NON_PHONE_BEFORE_RE.search(before):
                return s
            self._count("[PHONE]")
            return "[PHONE]"

        text = self._sub(_LABELED_PHONE_RE, text, "[PHONE]")
        text = self._sub(_INTL_PHONE_RE, text, "[PHONE]")
        text = self._sub(_CN_MOBILE_RE, text, "[PHONE]")
        text = _GROUPED_PHONE_RE.sub(grouped, text)
        return _LOCAL_PHONE_RE.sub(local, text)

    def _signatures(self, text: str) -> str:
        lines = text.split("\n")
        for i, line in enumerate(lines):
            if not any(l.strip() for l in lines[i + 1:]):
                continue
            # A sign-off on its own line, or at the end of a line ("... earlier mail. Best,").
            if _SIGNOFF_RE.match(line) or _SIGNOFF_TAIL_RE.search(line):
                self._count("[SIGNATURE]")
                return "\n".join(lines[: i + 1] + ["[SIGNATURE]"])
        return text

    def _inline_signature(self, text: str) -> str:
        """Sign-off and name on the same line: "Please quote. Best, Sarah Connor, Cyberdyne Systems"."""
        def repl(m: "re.Match[str]") -> str:
            rest = m.group(2).strip()
            if rest.startswith("[SIGNATURE]"):
                return m.group(0)
            words = rest.replace(",", " ").split()
            # Only treat it as a signature when what follows looks like a name or placeholder,
            # not a sentence ("Best, please quote 10 pcs").
            if not words or len(words) > 8:
                return m.group(0)
            first = words[0]
            if not (first.startswith("[") or first[0].isupper()):
                return m.group(0)
            if first.lower().strip(",.") in _NOT_PERSON_WORDS:
                return m.group(0)
            if first.lower().strip(",.") in _SIGNOFF_WORDS and len(words) == 1:
                return m.group(0)
            trail = ""
            core = rest
            if core[-1:] in ".．!！":
                trail = core[-1]
                core = core[:-1].rstrip()
            name_words = core.replace(",", " ").split()
            # A lone person name after a sign-off is still a person, not a signature block.
            if (
                1 <= len(name_words) <= 2
                and all(w[:1].isupper() or w.startswith("[") for w in name_words)
                and not any(
                    w.casefold().strip(",.") in {
                        "ltd", "inc", "gmbh", "llc", "corp", "company", "co", "limited",
                    }
                    for w in name_words
                )
            ):
                self._count("[PERSON]")
                return m.group(1) + "[PERSON]" + trail
            # "Thanks, Novak and Qelvin." is two people, not a signature block.
            if (
                len(name_words) == 3
                and name_words[1].casefold() == "and"
                and all(w[:1].isupper() or w.startswith("[") for w in (name_words[0], name_words[2]))
            ):
                self._count("[PERSON]")
                self._count("[PERSON]")
                return m.group(1) + "[PERSON] and [PERSON]" + trail
            self._count("[SIGNATURE]")
            return m.group(1) + "[SIGNATURE]"

        return _INLINE_SIGNOFF_RE.sub(repl, text)

    def _known(self, text: str) -> str:
        for literal, placeholder in _known_order(self.known):
            if placeholder == "[PERSON]" and len(literal) == 1 and _is_cjk(literal):
                text = self._known_cjk_surname(text, literal)
                continue
            # Person names also match spelling variants such as Weiß for Weiss.
            pat = _fold_pattern(literal) if placeholder == "[PERSON]" else re.escape(literal)
            # Do not match inside an existing placeholder such as [PERSON].
            if literal[0].isascii() and literal[0].isalnum():
                if placeholder == "[PERSON]":
                    # "[Anja Weiss]": a known name in square brackets is still the name.
                    pat = r"(?<!\w)" + pat
                else:
                    pat = r"(?<![\w\[])" + pat
            if literal[-1].isascii() and literal[-1].isalnum():
                if placeholder == "[PERSON]":
                    # "peter_novak": an underscore followed by a lowercase surname does not end the name.
                    # "]" may close a bracketed known name ("[Anja]").
                    pat = pat + r"(?![^\W_]|\d|_(?![a-z]))"
                else:
                    pat = pat + r"(?![\w\]])"
            if placeholder == "[COMPANY]":
                # "Nordwind-Maschinenbau" for the known company "Nordwind Maschinenbau".
                pat = pat.replace(r"\ ", r"[\s\-]+").replace(" ", r"[\s\-]+")
            text, n = re.subn(pat, placeholder, text, flags=re.IGNORECASE)
            self._count(placeholder, n)
        return self._company_continuations(text)

    def _known_cjk_surname(self, text: str, surname: str) -> str:
        """A stored sender that is only a surname ("王"): replace "王强", "王工", "王 强"."""
        titles = ("工程师", "经理", "先生", "女士", "工", "总")
        out: List[str] = []
        pos = 0
        while True:
            i = text.find(surname, pos)
            if i < 0:
                break
            j = i + len(surname)
            end_i = j
            if j < len(text) and text[j] in " \u3000":
                # "王 强": a single given-name character after the space, then a boundary.
                k = j + 1
                if k < len(text) and _is_cjk(text[k]) and text[k] not in _CN_NAME_STOP_CHARS \
                        and not (k + 1 < len(text) and _is_cjk(text[k + 1])):
                    end_i = k + 1
            else:
                rest = text[j:j + 5]
                titled = False
                for k in (0, 1):
                    for t in titles:
                        if rest[k:].startswith(t) and all(_is_cjk(c) for c in rest[:k]):
                            end_i = j + k + len(t)
                            titled = True
                            break
                    if titled:
                        break
                if not titled:
                    given = ""
                    for c in rest[:2]:
                        if not _is_cjk(c):
                            break
                        given += c
                    while given and given[-1] in _CN_NAME_STOP_CHARS:
                        given = given[:-1]
                    end_i = j + len(given)
            out.append(text[pos:i])
            out.append("[PERSON]")
            self._count("[PERSON]")
            pos = end_i
        out.append(text[pos:])
        return "".join(out)

    def _company_continuations(self, text: str) -> str:
        """"[COMPANY]-Maschinenbau": a hyphenated continuation that is part of a known company."""
        words = set()
        for literal, placeholder in self.known:
            if placeholder == "[COMPANY]":
                for w in re.split(r"[\s\-]+", literal):
                    if len(w) >= 3:
                        words.add(_fold(w))
        if not words:
            return text

        def repl(m: "re.Match[str]") -> str:
            if _fold(m.group(1)) in words:
                self._count("[COMPANY]")
                return "[COMPANY]"
            return m.group(0)

        return re.sub(r"\[COMPANY\][-\s]([^\W\d_][^\W\d_\-]*)", repl, text)

    def _cn_company(self, m: "re.Match[str]") -> str:
        # "苏州工厂", "我们的工厂": a city or generic word plus "工厂" is not a company name.
        g = m.group(0)
        if _cn_company_is_generic(g):
            return g
        self._count("[COMPANY]")
        return "[COMPANY]"

    def _city_postcode(self, m: "re.Match[str]") -> str:
        first = m.group(0).split()[0].strip(",").lower()
        if first in _NOT_CITY_WORDS:
            return m.group(0)
        self._count("[ADDRESS]")
        return "[ADDRESS]"

    def _adjacent_surnames(self, text: str) -> str:
        """After a known first name became [PERSON], also remove the surname next to it.

        Handles "[PERSON] Weiss", "[PERSON]'Brien" (from "Anja O'Brien"), "[PERSON]. Novak"
        (from "Peter J. Novak"), "[PERSON].novak", particles ("[PERSON] van der Berg"),
        lowercase surnames ("[PERSON] weiss"), a surname on the next line or after a comma,
        a surname before the first name ("Weiss, [PERSON]"), and the same surname later.
        Also applies after [EMAIL] when a stored sender name was replaced by [EMAIL].
        """
        # "[[PERSON]] Weiss": brackets around a replaced given name should not hide the surname.
        text = text.replace("[[PERSON]]", "[PERSON]")
        found: List[str] = []
        out: List[str] = []
        pos = 0
        for m in _PERSON_ANCHOR_RE.finditer(text):
            if m.start() < pos:
                continue
            anchor = m.group(0)
            # Surname before the first name: "Weiss, [PERSON]" or "Weiss [PERSON]".
            before = text[pos:m.start()]
            bm = _SURNAME_BEFORE_RE.search(text[pos:m.end()])
            if bm and bm.end() == len(text[pos:m.end()]) and (bm.group("sep").startswith(",") or anchor == "[PERSON]") \
                    and _looks_like_surname(bm.group("sur").split()[-1], capitalized_required=True) \
                    and bm.group("sur").casefold() not in _LABEL_WORDS_NOT_SURNAME:
                found.append(bm.group("sur").split()[-1])
                before = before[:bm.start("sur")] + "[PERSON]" + before[bm.end("sur"):]
                self._count("[PERSON]")
            elif anchor == "[PERSON]":
                seg_end = _skip_hs(text, m.end()) + 1
                wm = _SURNAME_BEFORE_WRAPPED_RE.search(text[pos:m.end()])
                pm = _SURNAME_BEFORE_PAREN_RE.search(text[pos:seg_end])
                if wm and wm.end() == len(text[pos:m.end()]) and _looks_like_surname(wm.group("sur"), capitalized_required=True):
                    found.append(wm.group("sur"))
                    before = before[:wm.start("sur")] + "[PERSON]" + before[wm.end("sur"):]
                    self._count("[PERSON]")
                    pm = None
                if pm and pm.end() == len(text[pos:seg_end]) and _looks_like_surname(pm.group("sur"), capitalized_required=False) \
                        and (pm.group("sur")[0].isupper() or _is_apostrophe_surname(pm.group("sur"))):
                    found.append(pm.group("sur"))
                    before = before[:pm.start("sur")] + "[PERSON]" + before[pm.end("sur"):]
                    self._count("[PERSON]")
                    paren_before = True
            out.append(before)
            consumed, surnames = _surname_after(text, m.end(), anchor)
            if consumed:
                found.extend(surnames)
                self._count("[PERSON]")
                out.append("[PERSON]")
                pos = m.end() + consumed
            else:
                out.append(anchor)
                pos = m.end()
        out.append(text[pos:])
        text = "".join(out)
        text = _ADJACENT_HYPHEN_SURNAME_RE.sub(lambda m: (self._count("[PERSON]"), "[PERSON]")[1], text)
        # "[PERSON] J. [PERSON]": a middle initial between two replaced parts of one name.
        text = _MIDDLE_INITIAL_BETWEEN_RE.sub("[PERSON]", text)
        # The same surname used alone later: "... [PERSON] will follow up. Weiss is on leave."
        for sur in sorted(set(found), key=lambda x: (-len(x), x)):
            if len(sur) < 3 or not _looks_like_surname(sur, capitalized_required=False):
                continue
            pat = re.compile(r"(?<![\w\[])" + _fold_pattern(sur) + r"(?![\w\]])", re.IGNORECASE)
            text, n = pat.subn("[PERSON]", text)
            self._count("[PERSON]", n)
        return text

    def _people_and_companies(self, text: str) -> str:
        def person(m: "re.Match[str]") -> str:
            gi = 3 if m.lastindex and m.lastindex >= 3 else 2
            name = m.group(gi)
            # The name pattern is greedy and case-insensitive, so drop trailing business words
            # ("anja weiss will follow up" -> "anja weiss").
            tokens = list(re.finditer(r"\S+", name))
            while tokens and tokens[-1].group(0).lower().strip(".,;:") in _NOT_PERSON_WORDS | _GENERIC_GREETING_WORDS:
                tokens.pop()
            if not tokens:
                return m.group(0)
            kept = name[: tokens[-1].end()]
            words = [w.lower().strip(".,;:") for w in kept.split()]
            if any(w in _NOT_PERSON_WORDS or w in _GENERIC_GREETING_WORDS for w in words) or kept.startswith("["):
                return m.group(0)
            # Lowercase words are only names right after a cue/label, and only if they are not
            # ordinary words; require at least one token of 2+ letters.
            if not any(len(w) >= 2 for w in words):
                return m.group(0)
            self._count("[PERSON]")
            start = m.start(gi) - m.start(0)
            return m.group(0)[:start] + "[PERSON]" + name[tokens[-1].end():]

        def label_person(m: "re.Match[str]") -> str:
            if m.group(m.lastindex or 2).strip().casefold() in _NOT_A_LABELLED_NAME:
                return m.group(0)
            return person(m)

        text = _PERSON_CUE_RE.sub(label_person, text)

        text = _PERSON_LABEL_RE.sub(label_person, text)

        def at_mention(m: "re.Match[str]") -> str:
            name = m.group("name")
            if name.casefold() in _NOT_PERSON_WORDS or name in _CN_INLINE_STOP or name in _CN_NOT_PERSON:
                return m.group(0)
            if all("\u4e00" <= ch <= "\u9fff" for ch in name):
                if name[0] not in _CTX_CN_SURNAMES or name in _CN_GENERIC_INDUSTRY_TERMS:
                    return m.group(0)
            elif not _accept_cued_latin_name(name) and not name[:1].isupper():
                if not _is_lower_name_word(name):
                    return m.group(0)
            self._count("[PERSON]")
            return "@[PERSON]"

        text = _AT_MENTION_RE.sub(at_mention, text)

        def dept(m: "re.Match[str]") -> str:
            words = [w.lower() for w in m.group(1).split()]
            if any(w in _NOT_PERSON_WORDS or w in _GENERIC_GREETING_WORDS for w in words):
                return m.group(0)
            if not all(w[0].isupper() for w in m.group(1).split()):
                return m.group(0)
            self._count("[PERSON]")
            return "[PERSON]"

        text = _NAME_FROM_DEPT_RE.sub(dept, text)

        def cn_person(m: "re.Match[str]") -> str:
            name = m.group(2)
            if (
                name in _CN_NOT_PERSON
                or name in _CN_INLINE_STOP
                or name in _CN_GENERIC_INDUSTRY_TERMS
                or name in {
                    "我们", "你们", "他们", "她们", "客户", "采购", "销售", "技术", "财务", "物流",
                    "经理", "工程师", "回复", "交期", "确认", "报价", "图纸", "样品", "订单",
                    "已回复", "打电话", "发邮件", "发短信", "发传真", "发报价", "回电话", "拉进来", "加上", "已确认", "已打样", "什么时候",
                }
                or name.startswith(("已", "打", "要", "请", "发", "回", "拉", "加", "过", "来", "抄", "寄", "催", "等", "看", "转", "告", "提", "通", "未", "没", "不", "留", "收"))
            ):
                return m.group(0)
            self._count("[PERSON]")
            return m.group(1) + "[PERSON]"

        text = _CN_PERSON_LABEL_RE.sub(cn_person, text)
        text = _CN_SELF_INTRO_RE.sub(cn_person, text)

        def cn_intro(m: "re.Match[str]") -> str:
            if m.group(2).startswith("[") or m.group(2) in _CN_GENERIC_INDUSTRY_TERMS:
                return m.group(0)
            self._count("[COMPANY]")
            return m.group(1) + "[COMPANY]"

        text = _CN_COMPANY_INTRO_RE.sub(cn_intro, text)

        def cn_company_tail(m: "re.Match[str]") -> str:
            # Preserve only generic industry phrases. Named companies still go.
            value = m.group(0)
            if _cn_company_tail_is_generic(value):
                return value
            for verb in ("需要", "采购", "生产", "提供", "寻找", "供应", "购买"):
                if verb in value:
                    prefix, _, suffix = value.partition(verb)
                    if suffix in _CN_GENERIC_INDUSTRY_TERMS and prefix in _additional_name_candidates(value):
                        self._count("[PERSON]")
                        return "[PERSON]" + verb + suffix
            self._count("[COMPANY]")
            return "[COMPANY]"

        text = _CN_COMPANY_TAIL_RE.sub(cn_company_tail, text)
        # "[COMPANY]的李娜": the contact named right after their company.
        text = _CN_COMPANY_PERSON_RE.sub(cn_person, text)
        return text

    def _coordinated_salutation(self, m: "re.Match[str]") -> str:
        first, second = m.group("first"), m.group("second")
        if not (_ctx_is_name_word(first) and _ctx_is_name_word(second)):
            return m.group(0)
        self._count("[PERSON]", 2)
        return m.group("prefix") + "[PERSON]" + m.group("middle") + "[PERSON]"

    def _contextual_names(self, text: str, cued_only: bool = False) -> str:
        """Redact names identified by context, preserving the surrounding sentence."""
        surnames: List[str] = []
        for _ in range(3):
            spans = _contextual_name_spans(text, cued_only=cued_only)
            if not spans:
                break
            out = []
            pos = 0
            for start, end in spans:
                name = text[start:end]
                out.append(text[pos:start])
                out.append("[PERSON]")
                pos = end
                self._count("[PERSON]")
                sur = _ctx_surname(name.replace("[PERSON]", " "))
                if sur and len(sur) >= 3 and _ctx_is_name_word(sur):
                    surnames.append(sur)
            out.append(text[pos:])
            text = "".join(out)
        # Later capitalized mentions of a surname found in this same text.
        for sur in sorted(set(surnames), key=lambda x: (-len(x), x)):
            pat = re.compile(r"(?<![\w\[])" + re.escape(sur) + r"(?![\w\]])")
            text, n = pat.subn("[PERSON]", text)
            self._count("[PERSON]", n)
        return text

    def text(self, value: Any, *, replace_lowercase_standalone: bool = True) -> Any:
        if not isinstance(value, str) or not value:
            return value
        text = value
        # Obfuscated emails first, before known first names split them ("tobias.krueger (at) ...").
        text = self._sub(_EMAIL_RE, text, "[EMAIL]")
        text = self._sub(_OBFUSCATED_EMAIL_RE, text, "[EMAIL]")
        # Label-based patterns first, so a known name inside "Skype: name" or "Beispiel Ltd"
        # does not hide the handle or company pattern.
        text = self._sub(_HANDLE_RE, text, "[HANDLE]")
        def company_suffix(m: "re.Match[str]") -> str:
            self._count("[COMPANY]")
            matched = m.group(0)
            # Ltd./Inc. already include an abbreviation period. Keep a sentence
            # period only when that abbreviation ends the sentence.
            if matched.endswith((".", "．")) and m.end() == len(text):
                return "[COMPANY]" + matched[-1]
            return "[COMPANY]"

        text = _COMPANY_SUFFIX_RE.sub(company_suffix, text)
        text = _COMPANY_CO_BARE_RE.sub(company_suffix, text)

        def channel_latin_name(m: "re.Match[str]") -> str:
            self._count("[PERSON]")
            return m.group("cue") + m.group("gap") + "[PERSON]"

        text = _CHANNEL_LATIN_NAME_RE.sub(channel_latin_name, text)
        # GmbH/LLC matches can leave the following sentence period attached.
        text = re.sub(r"\[COMPANY\][.．](?=\s+\S)", "[COMPANY]", text)
        text = _CN_COMPANY_RE.sub(self._cn_company, text)
        # Capture whole names with middle initials before a partial match can leave a surname.
        text = self._contextual_names(text, cued_only=True)
        text = _CTX_COORDINATED_SALUTATION_RE.sub(self._coordinated_salutation, text)
        text = self._known(text)
        text = self._sub(_OBFUSCATED_EMAIL_RE, text, "[EMAIL]")
        text = self._adjacent_surnames(text)
        text = self._signatures(text)
        text = self._inline_signature(text)
        text = self._sub(_URL_RE, text, "[URL]")
        text = self._sub(_IP_RE, text, "[IP]")  # before phones, so an IP is not labeled [PHONE] (L3)
        text = self._phones(text)
        text = self._sub(_IBAN_RE, text, "[ACCOUNT]")
        text = self._sub(_ACCOUNT_LABEL_RE, text, "[ACCOUNT]")
        text = self._sub(_DOMAIN_RE, text, "[URL]")
        text = self._sub(_ADDRESS_LABEL_RE, text, "[ADDRESS]")
        text = self._sub(_STREET_RE, text, "[ADDRESS]")
        text = self._sub(_DE_STREET_RE, text, "[ADDRESS]")
        text = self._sub(_CN_ADDRESS_RE, text, "[ADDRESS]")
        text = self._sub(_POSTCODE_LABEL_RE, text, "[ADDRESS]")
        text = self._sub(_POSTCODE_CITY_RE, text, "[ADDRESS]")
        text = self._sub(_COUNTRY_POSTCODE_RE, text, "[ADDRESS]")
        text = self._sub(_PO_BOX_RE, text, "[ADDRESS]")
        text = self._sub(_EU_STREET_RE, text, "[ADDRESS]")
        text = self._sub(_US_CITY_STATE_ZIP_RE, text, "[ADDRESS]")
        text = _CITY_POSTCODE_RE.sub(self._city_postcode, text)
        text = self._sub(_ID_LABEL_RE, text, "[ID]")
        text = self._sub(_VAT_RE, text, "[ID]")
        text = self._sub(_PERSON_TITLE_RE, text, "[PERSON]")
        def cn_titled_person(m: "re.Match[str]") -> str:
            name = m.group("name")
            if (
                name in _CN_NOT_PERSON
                or name in _CN_INLINE_STOP
                or name in _CN_GENERIC_INDUSTRY_TERMS
                or name[0] not in _CTX_CN_SURNAMES
            ):
                return m.group(0)
            self._count("[PERSON]")
            return "[PERSON]" + m.group("title")

        text = _CN_PERSON_TITLE_RE.sub(cn_titled_person, text)

        def greeting(m: "re.Match[str]") -> str:
            if m.group(2).lower() in _GENERIC_GREETING_WORDS:
                return m.group(0)
            self._count("[PERSON]")
            return m.group(1) + "[PERSON]"

        text = _GREETING_NAME_RE.sub(greeting, text)
        text = self._people_and_companies(text)
        text = self._extra_identifiers(text)

        def intro(m: "re.Match[str]") -> str:
            cand = m.group(2)
            trail = ""
            if cand[-1:] in ".．" and not re.search(r"(?i)(?:ltd|inc|co|corp|llc|gmbh)\.$", cand):
                trail = cand[-1]
                cand = cand[:-1]
            if cand.startswith("["):
                return m.group(0)
            if _intro_candidate_is_person(cand) or _intro_candidate_is_initial_person(cand):
                self._count("[PERSON]")
                return m.group(1) + "[PERSON]" + trail
            if _intro_candidate_should_keep(cand):
                return m.group(0)
            self._count("[COMPANY]")
            return m.group(1) + "[COMPANY]" + trail

        text = _COMPANY_INTRO_RE.sub(intro, text)
        text = self._extra_identifiers(text)
        # Known identifiers again, in case a later pattern exposed one.
        text = self._known(text)
        text = self._adjacent_surnames(text)
        text = self._contextual_names(text)
        return _replace_remaining_names(self, text, replace_lowercase_standalone=replace_lowercase_standalone)

    def _extra_identifiers(self, text: str) -> str:
        def person_keep_label(m: "re.Match[str]") -> str:
            self._count("[PERSON]")
            return m.group(1) + "[PERSON]"

        def person_all(m: "re.Match[str]") -> str:
            self._count("[PERSON]")
            return "[PERSON]"

        def initial_surname(m: "re.Match[str]") -> str:
            self._count("[PERSON]")
            return m.group(1) + "[PERSON]"

        text = _INITIAL_SURNAME_RE.sub(initial_surname, text)

        def salutation(m: "re.Match[str]") -> str:
            name = m.group(2)
            extra = m.group(3) or ""
            words = [w for w in (name + " " + extra).split() if w.casefold() not in _SURNAME_PARTICLES
                     and w.casefold() not in {"und", "and", "herr", "herrn", "frau"}]
            if not words or any(w.casefold() in _NOT_PERSON_WORDS or w.casefold() in _GENERIC_GREETING_WORDS for w in words):
                return m.group(0)
            if any(w.casefold() in {"kunde", "kundin", "customer"} for w in words):
                return m.group(0)
            # Lowercase surnames after a salutation are still names ("Herr müller").
            if not all(len(w) >= 2 and _looks_like_surname(w, capitalized_required=False) for w in words):
                return m.group(0)
            self._count("[PERSON]")
            return m.group(1) + "[PERSON]"

        text = _SALUTATION_NAME_RE.sub(salutation, text)

        def listed(m: "re.Match[str]") -> str:
            words = [m.group(2).casefold(), m.group(3).casefold()]
            if any(w in _NOT_PERSON_WORDS or w in _GENERIC_GREETING_WORDS or w in _NOT_SURNAME_EXTRA for w in words):
                return m.group(0)
            self._count("[PERSON]")
            return m.group(1) + "[PERSON]"

        for _ in range(3):
            new = _LISTED_LAST_FIRST_RE.sub(listed, text)
            if new == text:
                break
            text = new

        def cn_title(m: "re.Match[str]") -> str:
            if m.group(1) in _CN_NOT_SURNAME_TITLE:
                return m.group(0)
            self._count("[PERSON]")
            return "[PERSON]"

        text = _CN_SURNAME_TITLE_RE.sub(cn_title, text)
        def cn_role(m: "re.Match[str]") -> str:
            if m.group(1) in _CN_NOT_PERSON_PAREN or m.group(1)[-1] in "板材管件膜纸布料品品样":
                return m.group(0)
            self._count("[PERSON]")
            return "[PERSON]"

        text = _CN_ROLE_PAREN_RE.sub(cn_role, text)

        def cn_company(m: "re.Match[str]") -> str:
            g = m.group(1)
            for city_len in (3, 2):
                rest = g[city_len:]
                if rest in _CN_GENERIC_AFTER_CITY or (rest.endswith("工厂") and rest[:-2] in ("",)):
                    return m.group(0)
            self._count("[COMPANY]")
            return "[COMPANY]"

        text = _CN_CITY_COMPANY_RE.sub(cn_company, text)

        def intro_person(m: "re.Match[str]") -> str:
            cand = m.group(2)
            words = [w.casefold() for w in cand.split()]
            if any(w in _NOT_PERSON_WORDS or w in _GENERIC_GREETING_WORDS or w in _NOT_SURNAME_EXTRA for w in words):
                return m.group(0)
            if _intro_candidate_is_person(cand) or _intro_candidate_is_initial_person(cand):
                self._count("[PERSON]")
                return m.group(1) + "[PERSON]"
            if _intro_candidate_should_keep(cand):
                return m.group(0)
            self._count("[COMPANY]")
            return m.group(1) + "[COMPANY]"

        text = _SELF_INTRO_RE.sub(intro_person, text)

        def name_here(m: "re.Match[str]") -> str:
            words = [w.casefold() for w in m.group(1).split()]
            if any(w in _NOT_PERSON_WORDS or w in _GENERIC_GREETING_WORDS or w in _NOT_SURNAME_EXTRA
                   or w in _GREETING_PHRASE_WORDS for w in words):
                return m.group(0)
            self._count("[PERSON]")
            return "[PERSON]" + m.group(2)

        text = _NAME_HERE_RE.sub(name_here, text)
        text = self._sub(_EMAIL_PLACEHOLDER_DOMAIN_RE, text, "[EMAIL]")
        return text

    def value(self, v: Any) -> Any:
        if isinstance(v, str):
            return self.text(v, replace_lowercase_standalone=False)
        if isinstance(v, dict):
            return {k: self.value(x) for k, x in v.items()}
        if isinstance(v, list):
            return [self.value(x) for x in v]
        return v

    def decision_value(self, v: Any) -> Any:
        """Redact a stored decision, leaving the product's own quote-question templates unchanged."""
        if isinstance(v, str):
            return self.text(v, replace_lowercase_standalone=False)
        if isinstance(v, dict):
            out = {}
            for key, item in v.items():
                if key in {"why_it_matters", "suggested_question"} and isinstance(item, str):
                    out[key] = item
                else:
                    out[key] = self.decision_value(item)
            return out
        if isinstance(v, list):
            return [self.decision_value(x) for x in v]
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
    inquiries = [dict(r) for r in conn.execute("SELECT * FROM inquiries" + (" WHERE id NOT IN (SELECT inquiry_id FROM inquiry_deletions)" if _table_exists(conn, "inquiry_deletions") else "") + " ORDER BY id")]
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
                    "decision": red.decision_value(env.get("decision")),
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
                    "effective_decision": red.decision_value(_json(rv["effective_decision_json"], {})),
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
                taxonomy[red.text(t["field"], replace_lowercase_standalone=False)] = {
                    "value": red.text(t["value"], replace_lowercase_standalone=False),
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
                "country_or_region": red.text(_country(payload), replace_lowercase_standalone=False),
                "crm_industry": red.text(inq.get("crm_industry"), replace_lowercase_standalone=False),
                "crm_stage": red.text(inq.get("crm_stage"), replace_lowercase_standalone=False),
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
    return make_document("inquiryos", records, red.counts, red.known)


_QUOTE_TEMPLATE_KEYS = frozenset({"why_it_matters", "suggested_question"})


def _walk_strings(v: Any) -> Iterable[str]:
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for key, x in v.items():
            # Quote-readiness questions are product templates, not customer text.
            if key in _QUOTE_TEMPLATE_KEYS:
                continue
            yield from _walk_strings(x)
    elif isinstance(v, list):
        for x in v:
            yield from _walk_strings(x)


# Residual checks for the export. The labeling-spec patterns only find obvious emails,
# URLs, phones, IPs, and handles. These extra checks look for identifier shapes that the
# export's de-identification is expected to remove, so leftovers are reported instead of
# a misleading residual_count of 0. Heuristic checks still cannot prove full de-identification.
_RESIDUAL_PATTERNS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("obfuscated_email", _OBFUSCATED_EMAIL_RE),
    ("email", _EMAIL_RE),
    ("url", _URL_RE),
    ("domain", _DOMAIN_RE),
    ("ip_address", _IP_RE),
    ("iban_or_account", _IBAN_RE),
    ("messaging_handle", _HANDLE_RE),
    ("phone", _INTL_PHONE_RE),
    ("phone", _CN_MOBILE_RE),
    ("phone", _LABELED_PHONE_RE),
    ("phone", _GROUPED_PHONE_RE),
    ("phone", _LOCAL_PHONE_RE),
    ("address", _STREET_RE),
    ("address", _DE_STREET_RE),
    ("address", _CN_ADDRESS_RE),
    ("address", _POSTCODE_CITY_RE),
    ("address", _POSTCODE_LABEL_RE),
    ("address", _PO_BOX_RE),
    ("address", _COUNTRY_POSTCODE_RE),
    ("address", _EU_STREET_RE),
    ("address", _US_CITY_STATE_ZIP_RE),
    ("address", _CITY_POSTCODE_RE),
    ("address", re.compile(r"(?<![\w\[])\d{1,5}\s*(?:号|號)(?![\w])")),
    ("identifier_number", _VAT_RE),
    ("identifier_number", _ID_LABEL_RE),
    ("company", _COMPANY_SUFFIX_RE),
    ("company", _COMPANY_CO_BARE_RE),
    ("person", _CHANNEL_LATIN_NAME_RE),
    ("company", _CN_COMPANY_RE),
    ("company", _CN_COMPANY_TAIL_RE),
    ("person", _PERSON_TITLE_RE),
    ("person", _CN_PERSON_TITLE_RE),
)
_RESIDUAL_NAME_AFTER_CUE: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("person", _PERSON_CUE_RE),
    ("person", _PERSON_LABEL_RE),
    ("person", _CN_PERSON_LABEL_RE),
    ("person", _CN_COMPANY_PERSON_RE),
    ("person", _NAME_FROM_DEPT_RE),
)
# A capitalized word right after a replaced first name is probably the surname that was left.
_RESIDUAL_AFTER_PERSON_RE = re.compile(
    r"\[PERSON\](?:[ \t]+|-)([^\W\d_][^\W\d_'\-]*(?:-[^\W\d_]+)*)"
)
_INLINE_SIGNOFF_NAME_RE = _INLINE_SIGNOFF_RE
_PLACEHOLDER_RE = re.compile(r"\[[A-Z_]+(?::[^\]]*)?\]")
_KNOWN_STOPWORDS_EARLY = {
    "gmail", "outlook", "hotmail", "yahoo", "example", "company", "mail", "email", "web",
}
_KNOWN_COMPANY_GENERIC = {
    "precision", "industrial", "machinery", "machine", "machines", "engineering", "technology",
    "technologies", "international", "global", "metal", "metals", "steel", "manufacturing",
    "general", "united", "national", "american", "china", "german", "europe", "standard",
    "advanced", "quality", "modern", "first", "best", "smart", "power", "group", "company",
    "the", "new", "north", "south", "east", "west", "shanghai", "suzhou", "shenzhen", "ningbo",
}
# A surname right after a [PERSON] placeholder (known first name already replaced).
_ADJACENT_SURNAME_RE = re.compile(
    r"(\[PERSON\])([ \t]+)([^\W\d_][^\W\d_'\-]*(?:-[^\W\d_][^\W\d_']*)?)\b"
)
_ADJACENT_HYPHEN_SURNAME_RE = re.compile(r"\[PERSON\]-[^\W\d_][^\W\d_']*\b")

_CN_NOT_PERSON = {
    "报价", "谢谢", "负责", "采购", "我们", "你们", "他们", "她们", "一下", "确认", "回复",
    "销售", "技术", "客户", "经理", "工程师", "交期", "图纸", "样品", "订单", "财务", "物流",
    "已回复", "打电话", "发邮件", "发短信", "发传真", "发报价", "回电话", "拉进来", "加上", "过来", "抄送", "抄送上", "已确认", "已打样", "什么时候",
    "未接", "未回复", "没回复", "不回复", "未确认", "留言", "收到", "你好",
}

_KNOWN_STOPWORDS = {
    "sales", "team", "info", "office", "admin", "contact", "support", "buyer", "purchasing",
    "company", "unknown", "none", "null", "test", "demo", "inquiry", "customer",
}


def _residual_known_pattern(literal: str) -> "re.Pattern[str]":
    pat = re.escape(literal)
    if literal[0].isascii() and literal[0].isalnum():
        pat = r"(?<![\w\[])" + pat
    if literal[-1].isascii() and literal[-1].isalnum():
        pat = pat + r"(?![\w\]])"
    return re.compile(pat, re.IGNORECASE)


_AMBIGUOUS_TITLE = rf"[{_CTX_UP}][{_CTX_LO}]+(?:[-'’ʼ][{_CTX_UP}]?[{_CTX_LO}]+)*"
_AMBIGUOUS_LATIN_RE = re.compile(
    rf"(?:[{_CTX_UP}][.．]?|{_AMBIGUOUS_TITLE})"
    rf"(?:{_HS}+(?:[{_CTX_UP}][.．]?|{_AMBIGUOUS_TITLE})){{0,3}}"
)
_AMBIGUOUS_INLINE_RE = re.compile(
    rf"(?<![\w\[])(?=(?P<full>(?P<first>{_AMBIGUOUS_TITLE}){_HS}+"
    rf"(?:[{_CTX_UP}][.．]?{_HS}+)?(?P<last>{_AMBIGUOUS_TITLE})(?![\w\]])))"
)
_AMBIGUOUS_CN_RE = re.compile(rf"[{_CTX_CN_SURNAMES}][\u4e00-\u9fff]{{1,2}}")
_AMBIGUOUS_COMMON = (
    _CTX_GENERIC | _STANDALONE_BUSINESS | _NOT_SURNAME_EXTRA | _LABEL_WORDS_NOT_SURNAME
    | _CTX_LEAD_WORDS | _STANDALONE_ROLES | _KNOWN_STOPWORDS
    | set("""
    dallas houston chicago toronto vancouver sydney melbourne munich hamburg paris guten tag morgen abend business hours hour end user users artificial intelligence urgent urgent-rfq rfq quote quotation quotes order orders pricing price prices
    germany netherlands italy spain poland sweden switzerland austria czechia turkey
    vietnam thailand singapore korea taiwan philippines indonesia pakistan bangladesh
    egypt nigeria kenya morocco argentina chile colombia peru portugal ireland norway
    denmark finland greece hungary romania ukraine russia iceland luxembourg
    english chinese spanish german french japanese korean arabic russian
    monday tuesday wednesday thursday friday saturday sunday
    monday-friday tomorrow yesterday today tonight
    open closed new old unknown none other others misc miscellaneous
    draft drafts active inactive lost won negotiation negotiations qualified
    unqualified prospect prospects lead leads decision proposal contract
    agriculture aerospace automotive construction electronics energy manufacturing
    transportation transport vehicles vehicle machinery mechanical
    hello hi hey welcome sorry yes no okay ok
    north south east west central domestic overseas local global
    stainless titanium alloy alloys plastic plastics rubber nylon
    prototype prototypes samples sample production mass
    shipment shipments shipping shipping-info tracking tracking-info
    payment payments invoice invoices receipt receipts
    specifications specification specs requirements requirement
    tolerance tolerances quantity quantities
    please quote send need want
    give gave giving forward forwarded pass passed hand handed mail mailed
    process processing inspect inspection verify verification proceed proceeding
    start starting continue continuing deliver delivering manufacture manufacturing
    produce producing warehouse warehouses logistics finance accounting
    confirmation confirmations approval approvals reviewing checking
    approve approving update updating shipping quoting ordering
    """.split())
)
_AMBIGUOUS_CN_COMMON = _CTX_CN_GENERIC | set(_CN_CITIES.split("|")) | set("""
王宫 黄金 白色 白钢 黄铜 马达 马力 方向 方案 方式 方管 金额 金钱 金属 金融
高峰 高压 高速 高温 高端 高温 周末 周期 周一 周二 周三 周四 周五 周六 周日
夏天 夏季 龙门 龙头 林业 田地 石材 石油 石灰 石英 钢材 钢件 钢结构
项目 程序 流程 车辆 车床 机器 机械 设备 工程 工程车 工程设备 机械设备
重型机械 重型设备 交通运输 运输设备 备件 配件 零件 注塑 钣金 数控
报价 询价 询盘 订单 交期 交货 发货 收货 付款 发票 合同 图纸 规格
数量 价格 单价 总价 材料 材质 尺寸 公差 认证 质量 售后 维修 维护
谢谢 感谢 您好 你好 收到 好的 可以 同意 确认 取消 完成 未完成
中国 德国 美国 日本 韩国 法国 英国 意大利 印度 越南 泰国 马来西亚
新加坡 加拿大 澳大利亚 巴西 墨西哥 俄罗斯 荷兰 西班牙 波兰
林产品 林业 农业 食品 医药 医疗 能源 矿业 建筑 船舶 铁路 汽车
方钢 钢管 钢板 铝材 铝板 铝合金 不锈钢 塑料 橡胶 玻璃 陶瓷
附件 备注 说明 详情 其他 其它 未知 无 默认 普通 紧急 加急
客户 供应商 厂家 工厂 公司 部门 采购 销售 技术 财务 物流
""".split())


_INLINE_INITIAL_NAME_RE = re.compile(
    rf"(?<![\w\[])(?P<full>[{_CTX_UP}](?:[.．]{_HS}*|{_HS}+)(?P<last>{_AMBIGUOUS_TITLE}))(?![\w\]])"
)
_AMBIGUOUS_ALLCAPS_RE = re.compile(
    rf"(?:[{_CTX_UP}][.．]?|[{_CTX_UP}]{{2,}}(?:[-'’ʼ][{_CTX_UP}]+)*)"
    rf"(?:(?:(?<=[.．]){_HS}*|{_HS}+)(?:[{_CTX_UP}][.．]?|[{_CTX_UP}]{{2,}}(?:[-'’ʼ][{_CTX_UP}]+)*)){{0,3}}"
)
_AMBIGUOUS_ALLCAPS_WORD = rf"[{_CTX_UP}]{{2,}}(?:[-'’ʼ][{_CTX_UP}]+)*"
_INLINE_ALLCAPS_INITIAL_RE = re.compile(
    rf"(?<![\w\[])(?P<full>[{_CTX_UP}](?:[.．]{_HS}*|{_HS}+)(?P<last>{_AMBIGUOUS_ALLCAPS_WORD}))(?![\w\]])"
)
_AMBIGUOUS_ALLCAPS_INLINE_RE = re.compile(
    rf"(?<![\w\[])(?=(?P<full>(?P<first>{_AMBIGUOUS_ALLCAPS_WORD}){_HS}+"
    rf"(?:[{_CTX_UP}][.．]?{_HS}+)?(?P<last>{_AMBIGUOUS_ALLCAPS_WORD})(?![\w\]])))"
)
_OBJ_TOKENS_LO = rf"(?:{_HS}+[\w'’\-]+){{0,6}}"
_TO_OBJ_VERBS_LO = (
    r"forward(?:ed|ing)?|send(?:ing)?|sent|pass(?:ed|ing)?|hand(?:ed|ing)?|"
    r"give(?:n|ing)?|gave|email(?:ed|ing)?|mail(?:ed|ing)?|assign(?:ed|ing)?|"
    r"route(?:d|ing)?|escalate(?:d|ing)?|copy(?:ing)?|copied|cc(?:'d|ed)?|"
    r"reply(?:ing)?|replied|write|wrote|writing|return(?:ed|ing)?|submit(?:ted|ting)?|"
    r"provide(?:d|ing)?|deliver(?:ed|ing)?|address(?:ed|ing)?"
)
_WITH_OBJ_VERBS_LO = (
    r"share(?:d|ing)?|discuss(?:ed|ing)?|confirm(?:ed|ing)?|check(?:ed|ing)?|"
    r"coordinate(?:d|ing)?|review(?:ed|ing)?|verify(?:ing)?|verified|clarify(?:ing)?|clarified|"
    r"follow(?:ed|ing)? up|sync(?:ed|ing)?|connect(?:ed|ing)?"
)
_ROLE_NOUN_CUES_LO = (
    r"(?:(?:my|our|the|their|your|his|her)" + _HS + r"+)?"
    r"(?:(?:senior|lead|chief|head|project|sales|purchasing|procurement|sourcing|quality|"
    r"technical|account|service|support|application|production|operations|logistics|"
    r"supply" + _HS + r"+chain)" + _HS + r"+)?"
    r"(?:buyer|purchaser|contact(?:" + _HS + r"+person)?|colleague|engineer|manager|"
    r"director|lead|specialist|coordinator|representative|rep|assistant|planner|"
    r"supervisor|inspector|technician|designer|boss|founder|owner|partner|"
    r"purchasing|procurement|sales|quality|logistics|production|finance|sourcing|"
    r"engineering|technical|service|support|account|operations)"
    r"(?:" + _HS + r"+is)?"
)
_TO_OBJ_VERBS_UP = _TO_OBJ_VERBS_LO.upper()
_WITH_OBJ_VERBS_UP = _WITH_OBJ_VERBS_LO.upper()
_ROLE_NOUN_CUES_UP = _ROLE_NOUN_CUES_LO.replace(_HS, "__HS__").upper().replace("__HS__", _HS)
_SINGLE_CUED_ALLCAPS_RE = re.compile(
    rf"(?<![\w])(?:MENTIONS|MENTIONED|SPOKE WITH|SPOKEN WITH|TALKED WITH|TALKED TO|"
    rf"MET WITH|MET|ASKED|TOLD|EMAILED|CALLED|CONTACT(?:ED|ING)?|ACCORDING TO|THANKS TO|COURTESY OF|REGARDING|"
    rf"(?:{_TO_OBJ_VERBS_UP}){_OBJ_TOKENS_LO}{_HS}+TO|"
    rf"(?:{_WITH_OBJ_VERBS_UP}){_OBJ_TOKENS_LO}{_HS}+WITH|"
    rf"COPY(?:ING)?|COPIED|CC(?:'D|ED)?|ADD|INVITE|THANKS|THANK|EMAIL|FAX|BRING|INTRODUCE|"
    rf"ASSIGN|TEXT|WECHAT|WHATSAPP|SMS|SLACK|DINGTALK|TEAMS|SKYPE|TELEGRAM|SIGNAL|IMESSAGE|LINE|"
    rf"REACH|MENTION|REMOVE|SHARE|HELP|MEET|JOIN|FORWARD|BCC|{_ROLE_NOUN_CUES_UP})"
    rf"{_HS}+(?P<name>[{_CTX_UP}]{{3,}}(?:[-'’ʼ][{_CTX_UP}]+)*)(?![\w\]])"
)
_CTX_PAST_UP = _CTX_PAST.upper().replace(r"\S", r"\s")
_CTX_PRESENT_UP = _CTX_PRESENT.upper().replace(r"\S", r"\s")
_CTX_ACTION_UP = _CTX_ACTION.upper().replace(r"\S", r"\s")
_ALLCAPS_ACTION_SINGLE_RE = re.compile(
    rf"(?:^|[\r\n.!?]\s+|(?:YESTERDAY|TODAY|EARLIER|RECENTLY|THEN|ALSO)\s+)"
    rf"(?P<name>{_AMBIGUOUS_ALLCAPS_WORD})"
    rf"(?={_HS}+(?:{_CTX_PAST_UP}|{_CTX_PRESENT_UP}|"
    rf"(?:WILL|WOULD|CAN|COULD|SHOULD|MAY|MIGHT|HAS|HAVE|HAD){_HS}+(?:{_CTX_ACTION_UP}|{_CTX_PAST_UP}))\b)"
)
_ALLCAPS_VOCATIVE_RE = re.compile(
    rf"(?:^|[\r\n.!?]\s+)"
    rf"(?P<name>{_AMBIGUOUS_ALLCAPS_WORD}(?:{_HS}+{_AMBIGUOUS_ALLCAPS_WORD})?)"
    rf"{_HS}*,{_HS}+(?=(?:PLEASE|KINDLY|CAN|COULD|WOULD|WILL|DO|DID|HAVE|THANKS|THANK|"
    rf"LET|WE|I|OUR|THE|ATTACHED|ENCLOSED|HERE|FYI|SORRY|HI|HELLO|HEY)\b)"
)
_ALLCAPS_VOWELS = set("AEIOUYÀÁÂÃÄÅÆÈÉÊËÌÍÎÏÒÓÔÕÖØÙÚÛÜÝ")
_ALLCAPS_NON_NAME = {
    "ANSI", "ASME", "ASTM", "ROHS", "REACH", "MENTION", "LINE", "NEMA", "OSHA", "EPDM", "HDPE", "LDPE",
    "UHMW", "PEEK", "PTFE", "DELRIN", "INCONEL", "MONEL", "HASTELLOY", "KOVAR", "INVAR",
    "ALUMINUM", "ALUMINIUM", "STAINLESS", "TITANIUM", "CARBON", "ALLOY", "BRASS", "BRONZE",
    "COPPER", "NICKEL", "CHROME", "STEEL", "IRON", "ZINC", "NYLON", "ACETAL", "TEFLON",
    "HTTP", "HTTPS", "HTML", "JSON", "YAML", "TOML", "GRPC", "REST", "SOAP", "OAUTH",
    "FIFO", "LIFO", "MOQ", "OEM", "ODM", "RFQ", "BOM", "CAD", "CAM", "CNC", "EDM", "CMM",
    "ERP", "CRM", "API", "URL", "URI", "UUID", "UTF", "ASCII", "POSIX", "LINUX", "WINDOWS",
    "MACOS", "IOS", "ANDROID", "EUR", "USD", "GBP", "CNY", "RMB", "JPY", "KRW", "AUD",
    "CHF", "SGD", "HKD", "INR", "MXN", "BRL", "AED", "SAR", "TRY", "PLN", "SEK", "NOK", "DKK",
    "CZK", "HUF", "RON", "ZAR", "THB", "VND", "IDR", "MYR", "PHP", "TWD",
    "FOB", "CIF", "EXW", "DDP", "DDU", "DAP", "FCA", "CFR", "CPT", "CIP", "INCOTERMS",
    "ISO", "DIN", "JIS", "BSI", "TUV", "SGS", "UL", "CSA", "CE", "FCC", "FDA", "GMP", "IATF",
    "ASAP", "FYI", "EOD", "COB", "TBD", "TBA", "ETA", "ETD", "ATD", "ATA", "AWB", "BOL",
    "HVAC", "PLC", "HMI", "SCADA", "VFD", "IGBT", "MOSFET", "LED", "OLED", "LCD", "PCB", "PCBA",
    "SMT", "THT", "BGA", "QFN", "SOP", "DIP", "MCU", "CPU", "GPU", "FPGA", "ASIC", "MEMS",
    "NVME", "SATA", "SCSI", "PCI", "PCIE", "USB", "HDMI", "VGA", "DVI", "RS485", "RS232",
    "SAE", "NPT", "BSP", "BSPP", "BSPT", "UNC", "UNF", "METRIC", "IMPERIAL",
    "MENTIONS", "MENTIONED", "SOMEWHERE", "ANYWHERE", "EVERYWHERE", "ELSEWHERE",
    "YESTERDAY", "TODAY", "TOMORROW", "COURTESY", "ACCORDING", "REGARDING",
    "URGENT", "IMPORTANT", "CONFIDENTIAL", "INTERNAL", "EXTERNAL", "PUBLIC", "PRIVATE",
    "DOCUMENT", "DOCUMENTS", "INQUIRY", "ENQUIRY", "QUOTATION", "QUOTATIONS",
    "HYDRAULIC", "PNEUMATIC", "INDUSTRIAL", "COMMERCIAL", "PRECISION", "MECHANICAL",
    "ELECTRICAL", "ELECTRIC", "MACHINING", "MOLDING", "MOULDING", "INJECTION", "METAL", "METALS",
}
_SINGLE_CUED_SURNAME_RE = re.compile(
    rf"(?<![\w])(?i:mentions|mentioned|spoke with|spoken with|talked with|talked to|"
    rf"met with|met|asked|told|emailed|called|contact(?:ed|ing)?|according to|thanks to|courtesy of|regarding|"
    rf"kindly update|please update|update|tell|inform|notify|let|remind|advise|ping|loop in|copy|include|add|invite|"
    rf"thanks|thank|e-?mail|fax|sms|slack|dingtalk|ding\s*talk|teams|skype|telegram|signal|imessage|line|"
    rf"reach|mention|bring|introduce|assign|text|wechat|whatsapp|remove|share|help|meet|join|forward|bcc|"
    rf"(?:{_TO_OBJ_VERBS_LO}){_OBJ_TOKENS_LO}{_HS}+to|"
    rf"(?:{_WITH_OBJ_VERBS_LO}){_OBJ_TOKENS_LO}{_HS}+with|"
    rf"reach(?:ed|ing)? out to|get(?:ting)? back to|copy(?:ing)?|copied|cc(?:'d|ed)?|{_ROLE_NOUN_CUES_LO})"
    rf"{_HS}+(?P<name>{_AMBIGUOUS_TITLE})(?![\w\]])"
)
_CUED_LATIN_CUES = (
    r"mentions|mentioned|spoke with|spoken with|talked with|talked to|"
    r"met with|met|asked|told|emailed|called|contact(?:ed|ing)?|according to|thanks to|courtesy of|regarding|"
    r"kindly update|please update|update|tell|inform|notify|let|remind|advise|ping|loop in|copy|include|add|invite|"
    r"thanks|thank|e-?mail|fax|sms|slack|dingtalk|ding\s*talk|teams|skype|telegram|signal|imessage|line|"
    r"reach|mention|bring|introduce|assign|text|wechat|whatsapp|remove|share|help|meet|join|forward|bcc|"
    r"(?:" + _TO_OBJ_VERBS_LO + r")" + _OBJ_TOKENS_LO + _HS + r"+to|"
    r"(?:" + _WITH_OBJ_VERBS_LO + r")" + _OBJ_TOKENS_LO + _HS + r"+with|"
    r"reach(?:ed|ing)? out to|get(?:ting)? back to|copy(?:ing)?|copied|cc(?:'d|ed)?|"
    + _ROLE_NOUN_CUES_LO
)
_SINGLE_CUED_ALLCAPS_MIXED_RE = re.compile(
    rf"(?<![\w])(?i:{_CUED_LATIN_CUES})"
    rf"{_HS}+(?P<name>{_AMBIGUOUS_ALLCAPS_WORD})(?![\w\]])"
)
_LATIN_NAME_ANYCASE = (
    rf"(?:{_AMBIGUOUS_TITLE}|{_AMBIGUOUS_ALLCAPS_WORD}|[{_CTX_LO}]{{3,}}(?:[-'’ʼ][{_CTX_LO}]+)*)"
)
_DEPT_ROLE_CUE = (
    r"buyer|purchaser|colleague|engineer|manager|director|purchasing|procurement|"
    r"sales|quality|logistics|production|finance|sourcing|engineering|technical|"
    r"service|support|account|operations|department|warehouse|shipping|export|import"
)
_DEPT_ROLE_NAME_RE = re.compile(
    rf"(?<![\w])(?i:{_DEPT_ROLE_CUE})(?:{_HS}+(?i:team|department|control|office))?{_HS}+(?P<name>{_LATIN_NAME_ANYCASE})(?![\w\]])"
)
_LOOP_NAME_IN_RE = re.compile(
    rf"(?<![\w])(?i:loop){_HS}+(?P<name>{_LATIN_NAME_ANYCASE}){_HS}+in\b"
)
_NAME_FROM_DEPT_SINGLE_RE = re.compile(
    rf"(?<![\w\[])(?P<name>{_LATIN_NAME_ANYCASE}){_HS}+from{_HS}+(?i:purchasing|procurement|sales|"
    rf"engineering|quality|buying|sourcing|purchase|production|logistics|finance|technical|service|support)\b"
)
_DITRANS_NAME_RE = re.compile(
    rf"(?<![\w])(?i:e-?mail(?:ed|ing)?|mail(?:ed|ing)?|send(?:ing)?|sent|give|gave|giving|"
    rf"forward(?:ed|ing)?|pass(?:ed|ing)?|hand(?:ed|ing)?)"
    rf"{_HS}+(?P<name>{_LATIN_NAME_ANYCASE})"
    rf"(?={_HS}+(?:the|a|an|this|that|these|those|our|your|my|his|her|their|"
    rf"updated|revised|attached|new|latest)\b)"
)
_WAITING_NAME_RE = re.compile(
    rf"(?<![\w])(?i:waiting|wait){_HS}+(?:for|on){_HS}+(?P<name>{_LATIN_NAME_ANYCASE})(?![\w\]])"
)
_AS_MENTIONED_NAME_RE = re.compile(
    rf"(?<![\w])(?i:as){_HS}+(?P<name>{_LATIN_NAME_ANYCASE})"
    rf"{_HS}+(?i:mentioned|said|noted|requested|confirmed|asked|wrote|replied|suggested)\b"
)
_PAREN_ROLE_NAME_RE = re.compile(
    rf"(?<![\w\[])(?P<name>{_LATIN_NAME_ANYCASE})"
    rf"{_HS}*[（(](?:purchasing|procurement|sales|engineering|quality|buying|sourcing|purchase|"
    rf"production|logistics|finance|technical|service|support)[）)]",
    re.IGNORECASE,
)
_LOWER_INLINE_NAME_RE = re.compile(
    rf"(?<![\w\[])(?P<full>(?P<first>[{_CTX_LO}]{{2,}}|[A-Z]{{2,}}){_HS}+"
    rf"(?P<last>[{_CTX_LO}]{{2,}}|[A-Z]{{2,}}))(?![\w\]])"
)
_CN_INLINE_NAME_RE = re.compile(
    r"(?:(?P<cue>提到了|提到|提及|发给|转给|转交给|转交|交给|寄给|告诉|通知了|通知|询问了|询问|"
    r"拜访了|拜访|邀请了|邀请|见到了|见到|找到了|介绍了|介绍|联系了|联系|抄送给|抄送|回复给|"
    r"代表|关于|由|麻烦问(?:一下|下)?|请问(?:一下|下)?|请教(?:一下|下)?|麻烦(?:一下|下)?|请(?:一下|下)?|"
    r"让(?:一下|下)?|叫(?:一下|下)?|帮(?:一下|下)?|替(?:一下|下)?|找(?:一下|下)?|"
    r"问(?:一下|下)?|给|把|告知|提醒|通知|催(?:一下|下)?|看看|看一下|等(?:一下|下)?|请转|转告|转|"
    r"转发(?:一下|下)?|钉钉|企业微信|企微|飞书|QQ|微信|加微信|收到|你好|您好|据|回一下|回|"
    r"(?i:whatsapp|wechat|line|dingtalk|teams|sms|slack)|"
    r"(?:客户|销售|采购|供应商|工厂|厂家|技术|质量|财务|物流|生产|工程|研发|人事|仓储|售后|市场|对方|他们|公司|车间|买家)(?:部)?(?:那边|这边)?(?:需要|要求|希望)?|"
    r"[\u4e00-\u9fff]{1,3}(?:部|那边|这边)|"
    r"工程设备|机械设备|交通运输设备|重型机械|工程车|和|与|跟|同)"
    r"|(?P<start>^|[\r\n，,、。；;！!？?：:\s\]】）)]))"
    rf"(?P<name>[{_CTX_CN_SURNAMES}][\u4e00-\u9fff]{{1,2}}?)"
    rf"(?=的(?:要求|意见|邮件|电话|请求|报价|图纸|订单|建议|回复|信息|地址|签名|团队|同事|公司|问题|"
    rf"助理|秘书|助手|经理|主管|总监|老板|领导|代表|联系人|负责人|工程师|采购|销售|客户|朋友|"
    rf"邮箱|微信|手机|座机|分机|名片|传真|账号|备注|安排|反馈|通知|消息|确认|审批|签字|授权)"
    rf"|(?:和|与|跟|同|、)[{_CTX_CN_SURNAMES}][\u4e00-\u9fff]"
    r"|(?:都|也|已|已经|刚|刚刚|曾|曾经)?(?:看过|审过|审核过|确认过|签过|画过|做过|写过|发过|改过|"
    r"见过|聊过|谈过|问过|找过|联系过|对接过|跟进过|处理过|负责过|提过|说过|买过|订过)"
    r"|需要|负责|说明了|说明|解释|表示|要求|确认了|确认|回复了|回复|发送了|发来|寄来|提出|提到|说|"
    r"报价|看看|看下|看一下|查一下|核对|核实|审核|审批|评估|处理|安排|跟进|对接|联系|提供|准备|整理|"
    r"修改|更新|补充|通知|告知|协助|配合|支持|签字|签署|打样|出图|下单|发货|尽快|及时|直接|帮忙|把|将|给|"
    r"已经|已|明天|今天|下周|先生|女士|经理|总|那边|这边|在吗|在么|在嘛|在不在|交期|"
    r"打电话|发|回|拉|加|寄|抄送|电话|手机|座机|微信|过来|怎么说|怎么|什么时候|何时|未|没|不|"
    r"收到|你好|您好|留言|留个言|说|"
    r"[\s，,、。；;！!？?（(【\[]|$)"
)
_CN_SHI_ACTION_NAME_RE = re.compile(
    rf"(?:是|由|被|让|请问|麻烦|请|叫|帮|替)"
    rf"(?P<name>[{_CTX_CN_SURNAMES}][\u4e00-\u9fff]{{1,2}}?)"
    r"(?=(?:画|绘|设计|做|写|编|编写|起草|整理|准备|提供|发|发送|寄|转|交|改|修改|"
    r"审|审核|复核|检查|校对|确认|批准|签|签署|拍|测|算|建|提|提出|负责|对接|跟进|联系|安排|处理|带|买|订|"
    r"回复|回|报价|报|看|查|核|核对|核实|评估|测试|检验|检测|验货|打样|出图|出价|下单|发货|出货|"
    r"通知|告知|转告|解释|说明|补充|完善|更新|协调|沟通|配合|支持|协助|参与|参加|出席|主持|来|去|给|把|将)的?"
    r"|亲自)"
)
_CN_INLINE_STOP = _AMBIGUOUS_CN_COMMON | set("""
我们 你们 他们 她们 客户 供应商 厂家 公司 工厂 部门 采购 销售 技术 财务 物流 过来 抄送
目前 现在 之前 之后 如果 因为 所以 但是 以及 或者 还有 其他 其它 这个 那个
这些 那些 所有 全部 部分 相关 具体 详细 最新 最终 初步 双方 各方 对方
黄金 白色 方向 方案 金额 金属 高峰 高压 高速 高温 周末 周期 夏天 夏季
高强 高强度 马达 石材 石油 钢材 铝材 材料 设备 机械 工程 工程车 重型机械
金加工 机加工 车加工 方钢 方管 方通 扁钢 圆钢 角钢 槽钢 工字钢 马口铁
马上 付款 严格 严谨 严重 方便 陆续 任何 任务 任意 范围 余额 余量 程序 程度
谢谢 顾问 顾客 毛重 毛坯 毛刺 孔径 孔位 何时 何处 高效 高清 高精度 白天
许多 许可 万一 陈述 陈列
""".split())
_LOWER_NAME_STOP = _AMBIGUOUS_COMMON | set("""
the a an and or but of to in on at for with from by as is are was were be been
this that these those it its we you they he she them our your their my me us
will would can could should may might must do does did not no yes
have has had get got make made use used need needs want wants
please send sent quote quotes drawings drawing parts part steel
somewhere here there today tomorrow yesterday also too
mark marks marking up down out off over under again
brackets bracket flanges flange bolts bolt nuts nut washers washer gears gear
shafts shaft housings housing castings casting forgings forging stampings stamping
valves valve pumps pump cylinders cylinder excavator excavators bulldozer crane cranes
forklift loader truck trucks trailer trailers bearing bearings gasket gaskets
seal seals pipe pipes tube tubes sheet sheets plate plates bar bars rod rods wire wires
mold molds mould moulds die dies tooling fixture fixtures assembly assemblies
component components material materials surface finish coating plating anodizing
welding bending cutting turning milling drilling grinding polishing
delivery leadtime schedule budget target asap fyi thanks regards attached enclosed
below above details info information question questions request requests
issue issues problem problems update updates status report reports file files
document documents table list catalog catalogue brochure manual certificate certificates
cert certs test testing inspection quality warranty service services support
maintenance repair repairs replacement replacements spare spares engineering
logistics warehouse freight customs export import standard custom oem odm
inquiry inquiries enquiry enquiries pasted paste machining molding moulding
injection metal metals heavy hydraulic pneumatic electric electrical industrial
commercial precision mechanical cnc rfqs followup follow-up quotation quotations
our we they he she it you who whom whose which what that this these those
client clients customer customers supplier suppliers vendor vendors buyer buyers
factory factories plant plants shop shops team teams company companies
engineer engineers manager managers director directors sales purchasing procurement
system systems server servers email emails message messages machine machines
equipment machinery vehicle vehicles part parts item items order orders
ring rings slot slots belt belts beam beams channel channels clamp clamps groove grooves
block blocks hook hooks axis thread threads code codes box boxes stock scratch
trade show fair exhibition meeting conference deadline deadlines goal goals
expectation expectations criteria demand demands feedback comment comments note notes
memo letter mail call calls confirm review check reply approve sign forward share
discuss let see ask tell give take keep find know think work help provide offer
include require expect receive received all any some each every both more most many
much few several other another such same different only just very really quite well
still already yet soon now then later earlier before after during since until while
when where why how into onto upon within without through between among around near
next last first second third good best great fine sure clear ready available possible
high low medium large small long short wide thick thin fast quick early late full
total net gross unit units pcs pieces piece sets set lots lot case cases pallet pallets
container containers cad step iges pdf dxf dwg stl bom qty cost costs discount discounts
tax vat duty lead time times week weeks day days month months year years minute minutes
date dates batch batches trial project projects product products model models type types
size sizes weight weights length width height diameter thickness radius angle grade grades
class series version revision rev number numbers ref reference references stage priority
source region country city port airport office department dept division group staff
person people recipient seller partner agent distributor dealer manufacturer workshop
foundry mill spam noise bushing bushings sleeve sleeves collar collars spacer spacers
screw screws rivet rivets spring springs stud studs insert inserts coupler couplers
adapter adapters fitting fittings elbow elbows reducer reducers plug plugs cap caps
manifold manifolds piston pistons rotor rotors stator stators impeller impellers
nozzle nozzles sensor sensors switch switches relay relays cable cables harness
connector connectors terminal terminals panel panels cabinet cabinets enclosure enclosures
rack racks rail rails track tracks roller rollers pulley pulleys sprocket sprockets
chain chains conveyor conveyors filter filters cooler coolers heater heaters fan fans
compressor compressors engine engines gearbox gearboxes axle axles hub hubs drum drums
chassis boom bucket buckets arm arms blade blades tool tools wheel wheels disc discs
disk disks pad pads shoe shoes liner liners pin pins cover covers frame frames mount mounts
motor motors
""".split())


def _is_allcaps_name_word(word: str) -> bool:
    low = word.casefold()
    if len(word) < 3 or word in _ALLCAPS_NON_NAME:
        return False
    pieces = re.split(r"[-'’ʼ]", low)
    if low in _LOWER_NAME_STOP or low in _STANDALONE_PLACES or all(p in _LOWER_NAME_STOP for p in pieces):
        return False
    return (
        any(ch in _ALLCAPS_VOWELS for ch in word)
        and any(ch.isalpha() and ch not in _ALLCAPS_VOWELS for ch in word)
    )


def _is_lower_name_word(word: str) -> bool:
    if len(word) < 3 or word in _LOWER_NAME_STOP or word in _STANDALONE_PLACES:
        return False
    pieces = re.split(r"[-'’ʼ]", word)
    return not all(p in _LOWER_NAME_STOP for p in pieces)


def _accept_cued_latin_name(name: str) -> bool:
    if not name:
        return False
    if name.isupper():
        return _is_allcaps_name_word(name)
    if name.islower():
        return _is_lower_name_word(name)
    low = name.casefold()
    return low not in _AMBIGUOUS_COMMON and low not in _STANDALONE_PLACES and low not in _LOWER_NAME_STOP


_EN_GENERIC_INDUSTRY_PHRASES = {
    "heavy equipment", "mechanical equipment", "engineering equipment",
    "construction vehicles", "transportation equipment", "spare parts",
    "injection molding", "injection moulding", "sheet metal", "business hours",
    "heavy machinery", "mechanical parts", "engineering equipment",
}


def _intro_candidate_is_initial_person(cand: str) -> bool:
    im = re.fullmatch(
        rf"[{_CTX_UP}][.．](?:{_HS}*[{_CTX_UP}][.．])?{_HS}*(?P<last>{_AMBIGUOUS_TITLE}|{_AMBIGUOUS_ALLCAPS_WORD})",
        cand,
    )
    if not im:
        return False
    last = im.group("last")
    return (
        last.casefold() not in _AMBIGUOUS_COMMON
        and last.casefold() not in _STANDALONE_PLACES
        and last not in _ALLCAPS_NON_NAME
    )


def _intro_candidate_should_keep(cand: str) -> bool:
    """Keep places, acronyms, and generic industry phrases after from/this-is/we-are."""
    value = " ".join(cand.split())
    low = value.casefold()
    if not value:
        return False
    if low in _STANDALONE_PLACES or low in _AMBIGUOUS_COMMON or low in _EN_GENERIC_INDUSTRY_PHRASES:
        return True
    if value in _ALLCAPS_NON_NAME or value.upper() in _ALLCAPS_NON_NAME:
        return True
    words = value.split()
    if words and all(
        w.casefold() in _AMBIGUOUS_COMMON
        or w.casefold() in _STANDALONE_PLACES
        or w.casefold() in _LOWER_NAME_STOP
        or w in _ALLCAPS_NON_NAME
        or w.upper() in _ALLCAPS_NON_NAME
        for w in words
    ):
        return True
    return False


def _intro_candidate_is_person(cand: str) -> bool:
    """True when an intro candidate is a person name rather than a company."""
    value = " ".join(cand.split())
    if not value or value.startswith("["):
        return False
    if re.search(
        r"(?i)(?:^|[\s,])(?:ltd|limited|inc|llc|gmbh|corp|corporation|company|co)\.?$",
        value,
    ):
        return False
    if _intro_candidate_should_keep(value) or _intro_candidate_is_initial_person(value):
        return _intro_candidate_is_initial_person(value)
    residuals = _ambiguous_name_residuals(value)
    return any(item.casefold() == value.casefold() or item in value for item in residuals)


def _additional_name_candidates(text: str) -> List[str]:
    """Additional inline names across capitalization and Chinese text."""
    found: List[str] = []
    masked = _PLACEHOLDER_RE.sub(lambda m: "\n", text)

    for m in _INLINE_INITIAL_NAME_RE.finditer(masked):
        full, last = m.group("full"), m.group("last")
        if full[0] in {"A", "I"} and not full[1:2] in {".", "．"}:
            continue
        if last.casefold() not in _AMBIGUOUS_COMMON:
            found.append(full)

    lower_matches = (
        m for start in re.finditer(rf"(?<![\w\[])[{_CTX_L}]", masked)
        for m in [_LOWER_INLINE_NAME_RE.match(masked, start.start())]
        if m is not None
    )
    for m in lower_matches:
        first, last = m.group("first"), m.group("last")
        if not ((first.islower() and last.islower()) or (first.isupper() and last.isupper())):
            continue
        low_first, low_last = first.casefold(), last.casefold()
        if low_first not in _STANDALONE_GIVEN_NAMES:
            continue
        if low_last in _LOWER_NAME_STOP:
            continue
        # Common English words that are also given names need a preceding cue.
        ambiguous_first = low_first in {
            "will", "may", "mark", "bill", "grace", "hope", "faith", "joy", "rose",
            "april", "june", "august", "frank", "dean", "jack", "art", "rich",
        }
        before = masked[:m.start()].casefold()
        cued = re.search(
            r"(?:mentions?|mentioned|mentioning|about|with|from|by|met|meet|spoke to|"
            r"asked|told|named|courtesy of|regarding|and|or|for|to)\s+$", before
        )
        if ambiguous_first and not cued:
            continue
        if low_first in _AMBIGUOUS_COMMON and low_first not in _CTX_GIVEN_NAMES and not cued:
            continue
        found.append(m.group("full"))

    for m in _SINGLE_CUED_SURNAME_RE.finditer(masked):
        name = m.group("name")
        if name.casefold() not in _AMBIGUOUS_COMMON and name.casefold() not in _STANDALONE_PLACES:
            found.append(name)
            pos = m.end()
            while True:
                cm = re.match(
                    rf"(?:{_HS}+(?:and|or|&){_HS}+|,{_HS}*(?:and{_HS}+)?)(?P<next>{_AMBIGUOUS_TITLE}|{_AMBIGUOUS_ALLCAPS_WORD})(?![\w\]])",
                    masked[pos:],
                )
                if not cm:
                    break
                nxt = cm.group("next")
                if nxt.isupper():
                    if not _is_allcaps_name_word(nxt):
                        break
                elif nxt.casefold() in _AMBIGUOUS_COMMON or nxt.casefold() in _STANDALONE_PLACES:
                    break
                found.append(nxt)
                pos += cm.end()

    for m in _SINGLE_CUED_ALLCAPS_MIXED_RE.finditer(masked):
        name = m.group("name")
        if _is_allcaps_name_word(name):
            found.append(name)
            pos = m.end()
            while True:
                cm = re.match(
                    rf"(?:{_HS}+(?:and|or|&|AND|OR){_HS}+|,{_HS}*(?:and{_HS}+|AND{_HS}+)?)(?P<next>{_AMBIGUOUS_ALLCAPS_WORD}|{_AMBIGUOUS_TITLE})(?![\w\]])",
                    masked[pos:],
                )
                if not cm:
                    break
                nxt = cm.group("next")
                if nxt.isupper():
                    if not _is_allcaps_name_word(nxt):
                        break
                elif nxt.casefold() in _AMBIGUOUS_COMMON or nxt.casefold() in _STANDALONE_PLACES:
                    break
                found.append(nxt)
                pos += cm.end()

    for pattern in (_DITRANS_NAME_RE, _WAITING_NAME_RE, _AS_MENTIONED_NAME_RE, _PAREN_ROLE_NAME_RE, _DEPT_ROLE_NAME_RE, _NAME_FROM_DEPT_SINGLE_RE, _LOOP_NAME_IN_RE):
        for m in pattern.finditer(masked):
            name = m.group("name")
            if _accept_cued_latin_name(name):
                found.append(name)

    for m in _INLINE_ALLCAPS_INITIAL_RE.finditer(masked):
        full, last = m.group("full"), m.group("last")
        if full[0] in {"A", "I"} and full[1:2] not in {".", "．"}:
            continue
        if _is_allcaps_name_word(last):
            found.append(full)

    for m in _SINGLE_CUED_ALLCAPS_RE.finditer(masked):
        name = m.group("name")
        if _is_allcaps_name_word(name):
            found.append(name)
            pos = m.end()
            while True:
                cm = re.match(
                    rf"(?:{_HS}+(?:AND|OR|&){_HS}+|,{_HS}*(?:AND{_HS}+)?)(?P<next>{_AMBIGUOUS_ALLCAPS_WORD})(?![\w\]])",
                    masked[pos:],
                )
                if not cm or not _is_allcaps_name_word(cm.group("next")):
                    break
                found.append(cm.group("next"))
                pos += cm.end()

    for m in re.finditer(
        rf"(?<![\w\[])(?P<name>{_AMBIGUOUS_ALLCAPS_WORD})['’]S(?![\w])", masked
    ):
        name = m.group("name")
        if _is_allcaps_name_word(name):
            found.append(name)

    for m in _ALLCAPS_ACTION_SINGLE_RE.finditer(masked):
        name = m.group("name")
        if _is_allcaps_name_word(name):
            found.append(name)

    for m in _ALLCAPS_VOCATIVE_RE.finditer(masked):
        raw_name = " ".join(m.group("name").split())
        words = raw_name.split()
        if len(words) == 1:
            if _is_allcaps_name_word(words[0]) and words[0].casefold() not in _LOWER_VOCATIVE_STOP:
                found.append(raw_name)
        elif all(_is_allcaps_name_word(w) or w.casefold() in _CTX_GIVEN_NAMES for w in words) and any(
            _is_allcaps_name_word(w) for w in words
        ):
            found.append(raw_name)

    for m in re.finditer(
        rf"(?<![\w\[])(?P<name>{_AMBIGUOUS_TITLE})['’]s(?![\w])", masked
    ):
        name = m.group("name")
        if name.casefold() not in _AMBIGUOUS_COMMON and name.casefold() not in _STANDALONE_PLACES:
            found.append(name)

    def _accept_cn_inline(name: str) -> bool:
        if name in _CN_INLINE_STOP or name in _CN_GENERIC_INDUSTRY_TERMS:
            return False
        if len(name) == 3 and (name[:2] in _CN_INLINE_STOP or name[2] in "后前中内的了过着未没不"):
            return False
        if any(ch in name for ch in "厂库货品板料件司机设备"):
            return False
        if any(name.startswith(w) for w in (
            "我们", "你们", "他们", "客户", "供应", "公司", "工厂", "目前", "现在",
            "如果", "因为", "这个", "那个", "相关", "所有", "全部", "其他", "其它",
            "方向", "方案", "金额", "金属", "黄金", "白色", "高压", "高速", "高温",
            "周末", "周期", "报价", "订单", "图纸", "交期", "采购", "销售", "技术",
        )):
            return False
        return True

    for m in _CN_INLINE_NAME_RE.finditer(masked):
        if m.group("cue") is None and m.group("start") is None:
            continue
        name = m.group("name")
        if _accept_cn_inline(name):
            found.append(name)

    for m in _CN_SHI_ACTION_NAME_RE.finditer(masked):
        name = m.group("name")
        if _accept_cn_inline(name):
            found.append(name)
    return found


_LOWER_STANDALONE_RE = re.compile(
    rf"[{_CTX_LO}]{{2,}}(?:[-'’ʼ][{_CTX_LO}]+)*"
    rf"(?:{_HS}+[{_CTX_LO}]{{2,}}(?:[-'’ʼ][{_CTX_LO}]+)*){{0,2}}"
)
_LOWER_PERSON_CUES = (
    r"mentions|mentioned|spoke with|spoken with|talked with|talked to|"
    r"met with|met|asked|told|emailed|called|contact(?:ed|ing)?|according to|thanks to|courtesy of|"
    r"kindly update|please update|update|tell|inform|notify|let|remind|advise|ping|loop in|copy|include|add|invite|"
    r"thanks|thank|e-?mail|fax|sms|slack|dingtalk|ding\s*talk|teams|skype|telegram|signal|imessage|line|"
    r"reach|mention|bring|introduce|assign|text|wechat|whatsapp|remove|share|help|meet|join|forward|bcc|"
    r"(?:" + _TO_OBJ_VERBS_LO + r")" + _OBJ_TOKENS_LO + _HS + r"+to|"
    r"(?:" + _WITH_OBJ_VERBS_LO + r")" + _OBJ_TOKENS_LO + _HS + r"+with|"
    r"reach(?:ed|ing)? out to|get(?:ting)? back to|copy(?:ing)?|copied|cc(?:'d|ed)?|"
    + _ROLE_NOUN_CUES_LO + r"|"
    r"(?:note|message|email|mail|call|reply|letter|memo|update|feedback|comment|greeting|regards|"
    r"thanks|quote|drawing|file|request|inquiry|enquiry)" + _HS + r"+from|"
    r"(?:quoted|drawn|designed|checked|reviewed|approved|signed|prepared|written|sent|forwarded|"
    r"emailed|handled|managed|created|made|built|provided|submitted|verified|confirmed|requested|"
    r"ordered|updated|revised|edited|drafted|compiled|reported|uploaded|shared|assigned|"
    r"recommended|suggested)" + _HS + r"+by"
)
_LOWER_CUED_PAIR_RE = re.compile(
    rf"(?<![\w])(?:{_LOWER_PERSON_CUES})"
    rf"{_HS}+(?P<first>[{_CTX_LO}]{{2,}}(?:[-'’ʼ][{_CTX_LO}]+)*){_HS}+(?P<last>[{_CTX_LO}]{{2,}}(?:[-'’ʼ][{_CTX_LO}]+)*)(?![\w\]])"
)
_LOWER_CUED_SINGLE_RE = re.compile(
    rf"(?<![\w])(?:{_LOWER_PERSON_CUES})"
    rf"{_HS}+(?P<name>[{_CTX_LO}]{{3,}}(?:[-'’ʼ][{_CTX_LO}]+)*)(?![\w\]])"
)
_LOWER_FROM_DELIM_RE = re.compile(
    rf"(?<![\w])from{_HS}+(?P<name>[{_CTX_LO}]{{3,}}(?:[-'’ʼ][{_CTX_LO}]+)*(?:{_HS}+[{_CTX_LO}]{{3,}}(?:[-'’ʼ][{_CTX_LO}]+)*)?)"
    rf"(?={_HS}*[:;,\r\n]|$)"
)
_LOWER_COORD_NEXT_RE = re.compile(
    rf"(?:{_HS}+(?:and|or|&){_HS}+|,{_HS}*(?:and{_HS}+)?)"
    rf"(?P<name>[{_CTX_LO}]{{3,}}(?:[-'’ʼ][{_CTX_LO}]+)*(?:{_HS}+[{_CTX_LO}]{{3,}}(?:[-'’ʼ][{_CTX_LO}]+)*)?)(?![\w\]])"
)
_LOWER_INITIAL_NAME_RE = re.compile(
    rf"(?<![\w\[])(?P<full>(?P<init>[{_CTX_LO}])(?P<sep>[.．]{_HS}*|{_HS}+)(?P<last>[{_CTX_LO}]{{3,}}(?:[-'’ʼ][{_CTX_LO}]+)*))(?![\w\]])"
)
_LOWER_ACTION_PAIR_RE = re.compile(
    rf"(?<![\w\[])(?P<first>[{_CTX_LO}]{{2,}}){_HS}+(?P<last>[{_CTX_LO}]{{2,}})"
    rf"(?={_HS}+(?:{_CTX_PAST}|{_CTX_PRESENT}|"
    rf"(?:will|would|can|could|should|may|might|has|have|had){_HS}+(?:{_CTX_ACTION}|{_CTX_PAST}))\b)"
)
_LOWER_ACTION_SINGLE_RE = re.compile(
    rf"(?:^|[\r\n.!?]\s+|(?:yesterday|today|earlier|recently|then|also)\s+)"
    rf"(?P<name>[{_CTX_LO}]{{3,}}(?:[-'’ʼ][{_CTX_LO}]+)*)"
    rf"(?={_HS}+(?:{_CTX_PAST}|{_CTX_PRESENT}|"
    rf"(?:will|would|can|could|should|may|might|has|have|had){_HS}+(?:{_CTX_ACTION}|{_CTX_PAST}))\b)"
)
_LOWER_VOCATIVE_RE = re.compile(
    rf"(?:^|[\r\n.!?]\s+)"
    rf"(?P<name>[{_CTX_LO}]{{3,}}(?:[-'’ʼ][{_CTX_LO}]+)*(?:{_HS}+[{_CTX_LO}]{{3,}}(?:[-'’ʼ][{_CTX_LO}]+)*)?)"
    rf"{_HS}*,{_HS}+(?=(?:please|kindly|can|could|would|will|do|did|have|thanks|thank|"
    rf"let|we|i|our|the|attached|enclosed|here|fyi|sorry|hi|hello|hey)\b)"
)
_LOWER_VOCATIVE_STOP = set("""
however meanwhile otherwise therefore furthermore additionally unfortunately fortunately
actually basically generally normally usually currently recently finally initially
originally previously subsequently consequently accordingly alternatively specifically
especially particularly importantly interestingly surprisingly obviously clearly
certainly definitely probably possibly perhaps maybe hopefully ideally overall
anyway besides instead indeed moreover nonetheless nevertheless likewise similarly
first firstly second secondly third thirdly lastly next then now well sure
""".split())


def _uncertain_case_names(text: str, *, include_standalone: bool = True) -> List[str]:
    """Flag uncertain lowercase names in user content so uploads are blocked."""
    found: List[str] = []
    masked = _PLACEHOLDER_RE.sub("\n", text)

    def _collect_coordinated(end_pos: int) -> None:
        pos = end_pos
        while True:
            cm = _LOWER_COORD_NEXT_RE.match(masked, pos)
            if not cm:
                break
            raw = " ".join(cm.group("name").split())
            words = raw.split()
            if len(words) == 1:
                if _is_lower_name_word(words[0]):
                    found.append(words[0])
                    pos = cm.end()
                    continue
            elif _is_lower_name_word(words[0]) and _is_lower_name_word(words[1]):
                found.append(raw)
                pos = cm.end()
                continue
            elif _is_lower_name_word(words[0]):
                found.append(words[0])
                pos = cm.start("name") + len(words[0])
                continue
            break

    for m in _LOWER_INITIAL_NAME_RE.finditer(masked):
        init, sep, last = m.group("init"), m.group("sep"), m.group("last")
        if init in {"a", "i"} and not sep.startswith((".", "．")):
            continue
        if _is_lower_name_word(last):
            found.append(m.group("full"))

    for m in _LOWER_CUED_PAIR_RE.finditer(masked):
        first, last = m.group("first"), m.group("last")
        if _is_lower_name_word(first) and _is_lower_name_word(last):
            found.append(first + " " + last)
            _collect_coordinated(m.end())

    for m in _LOWER_CUED_SINGLE_RE.finditer(masked):
        name = m.group("name")
        if _is_lower_name_word(name):
            found.append(name)
            _collect_coordinated(m.end())

    for m in _LOWER_FROM_DELIM_RE.finditer(masked):
        raw = " ".join(m.group("name").split())
        words = raw.split()
        if len(words) == 1:
            if _is_lower_name_word(words[0]):
                found.append(words[0])
                _collect_coordinated(m.end())
        elif _is_lower_name_word(words[0]) and _is_lower_name_word(words[1]):
            found.append(raw)
            _collect_coordinated(m.end())

    for m in _LOWER_ACTION_PAIR_RE.finditer(masked):
        first, last = m.group("first"), m.group("last")
        if not ((len(first) >= 3 and len(last) >= 3) or first in _STANDALONE_GIVEN_NAMES):
            continue
        if (
            first not in _LOWER_NAME_STOP
            and last not in _LOWER_NAME_STOP
            and first not in _STANDALONE_PLACES
            and last not in _STANDALONE_PLACES
        ):
            found.append(first + " " + last)

    for m in _LOWER_ACTION_SINGLE_RE.finditer(masked):
        name = m.group("name")
        pieces = re.split(r"[-'’ʼ]", name)
        if (
            name not in _LOWER_NAME_STOP
            and name not in _STANDALONE_PLACES
            and not all(p in _LOWER_NAME_STOP for p in pieces)
        ):
            found.append(name)

    for m in _LOWER_VOCATIVE_RE.finditer(masked):
        raw_name = " ".join(m.group("name").split())
        if raw_name in _STANDALONE_PLACES or raw_name in _LOWER_NAME_STOP:
            continue
        words = raw_name.split()
        unknown = [
            w for w in words
            if w not in _LOWER_NAME_STOP
            and w not in _STANDALONE_PLACES
            and not all(p in _LOWER_NAME_STOP for p in re.split(r"[-'’ʼ]", w))
        ]
        if len(words) == 1:
            if unknown and words[0] not in _LOWER_VOCATIVE_STOP:
                found.append(raw_name)
        elif len(unknown) >= 2 or (words[0] in _STANDALONE_GIVEN_NAMES and unknown):
            found.append(raw_name)

    for m in re.finditer(
        rf"(?<![\w\[])(?P<name>[{_CTX_LO}]{{3,}}(?:[-'’ʼ][{_CTX_LO}]+)*)['’]s(?![\w])",
        masked,
    ):
        name = m.group("name")
        if _is_lower_name_word(name):
            found.append(name)

    if include_standalone:
        for raw in re.split(r"[\r\n/]+", masked):
            a, b = _standalone_trim(raw, 0, len(raw))
            seg = raw[a:b].strip()
            if not seg or len(seg) > 80:
                continue
            if not _LOWER_STANDALONE_RE.fullmatch(seg):
                continue
            normalized = " ".join(seg.split())
            if normalized in _STANDALONE_PLACES or normalized in _LOWER_NAME_STOP:
                continue
            words = normalized.split()
            if any(len(w) < 3 for w in words):
                continue
            unknown = [
                w for w in words
                if w not in _LOWER_NAME_STOP
                and w not in _STANDALONE_PLACES
                and not all(p in _LOWER_NAME_STOP for p in re.split(r"[-'’ʼ]", w))
            ]
            if len(words) == 1:
                if unknown:
                    found.append(seg)
            elif len(unknown) >= 2 or (words[0] in _STANDALONE_GIVEN_NAMES and unknown):
                found.append(seg)

    return found


def _ambiguous_name_residuals(text: str) -> List[str]:
    """Flag possible names that the redactor could not confidently remove.

    This only blocks sharing; it does not rewrite ambiguous business text.
    """
    found: List[str] = []
    masked = _PLACEHOLDER_RE.sub(lambda m: "\n", text)
    for raw in re.split(r"[\r\n,;，。；！？!?/|]+|(?<=[a-zà-öø-ÿ]{2})[.．](?=\s|$)", masked):
        a, b = _standalone_trim(raw, 0, len(raw))
        seg = raw[a:b].strip()
        if not seg or len(seg) > 120:
            continue
        normalized = " ".join(seg.casefold().split())
        if normalized in _STANDALONE_PLACES:
            continue
        if _AMBIGUOUS_CN_RE.fullmatch(seg):
            if seg not in _AMBIGUOUS_CN_COMMON and not any(
                ch in seg for ch in "厂库货品板料件司"
            ):
                found.append(seg)
            continue
        if _AMBIGUOUS_LATIN_RE.fullmatch(seg):
            words = [w.rstrip(".．") for w in seg.split()]
            if len(words[-1]) < 2:
                continue
            # A single unknown capitalized word may be a surname.
            unknown = []
            for i, w in enumerate(words):
                low = w.casefold()
                if len(w) == 1:
                    continue
                pieces = re.split(r"[-'’ʼ]", low)
                if low in _AMBIGUOUS_COMMON or all(p in _AMBIGUOUS_COMMON for p in pieces):
                    continue
                unknown.append(w)
            if len(words) == 1:
                if unknown:
                    found.append(seg)
            elif len(unknown) >= 2 or (
                len(words) == 2 and len(words[0]) == 1 and unknown
            ) or (
                len(words) >= 3 and any(len(w) == 1 for w in words[1:-1]) and unknown
            ):
                found.append(seg)
            continue
        if _AMBIGUOUS_ALLCAPS_RE.fullmatch(seg):
            words = [w.rstrip(".．") for w in re.split(r"(?<=[.．])\s*|\s+", seg) if w]
            if len(words[-1]) < 2:
                continue
            unknown = []
            for w in words:
                low = w.casefold()
                if len(w) == 1:
                    continue
                if w in _ALLCAPS_NON_NAME:
                    continue
                pieces = re.split(r"[-'’ʼ]", low)
                if low in _LOWER_NAME_STOP or low in _STANDALONE_PLACES or all(p in _LOWER_NAME_STOP for p in pieces):
                    continue
                unknown.append(w)
            has_wordlike = any(
                len(w) >= 4
                and any(ch in _ALLCAPS_VOWELS for ch in w)
                and any(ch.isalpha() and ch not in _ALLCAPS_VOWELS for ch in w)
                for w in unknown
            )
            if has_wordlike and (
                len(words) == 1
                or len(unknown) >= 2
                or (len(words) == 2 and len(words[0]) == 1 and unknown)
                or (len(words) >= 3 and any(len(w) == 1 for w in words[1:-1]) and unknown)
            ):
                found.append(seg)

    # Names embedded in a sentence: two adjacent capitalized words, neither of
    # which is recognized as ordinary business vocabulary.
    for m in _AMBIGUOUS_INLINE_RE.finditer(masked):
        first, last = m.group("first"), m.group("last")
        phrase = " ".join(m.group("full").casefold().split())
        if phrase in _STANDALONE_PLACES:
            continue
        if last.casefold() in _AMBIGUOUS_COMMON:
            continue
        if first.casefold() in _AMBIGUOUS_COMMON and first.casefold() not in _CTX_GIVEN_NAMES:
            continue
        found.append(m.group("full"))

    for m in _AMBIGUOUS_ALLCAPS_INLINE_RE.finditer(masked):
        first, last = m.group("first"), m.group("last")
        phrase = " ".join(m.group("full").casefold().split())
        if phrase in _STANDALONE_PLACES:
            continue
        low_first, low_last = first.casefold(), last.casefold()
        if last in _ALLCAPS_NON_NAME or low_last in _LOWER_NAME_STOP or low_last in _STANDALONE_PLACES:
            continue
        if not (
            len(last) >= 3
            and any(ch in _ALLCAPS_VOWELS for ch in last)
            and any(ch.isalpha() and ch not in _ALLCAPS_VOWELS for ch in last)
        ):
            continue
        if low_first not in _CTX_GIVEN_NAMES:
            if first in _ALLCAPS_NON_NAME or low_first in _LOWER_NAME_STOP or low_first in _STANDALONE_PLACES:
                continue
            if not (
                len(first) >= 3
                and any(ch in _ALLCAPS_VOWELS for ch in first)
                and any(ch.isalpha() and ch not in _ALLCAPS_VOWELS for ch in first)
            ):
                continue
        found.append(m.group("full"))
    found.extend(_additional_name_candidates(text))
    return found


def _replace_remaining_names(
    redactor: "Redactor",
    text: str,
    *,
    replace_lowercase_standalone: bool = True,
) -> str:
    candidates = sorted(
        set(_ambiguous_name_residuals(text))
        | set(_uncertain_case_names(text, include_standalone=replace_lowercase_standalone)),
        key=lambda x: (-len(x), x),
    )
    if not candidates:
        return text

    def pattern(candidate: str) -> str:
        if all("\u4e00" <= ch <= "\u9fff" for ch in candidate):
            return re.escape(candidate)
        return r"(?<![\w])" + re.escape(candidate) + r"(?![\w])"

    combined = re.compile("|".join(pattern(c) for c in candidates))

    def repl(m: "re.Match[str]") -> str:
        redactor._count("[PERSON]")
        return "[PERSON]"

    out = []
    pos = 0
    for ph in _PLACEHOLDER_RE.finditer(text):
        out.append(combined.sub(repl, text[pos:ph.start()]))
        out.append(ph.group(0))
        pos = ph.end()
    out.append(combined.sub(repl, text[pos:]))
    return "".join(out)


def residual_scan(records: Any, known: Iterable[Tuple[str, str]] = ()) -> List[Dict[str, str]]:
    """Look for identifiers left in exported records.

    Combines the labeling-spec residual patterns, export-specific identifier patterns
    (obfuscated emails, addresses, postcodes, VAT/ID numbers, company suffixes, names after
    contact cues), and any identifier known from the source records (senders, contacts,
    companies, domains, reviewers).
    """
    found: List[Dict[str, str]] = []
    seen = set()

    def add(kind: str, match: str) -> None:
        key = (kind, match.strip().lower())
        if key not in seen:
            seen.add(key)
            found.append({"kind": kind, "match": match.strip()[:80]})

    known_patterns = []
    for literal, placeholder in set(known):
        lit = literal.strip()
        if placeholder == "[PERSON]" and len(lit) == 1 and _is_cjk(lit):
            known_patterns.append((placeholder, lit, re.compile(
                re.escape(lit) + r"(?:[ \u3000]?[\u4e00-\u9fff]|工程师|工|总|经理)"
            )))
            continue
        if len(lit) < 3 or lit.lower() in _KNOWN_STOPWORDS or lit in PLACEHOLDERS:
            continue
        if placeholder == "[COMPANY]" and len(lit) < 4:
            continue
        if placeholder == "[PERSON]":
            pat = _fold_pattern(lit)
            if lit[0].isalnum():
                pat = r"(?<![\w\[])" + pat
            if lit[-1].isalnum():
                pat = pat + r"(?![\w\]])"
            known_patterns.append((placeholder, lit, re.compile(pat, re.IGNORECASE)))
        else:
            known_patterns.append((placeholder, lit, _residual_known_pattern(lit)))

    for s in _walk_strings(records):
        # Structured timestamps are not identifiers: "07:37:02.159727" is not a phone (C2).
        s_no_ts = _ISO_TIMESTAMP_RE.sub(lambda m: " " * len(m.group(0)), s)
        for item in find_residual_identifiers(s_no_ts):
            add(item["kind"], item["match"])
        for m in _PERSON_ANCHOR_RE.finditer(s):
            consumed, surnames_after = _surname_after(s, m.end(), m.group(0))
            if consumed:
                following = s[m.end():m.end() + consumed]
                # A new line that starts with an ordinary business word is not a leftover surname.
                business_next_line = (
                    bool(re.match(r"(?:\r?\n|[ \t]*[;,/][ \t]*)", following))
                    and bool(surnames_after)
                    and all(
                        w.casefold() in _CTX_GENERIC or w.casefold() in _STANDALONE_BUSINESS
                        for w in surnames_after
                    )
                )
                ordinary_adverb = (
                    m.group(0) == "[PERSON]"
                    and len(surnames_after) == 1
                    and surnames_after[0].casefold() in {
                        "somewhere", "anywhere", "everywhere", "elsewhere",
                        "yesterday", "tomorrow", "today", "recently", "again",
                    }
                    and following.strip() == surnames_after[0]
                )
                if not business_next_line and not ordinary_adverb:
                    add("person", s[m.start():m.end() + consumed])
            if m.group(0) == "[PERSON]":
                bm = _SURNAME_BEFORE_RE.search(s[:m.end()])
                if bm and bm.end() == m.end() and _looks_like_surname(bm.group("sur"), capitalized_required=True) \
                        and bm.group("sur").casefold() not in _LABEL_WORDS_NOT_SURNAME:
                    add("person", bm.group(0))
                seg_end = _skip_hs(s, m.end()) + 1
                pm = _SURNAME_BEFORE_PAREN_RE.search(s[:seg_end])
                if pm and pm.end() == seg_end and _looks_like_surname(pm.group("sur"), capitalized_required=True):
                    add("person", pm.group(0))
                wm = _SURNAME_BEFORE_WRAPPED_RE.search(s[:m.end()])
                if wm and wm.end() == m.end() and _looks_like_surname(wm.group("sur"), capitalized_required=True):
                    add("person", wm.group(0))
        for m in _MIDDLE_INITIAL_BETWEEN_RE.finditer(s):
            add("person", m.group(0))
        for m in _ADJACENT_HYPHEN_SURNAME_RE.finditer(s):
            add("person", m.group(0))
        for start, end in _contextual_name_spans(s):
            add("person", s[start:end])
        for m in _SALUTATION_NAME_RE.finditer(s):
            words = m.group(2).split()
            if any(w.casefold() in {"kunde", "kundin", "kunden", "customer"} for w in words):
                continue
            if all(w[0].isupper() for w in words) and not any(
                w.casefold() in _NOT_PERSON_WORDS or w.casefold() in _GENERIC_GREETING_WORDS for w in words
            ):
                add("person", m.group(0))
        for pattern in (_INITIAL_SURNAME_RE, _CN_SURNAME_TITLE_RE, _CN_ROLE_PAREN_RE, _SELF_INTRO_RE,
                        _NAME_HERE_RE, _CN_CITY_COMPANY_RE):
            for m in pattern.finditer(s):
                if pattern is _CN_SURNAME_TITLE_RE and m.group(1) in _CN_NOT_SURNAME_TITLE:
                    continue
                if pattern is _CN_ROLE_PAREN_RE and (m.group(1) in _CN_NOT_PERSON_PAREN or m.group(1)[-1] in "板材管件膜纸布料品样"):
                    continue
                if pattern is _CN_CITY_COMPANY_RE and m.group(1)[2:] in _CN_GENERIC_AFTER_CITY:
                    continue
                if pattern is _NAME_HERE_RE and any(
                    w.casefold() in _GREETING_PHRASE_WORDS for w in m.group(1).split()
                ):
                    continue
                if pattern in (_SELF_INTRO_RE, _NAME_HERE_RE):
                    gi = 2 if pattern is _SELF_INTRO_RE else 1
                    words = [w.casefold() for w in m.group(gi).split()]
                    if any(w in _NOT_PERSON_WORDS or w in _GENERIC_GREETING_WORDS or w in _NOT_SURNAME_EXTRA for w in words):
                        continue
                    if pattern is _SELF_INTRO_RE and not (
                        _intro_candidate_is_person(m.group(2)) or _intro_candidate_is_initial_person(m.group(2))
                    ):
                        continue
                add("company" if pattern is _CN_CITY_COMPANY_RE else "person", m.group(0))
        for m in _AT_MENTION_RE.finditer(s):
            name = m.group("name")
            if name.startswith("[") or name in _CN_NOT_PERSON or name in _CN_INLINE_STOP:
                continue
            if all("\u4e00" <= ch <= "\u9fff" for ch in name):
                if name[0] not in _CTX_CN_SURNAMES:
                    continue
            elif name.casefold() in _NOT_PERSON_WORDS:
                continue
            add("person", m.group(0))
        for m in _INLINE_SIGNOFF_NAME_RE.finditer(s):
            rest = m.group(2).strip()
            words = rest.replace(",", " ").split()
            if rest.startswith("[PERSON]"):
                continue
            if words and not rest.startswith("[SIGNATURE]") and (words[0].startswith("[PERSON]") or words[0][0].isupper()) \
                    and words[0].lower().strip(",.") not in _NOT_PERSON_WORDS and len(words) <= 8 \
                    and not (len(words) == 1 and words[0].lower().strip(",.") in _SIGNOFF_WORDS):
                add("signature", rest)
        # Placeholders such as [PERSON] or [ADDRESS] are not identifiers.
        masked = _PLACEHOLDER_RE.sub(lambda m: " " * len(m.group(0)), s_no_ts)
        for kind, pattern in _RESIDUAL_PATTERNS:
            for m in pattern.finditer(masked):
                if pattern is _CITY_POSTCODE_RE and m.group(0).split()[0].strip(",").lower() in _NOT_CITY_WORDS:
                    continue
                if pattern is _CN_COMPANY_RE and _cn_company_is_generic(m.group(0)):
                    continue
                if pattern is _CN_COMPANY_TAIL_RE and _cn_company_tail_is_generic(m.group(0)):
                    continue
                if pattern is _CN_PERSON_TITLE_RE:
                    name = m.group("name")
                    if (
                        name in _CN_NOT_PERSON
                        or name in _CN_INLINE_STOP
                        or name in _CN_GENERIC_INDUSTRY_TERMS
                        or name[0] not in _CTX_CN_SURNAMES
                    ):
                        continue
                if kind == "phone":
                    g = m.group(0)
                    if _digit_count(g) < 7 or _digit_count(g) > 16 or _DATE_LIKE_RE.match(g):
                        continue
                    if _IP_RE.fullmatch(g.strip()):
                        continue
                    if re.fullmatch(r"\s*(?:19|20)\d{2}\s+\d{1,2}\s+\d{1,2}\s*", g):
                        continue  # a date written with spaces, not a phone
                    if _NON_PHONE_BEFORE_RE.search(masked[max(0, m.start() - 16): m.start()]):
                        continue
                add(kind, m.group(0))
        # Use the unmasked lines: masking "Best, [SIGNATURE]" to "Best," made a same-line
        # signature look like a sign-off whose name is on the next line.
        orig_lines = s_no_ts.split("\n")
        for i, line in enumerate(orig_lines):
            rest = [l for l in orig_lines[i + 1:] if l.strip()]
            if "[SIGNATURE]" in line:
                continue
            if rest and (_SIGNOFF_RE.match(line) or _SIGNOFF_TAIL_RE.search(line)) and not rest[0].strip().startswith("[SIGNATURE"):
                if "[SIGNATURE]" not in "\n".join(rest):
                    add("signature", rest[0])
                break
        for kind, pattern in _RESIDUAL_NAME_AFTER_CUE:
            for m in pattern.finditer(masked):
                if pattern is _NAME_FROM_DEPT_RE and not all(w[0].isupper() for w in m.group(1).split()):
                    continue  # same rule as redaction: "contact us at sales" is not a name
                name = m.group(m.lastindex or 0)
                gi = m.lastindex or 0
                # If a placeholder (already redacted email, phone, ...) sits between the cue and
                # the following word, that word is not the cued name ("Contact: [EMAIL]\nreach me").
                if "[" in s[m.start(): m.start(gi)]:
                    continue
                toks = name.split()
                while toks and toks[-1].lower().strip(".,;:") in _NOT_PERSON_WORDS | _GENERIC_GREETING_WORDS:
                    toks.pop()
                if not toks or any(t in _CN_NOT_PERSON for t in toks):
                    continue
                if pattern in (_CN_PERSON_LABEL_RE, _CN_COMPANY_PERSON_RE):
                    compact = "".join(toks)
                    if (
                        compact in _CN_NOT_PERSON
                        or compact in _CN_INLINE_STOP
                        or compact in _CN_GENERIC_INDUSTRY_TERMS
                        or compact.startswith(("已", "打", "要", "请", "发", "回", "拉", "加", "过", "来", "抄", "寄", "催", "等", "看", "转", "告", "提", "通", "未", "没", "不", "留", "收"))
                    ):
                        continue
                # "Sender: unknown", "Sender: none": not a person.
                if name.strip().casefold().strip(".,;:") in _NOT_A_LABELLED_NAME or \
                        " ".join(toks).casefold().strip(".,;:") in _NOT_A_LABELLED_NAME:
                    continue
                words = [w.lower().strip(".,;:") for w in toks]
                if any(w in _NOT_PERSON_WORDS or w in _GENERIC_GREETING_WORDS for w in words):
                    continue
                if not any(len(w) >= 2 for w in words) and not (
                    pattern is _CN_PERSON_LABEL_RE and len(toks) >= 2 and all(_is_cjk(t) for t in toks)
                ):
                    continue  # "联系人：王 强": single-character tokens separated by a space
                add(kind, m.group(0)[: m.group(0).rfind(toks[-1]) + len(toks[-1])] if toks[-1] in m.group(0) else m.group(0))
        for candidate in _ambiguous_name_residuals(s_no_ts):
            add("possible_person", candidate)
        for m in _COMPANY_INTRO_RE.finditer(s_no_ts):
            cue = m.group(1).strip().casefold()
            cand = m.group(2)
            if cand[-1:] in ".．" and not re.search(r"(?i)(?:ltd|inc|co|corp|llc|gmbh)\.$", cand):
                cand = cand[:-1]
            if _intro_candidate_is_person(cand) or _intro_candidate_is_initial_person(cand):
                add("possible_person", cand)
        for placeholder, lit, pattern in known_patterns:
            if pattern.search(masked):
                add("known_" + placeholder.strip("[]").lower(), lit)
    # Lowercase and uppercase standalone values are ambiguous. Check user content,
    # not system metadata such as "paste", "heuristic", or "unreviewed".
    def content_strings(v: Any, allow_standalone: bool = True) -> Iterable[Tuple[str, bool]]:
        if isinstance(v, str):
            yield (v, allow_standalone)
        elif isinstance(v, list):
            for item in v:
                yield from content_strings(item, allow_standalone)
        elif isinstance(v, dict):
            for key, item in v.items():
                if key in {"input", "structured_input"} and isinstance(item, dict):
                    yield from content_strings(item.get("subject"), True)
                    yield from content_strings(item.get("body"), True)
                elif key in {"subject", "body", "note"}:
                    yield from content_strings(item, True)
                elif key in _QUOTE_TEMPLATE_KEYS:
                    continue
                elif isinstance(item, (dict, list)):
                    yield from content_strings(item, allow_standalone)

    for content, allow_standalone in content_strings(records):
        for candidate in _uncertain_case_names(
            _ISO_TIMESTAMP_RE.sub(" ", content),
            include_standalone=allow_standalone,
        ):
            add("possible_person", candidate)
    return found


def make_document(
    source: str,
    records: List[Dict[str, Any]],
    counts: Dict[str, int],
    known: Iterable[Tuple[str, str]] = (),
) -> Dict[str, Any]:
    residual = residual_scan(records, known)
    return {
        "export_format": EXPORT_FORMAT,
        "spec_version": SPEC_VERSION,
        "source": source,
        "deidentified": not residual,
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
            "patterns": (
                "jev.labeling.find_residual_identifiers plus export checks for obfuscated emails, "
                "addresses and postcodes, phone formats, VAT/ID numbers, company suffixes, names after "
                "contact cues, signature blocks, and identifiers known from the source records"
            ),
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
    if out.is_symlink():
        # Includes a dangling symlink: refuse with a clear error instead of a raw FileExistsError (L2).
        raise ConsentError(f"Export output is a symbolic link: {out}. Choose a new file name.")
    if out.exists():
        raise ConsentError(f"Export output already exists: {out}. Choose a new file name.")
    return out


def write_document(out: Path, doc: Dict[str, Any]) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.is_symlink():
        raise ConsentError(f"Export output is a symbolic link: {out}. Choose a new file name.")
    try:
        fd = os.open(str(out), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise ConsentError(f"Export output already exists: {out}. Choose a new file name.") from None
    except IsADirectoryError:
        raise ConsentError(f"Export output is a directory: {out}. Choose a file name.") from None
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
