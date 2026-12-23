"""Batch loader and writer for JSON, JSONL, and CSV inquiry/CRM records."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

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
    if scenario != "inquiry_triage":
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


def load_batch_records(input_path: Path, scenario: str = "inquiry_triage") -> List[Dict[str, Any]]:
    """Load records from .json, .jsonl, or .csv."""
    suffix = input_path.suffix.lower()
    if suffix == ".jsonl":
        records: List[Dict[str, Any]] = []
        with input_path.open("r", encoding="utf-8-sig") as f:
            for line_no, line in enumerate(f, start=1):
                stripped = line.strip()
                if not stripped:
                    continue
                obj = json.loads(stripped)
                if not isinstance(obj, dict):
                    raise ValueError(f"Line {line_no} in {input_path} is not a JSON object.")
                records.append(obj)
        return records

    if suffix == ".json":
        with input_path.open("r", encoding="utf-8-sig") as f:
            data = json.load(f)
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return data["items"]
        if isinstance(data, dict):
            return [data]
        raise ValueError(f"Unsupported JSON root type in {input_path}.")

    if suffix == ".csv":
        records = []
        with input_path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                payload = _csv_row_to_payload(row, scenario)
                if payload:
                    records.append(payload)
        return records

    raise ValueError(f"Unsupported batch file format '{suffix}'. Use .json, .jsonl, or .csv.")


def run_batch_file(
    input_path: Path,
    output_path: Path,
    *,
    scenario: str = "inquiry_triage",
    backend: str = "heuristic",
    fallback_to_heuristic: bool = False,
    output_format: str = "jsonl",
) -> Tuple[int, List[Dict[str, Any]]]:
    """Run batch decisions over a file and write one structured decision per row."""
    records = load_batch_records(input_path, scenario=scenario)
    engine = JevEngine(backend=backend, fallback_to_heuristic=fallback_to_heuristic)
    results = engine.decide_batch(scenario, records)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_format == "jsonl":
        with output_path.open("w", encoding="utf-8") as f:
            for item in results:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
    elif output_format == "json":
        with output_path.open("w", encoding="utf-8") as f:
            json.dump(results, f, ensure_ascii=False, indent=2)
            f.write("\n")
    else:
        raise ValueError(f"Unsupported output_format '{output_format}'. Use 'jsonl' or 'json'.")

    return len(results), results
