"""确定性邮件解析器（Stage 2，零 AI 参与）。

支持三种输入渠道：
1. 手动文本输入（支持结构化字段覆盖 + 原始邮件文本自动拆解）
2. RFC 5322 .eml 文件上传（Python 标准库 email.policy.default）
3. .csv 批量导入（支持中英双语与常见 CRM 表头映射，单行失败不阻塞整批）
"""

from __future__ import annotations

import csv
import email
import hashlib
import io
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email import policy
from email.header import decode_header
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any

from jev.attachments import AttachmentPart

FREE_EMAIL_DOMAINS: frozenset[str] = frozenset({
    "gmail.com",
    "googlemail.com",
    "outlook.com",
    "hotmail.com",
    "live.com",
    "msn.com",
    "yahoo.com",
    "yahoo.co.uk",
    "yahoo.co.jp",
    "icloud.com",
    "me.com",
    "mac.com",
    "qq.com",
    "foxmail.com",
    "163.com",
    "126.com",
    "yeah.net",
    "sina.com",
    "sina.cn",
    "sohu.com",
    "aliyun.com",
    "139.com",
    "protonmail.com",
    "proton.me",
    "aol.com",
    "mail.com",
    "gmx.com",
    "gmx.de",
    "yandex.com",
    "yandex.ru",
    "zoho.com",
})

__EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_LABEL = r"(?:Tel|Telephone|Phone|Mob|Mobile|Cell|WhatsApp|电话|手机|座机)"
_PHONE_RE = re.compile(
    r"(?P<label>" + _PHONE_LABEL + r"[:：\s]*)?"
    # 允许北美式空格/括号写法，如 "+1 555 0199"、"+1 (555) 123-4567"、"(555) 123 4567"；
    # 位数校验（7–16 位）与日期排除在 extract_phone 中完成。
    # 数字组之间的分隔符只允许同一行内的空白（不含换行），避免把上一行末尾的编号与下一行的电话拼成一个候选。
    r"(?P<num>(?:\+?\d{1,3}(?:[^\S\r\n]|[-.])?)?(?:\(\d{1,4}\)(?:[^\S\r\n]|[-.])?)?\d{2,4}(?:(?:[^\S\r\n]|[-.])?\d{2,4}){1,3})"
)
_COMPANY_LINE_RE = re.compile(
    r"(?:^|\n)\s*(?:Company|Organization|Firm|公司(?:名称)?|单位)[:：]\s*([^\n]{2,120})",
    re.IGNORECASE,
)
_COMPANY_SUFFIX_RE = re.compile(
    r"^([A-Z0-9\u4e00-\u9fff][^\n]{1,90}?"
    r"(?:Co\.,?\s*Ltd\.?|Ltd\.?|Limited|Inc\.?|Corp\.?|Corporation|LLC|GmbH|AG|S\.A\.|S\.r\.l\.|"
    r"B\.V\.|N\.V\.|Pty\s*Ltd|Manufacturing|Machinery|Industries|Industrial|Engineering|"
    r"Precision|Group|Systems|Equipment|有限公司|股份有限公司|机械厂|制造厂|工业集团))$",
    re.IGNORECASE,
)
_HEADER_LINE_RE = re.compile(
    r"^(From|Sender|Subject|Date|Sent|Message-ID|Company|Phone|Tel|To|Reply-To)[:：]\s*(.*)$",
    re.IGNORECASE,
)


