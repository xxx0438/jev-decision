"""Batch loader and writer for JSON, JSONL, and CSV inquiry/CRM records."""

from __future__ import annotations

import csv
import io
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Tuple

from .attachments import AttachmentPart
from .validation import JevValidationError

from .engine import JevEngine

# Map common English + HubSpot bilingual + Machineryline CSV headers into inquiry_triage fields
CSV_EMAIL_MAP: Dict[str, str] = {
    "subject": "subject",
    "email_subject": "subject",
    "邮件主题": "subject",
    "body": "body",
    "email_body": "body",
    "message": "body",
    "邮件正文": "body",
    "sender": "sender",
    "from": "sender",
    "sender_email": "sender",
    "email": "sender",
    "公开邮箱 email": "sender",
    "received_at": "received_at",
    "date": "received_at",
    "attachments": "attachments",
}

CSV_CRM_MAP: Dict[str, str] = {
    "company": "company",
    "company name": "company",
    "公司名称 company name": "company",
    "公司名": "company",
    "industry": "industry",
    "行业 industry": "industry",
    "品类": "industry",
    "country": "country",
    "location": "country",
    "所在地": "country",
    "stage": "stage",
    "follow-up status": "stage",
    "跟进状态 follow-up status": "stage",
    "notes": "notes",
    "business_note": "notes",
    "备注": "notes",
    "主营产品": "notes",
    "last_contact": "last_contact",
    "website": "website",
    "官网 website url": "website",
    "官网": "website",
    "source": "source",
    "来源 lead source": "source",
    "contact_name": "contact_name",
    "contact_person": "contact_name",
    "联系人 contact name": "contact_name",
    "match_status": "match_status",
}


def _csv_row_to_payload(row: Dict[str, str], scenario: str) -> Dict[str, Any]:
    cleaned = {
        (k or "").strip(): (v or "").strip()
        for k, v in row.items()
        if k is not None and (v or "").strip()
    }
    if scenario not in ("inquiry_triage", "inquiry_classification"):
        return cleaned

    email: Dict[str, Any] = {}
    crm: Dict[str, Any] = {}
    extra_notes: List[str] = []

    for raw_key, val in cleaned.items():
        lk = raw_key.lower()
        if lk in CSV_EMAIL_MAP:
            target = CSV_EMAIL_MAP[lk]
            if target == "attachments":
                email[target] = [s.strip() for s in val.split(";") if s.strip()]
            else:
                email[target] = val
        elif lk in CSV_CRM_MAP:
            target = CSV_CRM_MAP[lk]
            if target == "notes" and "notes" in crm:
                crm["notes"] = f"{crm['notes']}; {val}"
            else:
                crm[target] = val
        else:
            extra_notes.append(f"{raw_key}: {val}")

    if extra_notes:
        existing = crm.get("notes", "")
        joined = "; ".join(extra_notes)
        crm["notes"] = f"{existing}; {joined}".strip("; ")

    payload: Dict[str, Any] = {}
    # If the row only has a CRM contact email (no subject/body), treat it as CRM info rather than an inbound email
    if email and not ("subject" in email or "body" in email):
        if "sender" in email and "contact_email" not in crm:
            crm["notes"] = (f"{crm.get('notes', '')}; contact_email: {email['sender']}").strip("; ")
        email = {}

    if email:
        payload["email"] = email
    if crm:
        payload["crm"] = crm
    return payload


class BatchRecord(NamedTuple):
    """One loaded record plus a human-readable source location (e.g. 'CSV row 3')."""

    payload: Dict[str, Any]
    location: str
    attachments: Tuple[AttachmentPart, ...] = ()


def _read_text(input_path: Path) -> str:
    """Read a batch file as UTF-8 (BOM tolerated) with clear errors for common problems."""
    if not input_path.exists():
        raise ValueError(f"Batch input file not found: {input_path}")
    if input_path.is_dir():
        raise ValueError(f"Batch input path is a directory, not a file: {input_path}")
    try:
        return input_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"{input_path} is not valid UTF-8 (byte 0x{exc.object[exc.start]:02x} at position {exc.start}). "
            "Re-save the export as 'CSV UTF-8' and try again."
        ) from exc


