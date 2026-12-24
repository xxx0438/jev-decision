"""Local check for desensitized RFQ labeling files (see docs/RFQ_LABELING_SPEC.md).

The check reads a labeling file, validates each row against the labeling spec, and
reports which rows could count toward a real-data evaluation. Rows that are unlabeled,
synthetic/demo/example, of undeclared origin, not confirmed desensitized, missing a
labeler, or still containing obvious identifiers are never counted as real evaluation.

The check never writes to a labeling file or to the inquiry database, and never changes
stored original predictions. Predictions are computed in memory only, to report
agreement for eligible rows.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .batch import _detect_csv_delimiter, _read_text, load_batch_records_with_locations, load_csv_text
from .engine import JevEngine
from .evaluation import (
    LABEL_FIELDS,
    NOT_EVALUATED,
    _extract_labels,
    _normalize_label,
    _strip_label_keys,
)
from .simulation import SIMULATION_DEFAULT_CONFIDENCE
from .validation import JevValidationError, validate_input

SPEC_VERSION = "rfq-labeling-v1"
REAL_ORIGIN = "real_desensitized"
NON_REAL_ORIGINS = ("synthetic", "demo", "example", "simulated")
ALLOWED_ORIGINS = (REAL_ORIGIN,) + NON_REAL_ORIGINS
ADJUDICATION_VALUES = ("single_labeler", "agreed", "adjudicated", "pending")

META_COLUMNS = (
    "record_id",
    "origin",
    "desensitized",
    "labeler",
    "labeled_at",
    "second_labeler",
    "adjudication_status",
    "is_demo",
    "example",
    "synthetic",
)

PLACEHOLDERS = (
    "[PERSON]", "[EMAIL]", "[PHONE]", "[COMPANY]", "[ADDRESS]", "[URL]",
    "[ID]", "[ACCOUNT]", "[IP]", "[HANDLE]", "[SIGNATURE]",
)

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+")
_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"']+", re.IGNORECASE)
_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_CN_MOBILE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_INTL_PHONE_RE = re.compile(r"\+\d[\d\s\-().]{6,}\d")
_LABELED_PHONE_RE = re.compile(
    r"(?:tel|phone|mobile|cell|fax|whatsapp|wechat|电话|手机|传真|微信)\s*[:：.]?\s*\+?[\d\s\-()]{6,}\d",
    re.IGNORECASE,
)
_HANDLE_RE = re.compile(r"(?:skype|telegram|whatsapp|wechat|微信)\s*[:：]\s*[A-Za-z0-9_.\-]{3,}", re.IGNORECASE)


class LabelingInputError(ValueError):
    """Raised when a labeling file cannot be read."""


def _blank(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _truthy(v: Any) -> Optional[bool]:
    if isinstance(v, bool):
        return v
    if isinstance(v, int) and v in (0, 1):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("true", "yes", "1", "y"):
            return True
        if s in ("false", "no", "0", "n"):
            return False
    return None


def find_residual_identifiers(text: str) -> List[Dict[str, str]]:
    """Return obvious identifier patterns left in text. Pattern checks cannot prove full desensitization."""
    found: List[Dict[str, str]] = []
    seen = set()

    def add(kind: str, match: str) -> None:
        key = (kind, match)
        if key not in seen:
            seen.add(key)
            found.append({"kind": kind, "match": match.strip()[:80]})

    for m in _EMAIL_RE.finditer(text):
        add("email", m.group(0))
    for m in _URL_RE.finditer(text):
        add("url", m.group(0))
    for m in _IP_RE.finditer(text):
        add("ip_address", m.group(0))
    for m in _CN_MOBILE_RE.finditer(text):
        add("phone", m.group(0))
    for m in _INTL_PHONE_RE.finditer(text):
        add("phone", m.group(0))
    for m in _LABELED_PHONE_RE.finditer(text):
        add("phone", m.group(0))
    for m in _HANDLE_RE.finditer(text):
        add("messaging_handle", m.group(0))
    return found


def _payload_text(payload: Dict[str, Any]) -> str:
    parts: List[str] = []

    def walk(v: Any) -> None:
        if isinstance(v, str):
            parts.append(v)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)

    walk(payload)
    return "\n".join(parts)


def _is_label_col(name: str) -> bool:
    k = name.lower()
    return k in ("labels", "human_labels") or k.startswith("label_") or (
        k.startswith("human_") and k[len("human_"):] in LABEL_FIELDS
    )


def load_labeling_file(path: str | Path) -> List[Tuple[Dict[str, Any], Dict[str, Any], str]]:
    """Return [(metadata, record_with_labels_and_payload, location)] for JSON, JSONL, or CSV."""
    p = Path(path)
    if not p.exists():
        raise LabelingInputError(f"Labeling file not found: {p}")
    if p.is_dir():
        raise LabelingInputError(f"Labeling path is a directory, not a file: {p}")
    suffix = p.suffix.lower()
    out: List[Tuple[Dict[str, Any], Dict[str, Any], str]] = []
    if suffix == ".csv":
        try:
            text = _read_text(p)
        except (ValueError, OSError) as exc:
            raise LabelingInputError(str(exc)) from exc
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=_detect_csv_delimiter(text))
        header = next(reader, None)
        if header is None:
            return []
        names = [h.strip() for h in header]
        lowered = [n.lower() for n in names]
        dup = sorted({n for n in lowered if n and lowered.count(n) > 1})
        if dup:
            raise LabelingInputError(f"{p}: duplicate CSV column(s): {', '.join(dup)}")
        meta_idx = [i for i, n in enumerate(lowered) if n in META_COLUMNS]
        keep = [i for i, n in enumerate(lowered) if n not in META_COLUMNS and not _is_label_col(n)]
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow([names[i] for i in keep])
        raw_rows: List[List[str]] = []
        for values in reader:
            if not any(v.strip() for v in values):
                continue
            raw_rows.append(values)
            writer.writerow([values[i] if i < len(values) else "" for i in keep])
        try:
            mapped = load_csv_text(buf.getvalue(), source_name=str(p), scenario="inquiry_classification") if keep else []
        except (ValueError, JevValidationError) as exc:
            raise LabelingInputError(f"{p}: {exc}") from exc
        if keep and len(mapped) != len(raw_rows):
            raise LabelingInputError(f"{p}: could not align CSV rows with inquiry records.")
        for idx, values in enumerate(raw_rows):
            meta = {lowered[i]: values[i].strip() for i in meta_idx if i < len(values)}
            record: Dict[str, Any] = dict(mapped[idx].payload) if keep else {}
            for i, n in enumerate(lowered):
                if n and _is_label_col(n) and i < len(values):
                    record[n] = values[i].strip()
            out.append((meta, record, f"{p}: CSV row {idx + 2}"))
        return out
    if suffix in (".json", ".jsonl"):
        text = p.read_text(encoding="utf-8-sig") if suffix == ".json" else None
        wrapper_meta: Dict[str, Any] = {}
        if suffix == ".json":
            try:
                data = json.loads(text or "")
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise LabelingInputError(f"{p}: invalid JSON: {exc}") from exc
            if isinstance(data, dict) and ("records" in data or "items" in data):
                wrapper_meta = {k: data[k] for k in ("spec_version", "dataset_origin") if k in data}
                rows = data.get("records", data.get("items"))
                if not isinstance(rows, list):
                    raise LabelingInputError(f"{p}: 'records' must be a list.")
                for i, rec in enumerate(rows):
                    if not isinstance(rec, dict):
                        out.append((dict(wrapper_meta, _row_error="record must be an object"), {}, f"{p}: records[{i}]"))
                        continue
                    meta = dict(wrapper_meta)
                    meta.update({k: rec[k] for k in META_COLUMNS if k in rec})
                    out.append((meta, rec, f"{p}: records[{i}]"))
                return out
        try:
            records = load_batch_records_with_locations(p, scenario="inquiry_classification")
        except (ValueError, JevValidationError, OSError) as exc:
            raise LabelingInputError(str(exc)) from exc
        for r in records:
            rec = dict(r.payload)
            meta = {k: rec[k] for k in META_COLUMNS if k in rec}
            out.append((meta, rec, r.location))
        return out
    raise LabelingInputError(f"Unsupported labeling file format '{suffix}'. Use .json, .jsonl, or .csv.")


def _db_fingerprint(db_path: Path) -> Optional[str]:
    if not db_path.exists():
        return None
    h = hashlib.sha256()
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.execute("PRAGMA recursive_triggers = ON")
    try:
        for table in ("inquiries", "classifications", "reviews"):
            try:
                rows = conn.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            except sqlite3.OperationalError:
                rows = []
            h.update(json.dumps(rows, ensure_ascii=False, default=str).encode("utf-8"))
    finally:
        conn.close()
    return h.hexdigest()


def check_labeling_file(
    input_path: str | Path, *, backend: str = "heuristic", db_path: Optional[str | Path] = None
) -> Dict[str, Any]:
    """Validate a labeling file and report which rows could count as real evaluation."""
    path = Path(input_path)
    rows = load_labeling_file(path)
    db = Path(db_path) if db_path else None
    if db is not None and not db.is_file():
        raise LabelingInputError(f"Inquiry database not found: {db}")
    before = _db_fingerprint(db) if db else None
    engine = JevEngine(backend=backend)

    excluded: Dict[str, int] = {
        "unlabeled": 0,
        "invalid_labels_or_input": 0,
        "non_real_origin": 0,
        "origin_missing_or_unknown": 0,
        "not_confirmed_desensitized": 0,
        "residual_identifiers": 0,
        "missing_labeler": 0,
        "adjudication_pending_or_invalid": 0,
    }
    details: List[Dict[str, Any]] = []
    eligible: List[Dict[str, Any]] = []
    seen_ids: Dict[str, str] = {}

    for meta, record, location in rows:
        reasons: List[str] = []
        problems: List[str] = []
        if meta.get("_row_error"):
            problems.append(str(meta["_row_error"]))
        record_id = meta.get("record_id")
        if not _blank(record_id):
            rid = str(record_id).strip()
            if rid in seen_ids:
                problems.append(f"duplicate record_id {rid!r} (first at {seen_ids[rid]})")
            else:
                seen_ids[rid] = location
        else:
            problems.append("record_id is required")

        origin = meta.get("origin")
        origin_s = str(origin).strip().lower() if not _blank(origin) else ""
        dataset_origin = meta.get("dataset_origin")
        dataset_s = str(dataset_origin).strip().lower() if not _blank(dataset_origin) else ""
        if not origin_s and dataset_s in NON_REAL_ORIGINS:
            origin_s = dataset_s
        dataset_conflict = dataset_s in NON_REAL_ORIGINS and origin_s == REAL_ORIGIN
        declared_non_real = origin_s in NON_REAL_ORIGINS or any(
            _truthy(meta.get(k)) is True for k in ("is_demo", "example", "synthetic")
        ) or record.get("example") is True or _truthy(record.get("is_demo")) is True

        labels, label_problems = _extract_labels(record, location)
        problems.extend(label_problems)
        norm: Dict[str, Any] = {}
        for f, v in labels.items():
            ok, nv, msg = _normalize_label(f, v)
            if ok:
                norm[f] = nv
            else:
                problems.append(msg)

        payload = dict(record["input"]) if isinstance(record.get("input"), dict) else _strip_label_keys(record)
        payload.pop("input", None)
        for k in META_COLUMNS:
            payload.pop(k, None)
        prediction: Optional[Dict[str, Any]] = None
        try:
            validate_input("inquiry_classification", payload)
            prediction = engine.decide("inquiry_classification", payload)["decision"]
        except JevValidationError as exc:
            problems.append(f"inquiry input invalid: {exc}")

        if problems:
            reasons.append("invalid_labels_or_input")
        if not labels and not label_problems:
            reasons.append("unlabeled")
        if declared_non_real or dataset_conflict:
            reasons.append("non_real_origin")
        elif origin_s != REAL_ORIGIN:
            reasons.append("origin_missing_or_unknown")
        if _truthy(meta.get("desensitized")) is not True:
            reasons.append("not_confirmed_desensitized")
        residuals = find_residual_identifiers(_payload_text(payload))
        if residuals:
            reasons.append("residual_identifiers")
        if _blank(meta.get("labeler")):
            reasons.append("missing_labeler")
        adj = meta.get("adjudication_status")
        if not _blank(adj) and str(adj).strip().lower() not in ("single_labeler", "agreed", "adjudicated"):
            reasons.append("adjudication_pending_or_invalid")

        for r in reasons:
            excluded[r] += 1
        entry = {
            "location": location,
            "record_id": record_id,
            "origin": origin_s or None,
            "labeled_fields": sorted(norm),
            "eligible_for_real_evaluation": not reasons,
            "exclusion_reasons": reasons,
        }
        if problems:
            entry["problems"] = problems
        if residuals:
            entry["residual_identifiers"] = residuals
        if dataset_conflict:
            entry.setdefault("problems", []).append(
                f"row origin real_desensitized conflicts with dataset_origin {dataset_s!r}"
            )
        details.append(entry)
        if not reasons and prediction is not None:
            eligible.append({"location": location, "labels": norm, "prediction": prediction})

    result: Dict[str, Any] = {
        "spec_version": SPEC_VERSION,
        "spec": "docs/RFQ_LABELING_SPEC.md",
        "input": str(path),
        "backend": backend,
        "records_total": len(rows),
        "records_eligible_for_real_evaluation": len(eligible),
        "records_excluded_by_reason": excluded,
        "records": details,
        "evaluated": False,
        "evaluation_status": NOT_EVALUATED,
        "labeled_accuracy_on_caller_claimed_source": None,
        "default_confidence": SIMULATION_DEFAULT_CONFIDENCE,
        "default_confidence_note": (
            "0.628 is the default: the mean overall confidence from a local run over the HubSpot company "
            "backup (company profiles, not labeled inquiries, no human labels); it is not real-world accuracy, "
            "not agreement with manual sorting, and not a model probability."
        ),
    }
    if eligible:
        per_field: Dict[str, Dict[str, Any]] = {}
        total = correct = exact = 0
        for s in eligible:
            all_ok = True
            for f, gold in s["labels"].items():
                st = per_field.setdefault(f, {"labeled": 0, "correct": 0})
                st["labeled"] += 1
                total += 1
                if s["prediction"].get(f) == gold:
                    st["correct"] += 1
                    correct += 1
                else:
                    all_ok = False
            exact += 1 if all_ok else 0
        result["eligible_rows_agreement"] = {
            "records": len(eligible),
            "dimension_labels_scored": total,
            "dimension_labels_agreed": correct,
            "agreement": round(correct / total, 4) if total else None,
            "exact_match_rate": round(exact / len(eligible), 4),
            "per_field": {
                f: dict(st, agreement=round(st["correct"] / st["labeled"], 4))
                for f, st in ((f, per_field[f]) for f in LABEL_FIELDS if f in per_field)
            },
            "note": (
                "Agreement between Jev predictions and the supplied labels on eligible rows only. "
                "Eligibility relies on the declared origin and desensitization flag plus pattern checks; "
                "a person must confirm the dataset is real and desensitized before any result is reported "
                "as a real evaluation. This check does not change the evaluation status."
            ),
        }
    else:
        result["message"] = (
            "No row qualifies for real evaluation. Unlabeled, synthetic, demo, example, undeclared-origin, "
            "or not-desensitized rows are never counted as real evaluation. Status remains 未评测."
        )
    result["status_note"] = (
        "This check never marks Jev as evaluated. Evaluation stays 未评测 until a labeled real, "
        "desensitized dataset exists and is reviewed."
    )
    if db is not None:
        after = _db_fingerprint(db)
        result["database"] = str(db)
        result["database_unchanged"] = before == after
        result["original_predictions_unchanged"] = before == after
    return result