class _HTMLTextExtractor(HTMLParser):
    """安全剥离 HTML 标签与 script/style 内容，提取纯文本。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in {"script", "style", "head"}:
            self._skip_depth += 1
        elif lower in {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4"} and self._skip_depth == 0:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if lower in {"script", "style", "head"} and self._skip_depth > 0:
            self._skip_depth -= 1
        elif lower in {"p", "div", "li", "tr"} and self._skip_depth == 0:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._chunks.append(data)

    def get_text(self) -> str:
        raw = "".join(self._chunks)
        lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.splitlines()]
        collapsed: list[str] = []
        for line in lines:
            if not line and (not collapsed or not collapsed[-1]):
                continue
            collapsed.append(line)
        return "\n".join(collapsed).strip()


def html_to_plain_text(html_text: str) -> str:
    parser = _HTMLTextExtractor()
    parser.feed(html_text)
    parser.close()
    return parser.get_text()


def is_free_email_domain(domain: str) -> bool:
    return domain.strip().lower() in FREE_EMAIL_DOMAINS


def normalize_email(raw_email: str) -> str:
    return raw_email.strip().lower()


def extract_domain(email_addr: str) -> str:
    normalized = normalize_email(email_addr)
    if "@" not in normalized:
        return ""
    return normalized.rsplit("@", 1)[1].strip()


def compute_content_hash(sender_email: str, subject: str, body_text: str) -> str:
    """SHA-256(normalized_email + normalized_subject + normalized_body)。"""
    norm_email = normalize_email(sender_email)
    norm_subject = re.sub(r"\s+", " ", (subject or "").strip()).lower()
    norm_body = re.sub(r"\s+", " ", (body_text or "").strip()).lower()
    canonical = f"{norm_email}\n{norm_subject}\n{norm_body}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_timestamp_utc(value: str | datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    text = str(value).strip()
    if not text:
        return datetime.now(timezone.utc)
    try:
        iso_text = text[:-1] + "+00:00" if text.endswith("Z") else text
        dt = datetime.fromisoformat(iso_text)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
        if dt is not None:
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return datetime.now(timezone.utc)


# 数字前面紧邻的“非电话”标签：HS 编码、零件号、价格、订单号、数量、发票号、税号、DUNS、运单号、IBAN 等。
# 允许 "H.S." / "H. S." 这类带点写法，以及标签与数字之间的国家/承运商前缀（如 "IBAN DE89"、"1Z 999"）。
_NON_PHONE_CONTEXT_RE = re.compile(
    r"(?:"
    r"h\.?\s*s\.?(?:[\s\-]*(?:codes?|编码))?|harmonized(?:\s+system)?|tariffs?(?:\s*codes?)?|customs(?:\s*codes?)?|"
    r"海关编码|商品编码|税号|"
    r"parts?[\s\-]*(?:numbers?|no\.?|nr\.?|#)?|p/n|items?[\s\-]*(?:no\.?|numbers?|#)|sku(?:\s*(?:no\.?|number|#))?|"
    r"drawings?[\s\-]*(?:no\.?|numbers?)?|图号|料号|件号|serial(?:\s*no\.?)?|s/n|models?|型号|"
    r"prices?|价格|单价|amounts?|total|budget|costs?|usd|eur|cny|rmb|[$€¥£]|"
    r"orders?(?:\s*(?:no\.?|number|#))?|订单|p\.?o\.?(?:\s*(?:no\.?|number|#))?|purchase\s+order|"
    r"qty|quantity|数量|invoices?(?:\s*(?:no\.?|number|#))?|发票|ref(?:erence)?(?:\s*no\.?)?|batch|lot|"
    r"vat(?:\s*(?:reg\.?|registration))?(?:\s*(?:no\.?|number|id|#))?|duns(?:\s*(?:no\.?|number|#))?|"
    r"eori(?:\s*(?:no\.?|number|#))?|tracking(?:\s*(?:no\.?|number|id|#))?|awb(?:\s*(?:no\.?|number|#))?|"
    r"waybill(?:\s*(?:no\.?|number|#))?|iban|运单号|快递单号"
    r")"
    r"\s*(?:[:：#.\-]|no\.?|number)?"
    # 标签与数字之间可夹一个短的字母/数字前缀，如国家代码 "DE"、UPS 前缀 "1Z"。
    r"(?:\s+(?=[A-Za-z0-9]{1,3}(?![A-Za-z0-9]))(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{1,3})?"
    r"\s*$",
    re.IGNORECASE,
)


def _looks_like_non_phone_grouping(candidate: str) -> bool:
    """仅用空格或点分组、且分组形态不像电话号码时返回 True。

    空格分组：
    - 首组为 4 位及以上：如订单号/发票号/图号 "1234 5678"、"8466 93 9600"；
      但以 0 开头、共 10–15 位的号码保留，如英国 "0207 946 0958"、深圳 "0755 1234 5678"、
      "00" 开头的国际写法 "0044 20 7946 0958"（N1-b）；
    - 千位分隔写法：首组 1–3 位，其余各组均为 3 位，如 "1 250 000"；
    - 所有组都少于 3 位：如零件号 "12 34 56 78"。
    点分组：
    - 海关编码形态 4.2.4（"8466.93.9600"）或 2.2.2.2（"12.34.56.78"）。
    """
    groups = re.findall(r"\d+", candidate)
    if len(groups) < 2:
        return False
    separators = re.findall(r"[^\d+]+", candidate)
    if all(sep.strip() == "" for sep in separators):
        if len(groups[0]) >= 4:
            digits = "".join(groups)
            if groups[0].startswith("0") and 10 <= len(digits) <= 15:
                return False
            return True
        if all(len(g) == 3 for g in groups[1:]):
            return True
        if all(len(g) < 3 for g in groups):
            return True
        return False
    if all(sep == "." for sep in separators):
        shape = tuple(len(g) for g in groups)
        if shape in {(4, 2, 4), (2, 2, 2, 2)}:
            return True
    return False


def extract_phone(text: str) -> str | None:
    if not text:
        return None
    for match in _PHONE_RE.finditer(text):
        candidate = match.group("num").strip()
        digits = re.sub(r"\D", "", candidate)
        if 7 <= len(digits) <= 16:
            if re.fullmatch(r"20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}", candidate):
                continue
            if re.fullmatch(r"\d{1,2}[-/.]\d{1,2}[-/.]20\d{2}", candidate):
                continue
            # 有电话标签、以 + 开头或含括号的，视为明确的电话写法；
            # 其余候选若紧跟非电话标签，或分组形态不像电话，则跳过并继续找后面的号码。
            strong = bool(match.group("label")) or candidate.startswith("+") or "(" in candidate
            if not strong:
                before = text[max(0, match.start("num") - 40) : match.start("num")]
                if _NON_PHONE_CONTEXT_RE.search(before):
                    continue
                if _looks_like_non_phone_grouping(candidate):
                    continue
            return candidate
    return None


def extract_company_name(
    explicit_company: str | None,
    body_text: str,
    sender_domain: str,
    is_free_email: bool,
) -> tuple[str | None, str]:
    """返回 (company_name, source)，source 为 explicit / signature / domain_candidate / none。"""
    if explicit_company and explicit_company.strip():
        return explicit_company.strip()[:255], "explicit"

    if body_text:
        m = _COMPANY_LINE_RE.search(body_text)
        if m:
            found = m.group(1).strip(" \t\r\n-—|")
            if found:
                return found[:255], "signature"

        lines = [line.strip() for line in body_text.splitlines() if line.strip()]
        for line in lines[-12:]:
            if "@" in line or "http" in line.lower():
                continue
            sm = _COMPANY_SUFFIX_RE.match(line)
            if sm:
                return sm.group(1).strip()[:255], "signature"

    if sender_domain and not is_free_email:
        stem = sender_domain.split(".")[0]
        if stem:
            candidate = re.sub(r"[-_]+", " ", stem).strip().title()
            if candidate:
                return candidate[:255], "domain_candidate"

    return None, "none"


def decode_rfc2047_header(value: str) -> str:
    """解码 RFC 2047 编码词（=?charset?B/Q?...?=）；无法解码时原样返回。"""
    if not value or "=?" not in value:
        return value
    try:
        parts = decode_header(value)
        out: list[str] = []
        for data, charset in parts:
            if isinstance(data, bytes):
                try:
                    out.append(data.decode(charset or "ascii", errors="replace"))
                except LookupError:
                    out.append(data.decode("utf-8", errors="replace"))
            else:
                out.append(data)
        return "".join(out).strip() or value
    except Exception:
        return value


def _extract_email_and_name(from_value: str | None, body_text: str) -> tuple[str | None, str | None]:
    name: str | None = None
    addr: str | None = None
    if from_value:
        parsed_name, parsed_addr = parseaddr(from_value)
        if parsed_addr and __EMAIL_RE.fullmatch(parsed_addr.strip()):
            addr = normalize_email(parsed_addr)
            name = parsed_name.strip().strip('"') or None
        else:
            m = __EMAIL_RE.search(from_value)
            if m:
                addr = normalize_email(m.group(0))
                possible_name = from_value.replace(m.group(0), "").strip(" <>\"'()")
                name = possible_name or None
    if not addr and body_text:
        m = __EMAIL_RE.search(body_text)
        if m:
            addr = normalize_email(m.group(0))
    return name, addr


def _clean_body_text(text: str) -> str:
    if not text:
        return ""
    stripped = text.strip()
    lower = stripped.lower()
    if "<html" in lower or "<body" in lower or ("<p>" in lower and "</p>" in lower):
        return html_to_plain_text(stripped)
    lines = [line.rstrip() for line in stripped.splitlines()]
    return "\n".join(lines).strip()


@dataclass
class ParsedEmail:
    sender_name: str | None
    sender_email: str
    sender_domain: str
    is_free_email: bool
    company_name: str | None
    company_name_source: str
    phone: str | None
    subject: str
    body_text: str
    received_at: datetime
    message_id: str | None
    attachments_meta: list[dict[str, Any]] = field(default_factory=list)
    raw_content: str = ""
    content_hash: str = ""
    # 与 attachments_meta 一一对应的附件字节，只在导入时供内容提取使用，不入库。
    attachment_parts: list[AttachmentPart] = field(default_factory=list, repr=False)


class EmailParseError(ValueError):
    """输入缺少必要字段或格式不可解析。"""


def parse_manual_text(
    raw_email_text: str = "",
    *,
    sender_name: str | None = None,
    sender_email: str | None = None,
    company_name: str | None = None,
    phone: str | None = None,
    subject: str | None = None,
    received_at: str | datetime | None = None,
    message_id: str | None = None,
) -> ParsedEmail:
    """解析手动粘贴的邮件文本，支持结构化字段显式覆盖。"""
    raw = raw_email_text or ""
    headers: dict[str, str] = {}
    body_lines: list[str] = []
    in_headers = True

    last_header: str | None = None
    for line in raw.splitlines():
        if in_headers:
            if headers and last_header and line[:1] in (" ", "\t") and line.strip():
                # RFC 5322 折行头部：续行并入上一个头部
                headers[last_header] = (headers[last_header] + " " + line.strip()).strip()
                continue
            if not line.strip():
                if headers:
                    in_headers = False
                    continue
                continue
            m = _HEADER_LINE_RE.match(line.strip())
            if m:
                key = m.group(1).lower()
                headers[key] = m.group(2).strip()
                last_header = key
                continue
            in_headers = False
            body_lines.append(line)
        else:
            body_lines.append(line)

    if headers:
        # 粘贴的原始邮件源码可能含 RFC 2047 编码头部（如 =?utf-8?B?...?=），解码后再使用；
        # raw_content 仍保留原文。
        headers = {k: decode_rfc2047_header(v) for k, v in headers.items()}

    body_raw = "\n".join(body_lines).strip() if headers else raw.strip()
    body_text = _clean_body_text(body_raw)

    from_header = headers.get("from") or headers.get("sender")
    parsed_name, parsed_email = _extract_email_and_name(from_header, body_text)

    final_email = normalize_email(sender_email) if sender_email and sender_email.strip() else parsed_email
    if not final_email or not __EMAIL_RE.fullmatch(final_email):
        raise EmailParseError("缺少有效发件人邮箱（sender_email）。")

    if not body_text:
        raise EmailParseError("邮件正文（body_text）不能为空。")

    final_name = sender_name.strip() if sender_name and sender_name.strip() else parsed_name
    if final_name:
        final_name = decode_rfc2047_header(final_name)
    final_subject = (
        subject.strip()
        if subject and subject.strip()
        else (headers.get("subject") or "(No Subject)").strip()
    )
    final_subject = decode_rfc2047_header(final_subject)
    domain = extract_domain(final_email)
    free = is_free_email_domain(domain)

    explicit_company = company_name or headers.get("company")
    final_company, company_source = extract_company_name(explicit_company, body_text, domain, free)

    explicit_phone = phone or headers.get("phone") or headers.get("tel")
    final_phone = explicit_phone.strip() if explicit_phone and explicit_phone.strip() else extract_phone(body_text)

    final_received_at = parse_timestamp_utc(received_at or headers.get("date") or headers.get("sent"))
    raw_mid = message_id or headers.get("message-id")
    final_mid = raw_mid.strip() if raw_mid and raw_mid.strip() else None

    if not raw:
        raw = json.dumps(
            {
                "sender_name": final_name,
                "sender_email": final_email,
                "company_name": final_company,
                "phone": final_phone,
                "subject": final_subject,
                "body_text": body_text,
            },
            ensure_ascii=False,
        )

    return ParsedEmail(
        sender_name=final_name,
        sender_email=final_email,
        sender_domain=domain,
        is_free_email=free,
        company_name=final_company,
        company_name_source=company_source,
        phone=final_phone,
        subject=final_subject[:500],
        body_text=body_text,
        received_at=final_received_at,
        message_id=final_mid,
        attachments_meta=[],
        raw_content=raw,
        content_hash=compute_content_hash(final_email, final_subject, body_text),
    )


def parse_eml_bytes(raw_bytes: bytes, *, filename: str | None = None) -> ParsedEmail:
    """使用 Python 标准库解析 RFC 5322 .eml 文件，保留原始文本与附件名列表。"""
    if not raw_bytes or not raw_bytes.strip():
        raise EmailParseError("EML 文件为空。")

    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        raw_text = raw_bytes.decode("utf-8", errors="replace")

    try:
        msg = email.message_from_bytes(raw_bytes, policy=policy.default)
    except Exception as exc:  # pragma: no cover
        raise EmailParseError(f"无法解析 EML 文件: {exc}") from exc

    plain_parts: list[str] = []
    html_parts: list[str] = []
    attachments: list[dict[str, Any]] = []
    parts: list[AttachmentPart] = []

    if msg.is_multipart():
        for part in msg.walk():
            if part.is_multipart():
                continue
            disposition = (part.get_content_disposition() or "").lower()
            att_filename = part.get_filename()
            content_type = (part.get_content_type() or "application/octet-stream").lower()
            if disposition == "attachment" or att_filename:
                payload = part.get_payload(decode=True) or b""
                attachments.append(
                    {
                        "filename": att_filename or "unnamed_attachment",
                        "content_type": content_type,
                        "size": len(payload),
                    }
                )
                parts.append(AttachmentPart(att_filename or "", payload))
                continue
            try:
                content = part.get_content()
            except Exception:
                payload = part.get_payload(decode=True) or b""
                charset = part.get_content_charset() or "utf-8"
                content = payload.decode(charset, errors="replace")
            if not isinstance(content, str):
                continue
            if content_type == "text/plain":
                plain_parts.append(content)
            elif content_type == "text/html":
                html_parts.append(content)
    else:
        content_type = (msg.get_content_type() or "text/plain").lower()
        try:
            content = msg.get_content()
        except Exception:
            payload = msg.get_payload(decode=True) or b""
            charset = msg.get_content_charset() or "utf-8"
            content = payload.decode(charset, errors="replace")
        if isinstance(content, str):
            if content_type == "text/html":
                html_parts.append(content)
            else:
                plain_parts.append(content)

    if plain_parts:
        body_text = "\n".join(p.strip() for p in plain_parts if p and p.strip()).strip()
    elif html_parts:
        body_text = "\n".join(html_to_plain_text(h) for h in html_parts if h and h.strip()).strip()
    else:
        body_text = ""

    from_hdr = str(msg.get("From") or msg.get("Sender") or "")
    parsed_name, parsed_email = _extract_email_and_name(from_hdr, body_text)
    if not parsed_email:
        raise EmailParseError("EML 文件缺少有效发件人邮箱（From）。")
    if not body_text:
        raise EmailParseError("EML 文件正文为空。")

    subject = str(msg.get("Subject") or "(No Subject)").strip() or "(No Subject)"
    received_at = parse_timestamp_utc(str(msg.get("Date") or "") or None)
    raw_mid = str(msg.get("Message-ID") or "").strip() or None

    domain = extract_domain(parsed_email)
    free = is_free_email_domain(domain)
    company_name, company_source = extract_company_name(None, body_text, domain, free)
    phone = extract_phone(body_text)

    return ParsedEmail(
        sender_name=parsed_name,
        sender_email=parsed_email,
        sender_domain=domain,
        is_free_email=free,
        company_name=company_name,
        company_name_source=company_source,
        phone=phone,
        subject=subject[:500],
        body_text=body_text,
        received_at=received_at,
        message_id=raw_mid,
        attachments_meta=attachments,
        raw_content=raw_text,
        content_hash=compute_content_hash(parsed_email, subject, body_text),
        attachment_parts=parts,
    )


_CSV_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "sender_email": ("sender_email", "email", "sender", "from_email", "from", "contact_email", "邮箱", "发件人邮箱", "电子邮件"),
    "sender_name": ("sender_name", "name", "from_name", "contact_name", "full_name", "发件人", "发件人姓名", "联系人", "姓名"),
    "company_name": ("company_name", "company", "organization", "account", "公司", "公司名称", "客户公司"),
    "phone": ("phone", "tel", "telephone", "mobile", "phone_number", "电话", "联系电话", "手机"),
    "subject": ("subject", "title", "email_subject", "主题", "邮件主题", "标题"),
    "body_text": ("body_text", "body", "content", "message", "email_body", "raw_email_text", "正文", "邮件正文", "内容", "询盘内容"),
    "received_at": ("received_at", "date", "sent_at", "timestamp", "created_at", "时间", "接收时间", "日期"),
    "message_id": ("message_id", "msg_id", "email_id", "邮件id"),
}


def _normalize_header(name: str) -> str:
    return re.sub(r"[\s\-]+", "_", (name or "").strip().lower())


def _resolve_csv_columns(fieldnames: list[str]) -> dict[str, str]:
    normalized_map = {_normalize_header(f): f for f in fieldnames if f is not None}
    resolved: dict[str, str] = {}
    for canonical, aliases in _CSV_FIELD_ALIASES.items():
        for alias in aliases:
            key = _normalize_header(alias)
            if key in normalized_map:
                resolved[canonical] = normalized_map[key]
                break
    return resolved


@dataclass
class CsvRowResult:
    row_number: int
    parsed: ParsedEmail | None = None
    error: str | None = None


def parse_csv_bytes(raw_bytes: bytes, *, max_rows: int = 1000) -> list[CsvRowResult]:
    """解析 CSV 批量文件。单行失败记录错误，不阻塞其余行。"""
    if not raw_bytes or not raw_bytes.strip():
        raise EmailParseError("CSV 文件为空。")

    text: str | None = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw_bytes.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw_bytes.decode("utf-8", errors="replace")

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise EmailParseError("CSV 缺少表头。")

    col_map = _resolve_csv_columns(list(reader.fieldnames))
    results: list[CsvRowResult] = []

    for idx, row in enumerate(reader, start=1):
        if idx > max_rows:
            raise EmailParseError(f"CSV 行数超过单批上限（最大 {max_rows} 行）。")
        raw_row_json = json.dumps(row, ensure_ascii=False)
        try:
            raw_body = (row.get(col_map["body_text"]) if "body_text" in col_map else "") or ""
            sender_email = (row.get(col_map["sender_email"]) if "sender_email" in col_map else None) or None
            sender_name = (row.get(col_map["sender_name"]) if "sender_name" in col_map else None) or None
            company_name = (row.get(col_map["company_name"]) if "company_name" in col_map else None) or None
            phone = (row.get(col_map["phone"]) if "phone" in col_map else None) or None
            subject = (row.get(col_map["subject"]) if "subject" in col_map else None) or None
            received_at = (row.get(col_map["received_at"]) if "received_at" in col_map else None) or None
            message_id = (row.get(col_map["message_id"]) if "message_id" in col_map else None) or None

            if sender_email and "<" in sender_email and ">" in sender_email:
                n2, e2 = _extract_email_and_name(sender_email, "")
                sender_email = e2
                if not sender_name and n2:
                    sender_name = n2

            parsed = parse_manual_text(
                raw_body,
                sender_name=sender_name,
                sender_email=sender_email,
                company_name=company_name,
                phone=phone,
                subject=subject,
                received_at=received_at,
                message_id=message_id,
            )
            parsed.raw_content = raw_row_json
            results.append(CsvRowResult(row_number=idx, parsed=parsed))
        except EmailParseError as exc:
            results.append(CsvRowResult(row_number=idx, error=str(exc)))

    return results