def _detect_csv_delimiter(text: str) -> str:
    """Pick ',', ';' or tab from the header line (Excel in some locales exports ';')."""
    header = next((line for line in text.splitlines() if line.strip()), "")
    counts = {d: 0 for d in (",", ";", "\t")}
    in_quotes = False
    for ch in header:
        if ch == '"':
            in_quotes = not in_quotes
        elif not in_quotes and ch in counts:
            counts[ch] += 1
    best = max(counts, key=lambda d: counts[d])
    return best if counts[best] > 0 else ","


def _load_json_records(text: str, input_path: Path) -> List[BatchRecord]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{input_path}: invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}") from exc
    if isinstance(data, dict) and "items" in data:
        if not isinstance(data["items"], list):
            raise ValueError(f"{input_path}: 'items' must be an array of records.")
        data = data["items"]
        prefix = "items["
    elif isinstance(data, list):
        prefix = "item "
    elif isinstance(data, dict):
        return [BatchRecord(data, "single record")]
    else:
        raise ValueError(f"Unsupported JSON root type in {input_path}: expected an object or an array of objects.")
    records: List[BatchRecord] = []
    for idx, obj in enumerate(data):
        loc = f"items[{idx}]" if prefix == "items[" else f"item {idx + 1}"
        if not isinstance(obj, dict):
            raise ValueError(f"{input_path}: {loc} is not a JSON object.")
        records.append(BatchRecord(obj, loc))
    return records


def _load_jsonl_records(text: str, input_path: Path) -> List[BatchRecord]:
    records: List[BatchRecord] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{input_path}: line {line_no}: invalid JSON: {exc.msg}") from exc
        if not isinstance(obj, dict):
            raise ValueError(f"{input_path}: line {line_no} is not a JSON object.")
        records.append(BatchRecord(obj, f"line {line_no}"))
    return records


def _load_csv_records(text: str, input_path: Path, scenario: str) -> List[BatchRecord]:
    delimiter = _detect_csv_delimiter(text)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        header = next(reader, None)
        if header is None:
            return []
        names = [h.strip() for h in header]
        seen: Dict[str, int] = {}
        duplicates = []
        for name in names:
            key = name.lower()
            if not key:
                continue
            if key in seen:
                duplicates.append(name)
            seen[key] = seen.get(key, 0) + 1
        if duplicates:
            raise ValueError(
                f"{input_path}: duplicate CSV column name(s): {', '.join(sorted(set(duplicates)))}. "
                "Rename or remove them so no column is silently dropped."
            )

        records: List[BatchRecord] = []
        record_no = 0
        for values in reader:
            line_no = reader.line_num
            if not any(v.strip() for v in values):
                continue
            record_no += 1
            row: Dict[str, str] = {}
            extras: List[str] = []
            for idx, val in enumerate(values):
                if idx < len(names) and names[idx]:
                    row[names[idx]] = val
                elif val.strip():
                    extras.append(val.strip())
            payload = _csv_row_to_payload(row, scenario)
            if extras and scenario in ("inquiry_triage", "inquiry_classification"):
                # Values beyond the header would otherwise be dropped silently.
                crm = dict(payload.get("crm") or {})
                joined = "extra_columns: " + "; ".join(extras)
                crm["notes"] = f"{crm.get('notes', '')}; {joined}".strip("; ")
                payload["crm"] = crm
            loc = f"CSV row {record_no} (line {line_no})"
            if not payload:
                # Keep the row so it is reported as invalid instead of vanishing from the output.
                payload = {}
            records.append(BatchRecord(payload, loc))
    except csv.Error as exc:
        raise ValueError(f"{input_path}: CSV parse error near line {reader.line_num}: {exc}") from exc
    return records



import email as _stdlib_email
from email import policy as _email_policy
import re as _re


def _strip_html_tags(raw_html: str) -> str:
    text = _re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw_html)
    text = _re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>", "\n", text)
    text = _re.sub(r"<[^>]+>", " ", text)
    text = _re.sub(r"[ \t]+", " ", text)
    text = _re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


_EML_HEADER_RE = _re.compile(
    r"(?im)^(?:from|to|cc|sender|reply-to|subject|date|mime-version|content-type|"
    r"return-path|received|message-id|delivered-to):"
)


def parse_eml_bytes(raw: bytes) -> Dict[str, Any]:
    """Parse raw RFC 5322 .eml bytes into an InquiryOS/Jev inquiry payload, preserving headers."""
    return parse_eml_message(raw)[0]


def parse_eml_message(raw: bytes) -> Tuple[Dict[str, Any], List[AttachmentPart]]:
    """Like ``parse_eml_bytes``, and also return the attachment bytes. Nothing is extracted here."""
    if not raw or not raw.strip():
        raise ValueError("EML content is empty.")
    if b"\x00" in raw:
        raise ValueError("EML content looks like binary data, not an email message.")
    if not _EML_HEADER_RE.search(raw.decode("utf-8", errors="replace")):
        raise ValueError(
            "EML content does not look like an email: no RFC 5322 header line "
            "(such as From:, Subject:, Date:, or Content-Type:) was found."
        )
    msg = _stdlib_email.message_from_bytes(raw, policy=_email_policy.default)

    def _hdr(name: str) -> str:
        val = msg.get(name)
        return str(val).strip() if val is not None else ""

    sender = _hdr("From")
    subject = _hdr("Subject")
    received_at = _hdr("Date")

    headers: Dict[str, str] = {}
    for key in ("From", "To", "Cc", "Reply-To", "Subject", "Date", "Message-ID"):
        v = _hdr(key)
        if v:
            headers[key] = v

    plain_parts: List[str] = []
    html_parts: List[str] = []
    attachments: List[str] = []
    parts: List[AttachmentPart] = []

    if msg.is_multipart():
        for part in msg.walk():
            if part.is_multipart():
                continue
            disp = (part.get_content_disposition() or "").lower()
            filename = part.get_filename()
            if disp == "attachment" or filename:
                if filename:
                    attachments.append(str(filename).strip())
                parts.append(AttachmentPart(str(filename or ""), part.get_payload(decode=True) or b""))
                continue
            ctype = (part.get_content_type() or "").lower()
            try:
                content = part.get_content()
            except Exception:
                payload_bytes = part.get_payload(decode=True) or b""
                content = payload_bytes.decode("utf-8", errors="replace")
            if not isinstance(content, str):
                continue
            if ctype == "text/plain" and content.strip():
                plain_parts.append(content.strip())
            elif ctype == "text/html" and content.strip():
                html_parts.append(content.strip())
    else:
        ctype = (msg.get_content_type() or "").lower()
        try:
            content = msg.get_content()
        except Exception:
            payload_bytes = msg.get_payload(decode=True) or b""
            content = payload_bytes.decode("utf-8", errors="replace")
        if isinstance(content, str) and content.strip():
            if ctype == "text/html":
                html_parts.append(content.strip())
            else:
                plain_parts.append(content.strip())

    body = "\n\n".join(plain_parts) if plain_parts else (
        _strip_html_tags("\n\n".join(html_parts)) if html_parts else ""
    )

    email_obj: Dict[str, Any] = {}
    if sender:
        email_obj["sender"] = sender
    if subject:
        email_obj["subject"] = subject
    if body:
        email_obj["body"] = body
    if received_at:
        email_obj["received_at"] = received_at
    if attachments:
        email_obj["attachments"] = attachments
    if headers:
        email_obj["headers"] = headers

    if not any(email_obj.get(k) for k in ("sender", "subject", "body")):
        raise ValueError("EML message has no readable sender, subject, or body.")
    return {"email": email_obj}, parts


def load_csv_text(
    text: str,
    *,
    source_name: str = "<csv>",
    scenario: str = "inquiry_classification",
) -> List[BatchRecord]:
    """Parse CSV text directly into BatchRecords using the standard Jev CSV header mapping."""
    return _load_csv_records(text, Path(source_name), scenario)


def load_batch_records_with_locations(
    input_path: Path, scenario: str = "inquiry_triage"
) -> List[BatchRecord]:
    """Load records from .json, .jsonl, .csv, or .eml, keeping each record's source location."""
    input_path = Path(input_path)
    suffix = input_path.suffix.lower()
    if suffix not in (".json", ".jsonl", ".csv", ".eml"):
        if not input_path.exists():
            raise ValueError(f"Batch input file not found: {input_path}")
        raise ValueError(f"Unsupported batch file format '{suffix}'. Use .json, .jsonl, .csv, or .eml.")
    if suffix == ".eml":
        if not input_path.exists():
            raise ValueError(f"Batch input file not found: {input_path}")
        if input_path.is_dir():
            raise ValueError(f"Batch input path is a directory, not a file: {input_path}")
        payload, parts = parse_eml_message(input_path.read_bytes())
        return [BatchRecord(payload, input_path.name, tuple(parts))]
    text = _read_text(input_path)
    if suffix == ".jsonl":
        return _load_jsonl_records(text, input_path)
    if suffix == ".json":
        return _load_json_records(text, input_path)
    return _load_csv_records(text, input_path, scenario)


def load_batch_records(input_path: Path, scenario: str = "inquiry_triage") -> List[Dict[str, Any]]:
    """Load records from .json, .jsonl, or .csv."""
    return [rec.payload for rec in load_batch_records_with_locations(input_path, scenario=scenario)]


def _atomic_write_text(output_path: Path, text: str) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{output_path.name}.", suffix=".tmp", dir=str(output_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp_name, output_path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def run_batch_file(
    input_path: Path,
    output_path: Path,
    *,
    scenario: str = "inquiry_triage",
    backend: str = "heuristic",
    fallback_to_heuristic: bool = False,
    output_format: str = "jsonl",
) -> Tuple[int, List[Dict[str, Any]]]:
    """Run batch decisions over a file and write one structured decision per row.

    All records are validated and decided before anything is written, so a failure
    never leaves a partial or stale-looking output file. Each invalid record is
    reported with its source location.
    """
    input_path = Path(input_path)
    output_path = Path(output_path)
    if output_format not in ("jsonl", "json"):
        raise ValueError(f"Unsupported output_format '{output_format}'. Use 'jsonl' or 'json'.")
    if output_path.exists() and output_path.is_dir():
        raise ValueError(f"Batch output path is a directory, not a file: {output_path}")
    if input_path.exists() and output_path.exists() and os.path.samefile(input_path, output_path):
        raise ValueError(f"Output path is the same as the input file ({input_path}); refusing to overwrite the source.")
    if input_path.resolve() == output_path.resolve():
        raise ValueError(f"Output path is the same as the input file ({input_path}); refusing to overwrite the source.")

    records = load_batch_records_with_locations(input_path, scenario=scenario)
    engine = JevEngine(backend=backend, fallback_to_heuristic=fallback_to_heuristic)
    results: List[Dict[str, Any]] = []
    errors: List[str] = []
    for rec in records:
        try:
            results.append(engine.decide(scenario, rec.payload))
        except JevValidationError as exc:
            errors.append(f"{rec.location}: {exc}")
    if errors:
        shown = "; ".join(errors[:10])
        more = f" (+{len(errors) - 10} more)" if len(errors) > 10 else ""
        raise JevValidationError(
            f"{len(errors)} of {len(records)} record(s) in {input_path} are invalid; no output written. {shown}{more}"
        )

    if output_format == "jsonl":
        text = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in results)
    else:
        text = json.dumps(results, ensure_ascii=False, indent=2) + "\n"
    _atomic_write_text(output_path, text)

    return len(results), results
