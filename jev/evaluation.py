"""Offline evaluation of inquiry_classification against human labels.

The evaluator scores only labels that a person supplied. It never infers, generates,
or fills in labels. When no usable labels exist, the result is
``evaluated: false`` and ``evaluation_status: "\u672a\u8bc4\u6d4b"`` with no accuracy numbers.

Label formats accepted in a labeled file (JSON array, ``{"items": [...]}``, JSONL, CSV):

- ``"labels": {"inquiry_type": "rfq", ...}`` (or ``"human_labels"``)
- flat columns ``label_<field>`` or ``human_<field>``
- an optional ``"input"`` object holding the inquiry payload; otherwise the record
  itself (minus label keys) is the inquiry payload.

From the inquiry store, the latest human review of each inquiry is used:
``approved`` labels the original Jev values as correct, ``corrected`` uses the
effective (human-corrected) values, and ``rejected`` reviews are not labels.
"""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .batch import _detect_csv_delimiter, _read_text, load_batch_records_with_locations, load_csv_text
from .engine import JevEngine
from .inquiry_classification import BUYING_STAGES, CUSTOMER_TYPES, INDUSTRIES, INQUIRY_TYPES, PRODUCT_CATEGORIES
from .validation import JevValidationError, validate_input

NOT_EVALUATED = "\u672a\u8bc4\u6d4b"
EVALUATED_LABELED = "\u5df2\u6309\u4eba\u5de5\u6807\u6ce8\u8bc4\u6d4b"

ENUM_LABEL_FIELDS: Dict[str, Tuple[str, ...]] = {
    "inquiry_type": INQUIRY_TYPES,
    "customer_type": CUSTOMER_TYPES,
    "industry": INDUSTRIES,
    "product_category": PRODUCT_CATEGORIES,
    "buying_stage": BUYING_STAGES,
}
INT_LABEL_FIELDS = ("purchase_intent_score", "urgency_score")
BOOL_LABEL_FIELDS = ("is_spam",)
LABEL_FIELDS = tuple(ENUM_LABEL_FIELDS) + INT_LABEL_FIELDS + BOOL_LABEL_FIELDS
LABEL_CONTAINERS = ("labels", "human_labels")

SCOPE_NOTE = (
    "Scores measure agreement with the human labels supplied in this input only. "
    "They are not a calibrated model probability and do not by themselves establish commercial readiness."
)


class EvaluationInputError(ValueError):
    """Raised when a labeled evaluation file cannot be read."""


def _is_blank(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _extract_labels(record: Dict[str, Any], location: str) -> Tuple[Dict[str, Any], List[str]]:
    """Return (labels, problems). Empty labels means the record is unlabeled."""
    labels: Dict[str, Any] = {}
    problems: List[str] = []
    for key in LABEL_CONTAINERS:
        if key in record and not _is_blank(record[key]):
            container = record[key]
            if not isinstance(container, dict):
                problems.append(f"{location}: '{key}' must be an object of field labels.")
                continue
            for f, v in container.items():
                if f not in LABEL_FIELDS:
                    problems.append(
                        f"{location}: unknown label field {f!r} in '{key}'. Allowed: {', '.join(LABEL_FIELDS)}"
                    )
                elif not _is_blank(v):
                    labels[f] = v
    for k, v in record.items():
        for prefix in ("label_", "human_"):
            if isinstance(k, str) and k.startswith(prefix):
                f = k[len(prefix):]
                if f in LABEL_FIELDS:
                    if not _is_blank(v):
                        if f in labels and str(labels[f]).strip() != str(v).strip():
                            problems.append(f"{location}: conflicting labels for '{f}'.")
                        labels.setdefault(f, v)
                elif prefix == "label_":
                    problems.append(
                        f"{location}: unknown label column {k!r}. Allowed: label_" + ", label_".join(LABEL_FIELDS)
                    )
    return labels, problems


def _normalize_label(field: str, value: Any) -> Tuple[bool, Any, str]:
    if field in ENUM_LABEL_FIELDS:
        if isinstance(value, str) and value.strip().lower() in ENUM_LABEL_FIELDS[field]:
            return True, value.strip().lower(), ""
        return False, None, f"label '{field}' has invalid value {value!r}; allowed: {', '.join(ENUM_LABEL_FIELDS[field])}"
    if field in INT_LABEL_FIELDS:
        if isinstance(value, bool):
            return False, None, f"label '{field}' must be an integer 1..5."
        try:
            iv = int(str(value).strip())
        except (TypeError, ValueError):
            return False, None, f"label '{field}' must be an integer 1..5, got {value!r}."
        if not 1 <= iv <= 5:
            return False, None, f"label '{field}' must be between 1 and 5, got {iv}."
        return True, iv, ""
    if isinstance(value, bool):
        return True, value, ""
    if isinstance(value, str) and value.strip().lower() in ("true", "yes", "1", "y"):
        return True, True, ""
    if isinstance(value, str) and value.strip().lower() in ("false", "no", "0", "n"):
        return True, False, ""
    if isinstance(value, int) and value in (0, 1):
        return True, bool(value), ""
    return False, None, f"label '{field}' must be a boolean, got {value!r}."


def _strip_label_keys(record: Dict[str, Any]) -> Dict[str, Any]:
    out = {}
    for k, v in record.items():
        if k in LABEL_CONTAINERS:
            continue
        if isinstance(k, str) and k.startswith("label_"):
            continue
        out[k] = v
    return out


def _load_labeled_records(path: Path) -> List[Tuple[Dict[str, Any], str]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        text = _read_text(path)
        delimiter = _detect_csv_delimiter(text)
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        header = next(reader, None)
        if header is None:
            return []
        names = [h.strip() for h in header]

        def _is_label_col(name: str) -> bool:
            k = name.lower()
            return k in LABEL_CONTAINERS or k.startswith("label_") or (
                k.startswith("human_") and k[len("human_"):] in LABEL_FIELDS
            )

        keep = [i for i, n in enumerate(names) if not _is_label_col(n)]
        # Re-map only the inquiry columns, so label columns never leak into crm.notes.
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow([names[i] for i in keep])
        raw_rows = []
        for values in reader:
            if not any(v.strip() for v in values):
                continue
            raw_rows.append(values)
            writer.writerow([values[i] if i < len(values) else "" for i in keep])
        tmp = path.with_name(path.name)  # location names only
        mapped = load_csv_text(buf.getvalue(), source_name=str(tmp), scenario="inquiry_classification")
        if len(mapped) != len(raw_rows):
            raise EvaluationInputError(f"{path}: could not align CSV rows with inquiry records.")
        out = []
        for values, rec in zip(raw_rows, mapped):
            payload = dict(rec.payload)
            for i, n in enumerate(names):
                if n and _is_label_col(n) and i < len(values):
                    payload[n.lower()] = values[i].strip()
            out.append((payload, rec.location))
        return out
    if suffix in (".json", ".jsonl"):
        records = load_batch_records_with_locations(path, scenario="inquiry_classification")
        return [(dict(r.payload), r.location) for r in records]
    if not path.exists():
        raise EvaluationInputError(f"Evaluation input file not found: {path}")
    raise EvaluationInputError(
        f"Unsupported evaluation file format '{suffix}'. Use .json, .jsonl, or .csv with human labels."
    )


def _looks_demo(payload: Dict[str, Any], is_demo: bool = False) -> bool:
    return bool(is_demo or payload.get("example") is True)


def _score(
    samples: List[Dict[str, Any]],
    *,
    total_records: int,
    unlabeled: int,
    invalid: List[Dict[str, str]],
    source: Dict[str, Any],
    backend: str,
) -> Dict[str, Any]:
    per_field: Dict[str, Dict[str, Any]] = {}
    mismatches: List[Dict[str, Any]] = []
    exact = 0
    for s in samples:
        all_ok = True
        for field, gold in s["labels"].items():
            pred = s["prediction"].get(field)
            stat = per_field.setdefault(field, {"labeled": 0, "correct": 0})
            stat["labeled"] += 1
            if pred == gold:
                stat["correct"] += 1
            else:
                all_ok = False
                if len(mismatches) < 50:
                    mismatches.append(
                        {"location": s["location"], "field": field, "predicted": pred, "label": gold}
                    )
        if all_ok:
            exact += 1

    result: Dict[str, Any] = {
        "source": source,
        "backend": backend,
        "records_total": total_records,
        "records_labeled_scored": len(samples),
        "records_unlabeled": unlabeled,
        "records_invalid": len(invalid),
        "invalid": invalid[:50],
    }
    if not samples:
        result.update(
            {
                "evaluated": False,
                "evaluation_status": NOT_EVALUATED,
                "accuracy": None,
                "message": (
                    "No usable human labels were found, so nothing was scored. Labels are never inferred. "
                    "Provide labels via 'labels': {...} or label_<field> columns, or review inquiries in the store."
                ),
            }
        )
        return result

    fields_out = {}
    total_labeled = 0
    total_correct = 0
    for field in LABEL_FIELDS:
        if field in per_field:
            st = per_field[field]
            fields_out[field] = {
                "labeled": st["labeled"],
                "correct": st["correct"],
                "accuracy": round(st["correct"] / st["labeled"], 4),
            }
            total_labeled += st["labeled"]
            total_correct += st["correct"]
    demo_scored = sum(1 for s in samples if s["is_demo"])
    result.update(
        {
            "evaluated": True,
            "evaluation_status": EVALUATED_LABELED,
            "dimension_predictions_scored": total_labeled,
            "dimension_predictions_correct": total_correct,
            "mean_dimension_accuracy": round(total_correct / total_labeled, 4),
            "exact_match_records": exact,
            "exact_match_rate": round(exact / len(samples), 4),
            "per_field": fields_out,
            "mismatches": mismatches,
            "demo_records_scored": demo_scored,
            "demo_only": demo_scored == len(samples),
            "scope_note": SCOPE_NOTE,
        }
    )
    if demo_scored:
        result["demo_note"] = (
            f"{demo_scored} of {len(samples)} scored records are marked demo/example (fictional data); "
            "scores on demo data are not real-world accuracy."
        )
    return result


def _predict(engine: JevEngine, payload: Dict[str, Any]) -> Dict[str, Any]:
    return engine.decide("inquiry_classification", payload)["decision"]


def evaluate_file(input_path: str | Path, *, backend: str = "heuristic") -> Dict[str, Any]:
    path = Path(input_path)
    records = _load_labeled_records(path)
    engine = JevEngine(backend=backend)
    samples: List[Dict[str, Any]] = []
    invalid: List[Dict[str, str]] = []
    unlabeled = 0
    for record, location in records:
        labels, problems = _extract_labels(record, location)
        if isinstance(record.get("input"), dict):
            payload = dict(record["input"])
        else:
            payload = _strip_label_keys(record)
            payload.pop("input", None)
        if problems:
            invalid.append({"location": location, "message": " ".join(problems)})
            continue
        if not labels:
            unlabeled += 1
            continue
        norm: Dict[str, Any] = {}
        bad: List[str] = []
        for f, v in labels.items():
            ok, nv, msg = _normalize_label(f, v)
            if ok:
                norm[f] = nv
            else:
                bad.append(f"{location}: {msg}")
        if bad:
            invalid.append({"location": location, "message": " ".join(bad)})
            continue
        try:
            validate_input("inquiry_classification", payload)
            prediction = _predict(engine, payload)
        except JevValidationError as exc:
            invalid.append({"location": location, "message": f"{location}: inquiry input invalid: {exc}"})
            continue
        samples.append(
            {
                "location": location,
                "labels": norm,
                "prediction": prediction,
                "is_demo": _looks_demo(payload) or _looks_demo(record),
            }
        )
    return _score(
        samples,
        total_records=len(records),
        unlabeled=unlabeled,
        invalid=invalid,
        source={"type": "file", "path": str(path)},
        backend=backend,
    )


def evaluate_store(conn: sqlite3.Connection) -> Dict[str, Any]:
    rows = conn.execute(
        "SELECT i.id, i.is_demo, c.decision_json AS original, r.status, r.effective_decision_json "
        "FROM inquiries i "
        "LEFT JOIN classifications c ON c.inquiry_id = i.id AND c.scenario = 'inquiry_classification' AND c.is_latest = 1 "
        "LEFT JOIN reviews r ON r.id = (SELECT MAX(r2.id) FROM reviews r2 WHERE r2.inquiry_id = i.id) "
        "ORDER BY i.id"
    ).fetchall()
    samples: List[Dict[str, Any]] = []
    invalid: List[Dict[str, str]] = []
    unlabeled = 0
    rejected = 0
    backends = set()
    for row in rows:
        loc = f"inquiry {row['id']}"
        status = row["status"]
        if status is None:
            unlabeled += 1
            continue
        if status == "rejected":
            rejected += 1
            unlabeled += 1
            continue
        if row["original"] is None:
            invalid.append({"location": loc, "message": f"{loc}: no stored classification."})
            continue
        original = json.loads(row["original"])
        effective = json.loads(row["effective_decision_json"]) if row["effective_decision_json"] else {}
        labels: Dict[str, Any] = {}
        bad: List[str] = []
        if status == "approved":
            # The reviewer accepted the values in effect at review time (original, or earlier corrections).
            source_vals = effective or original
            fields = LABEL_FIELDS
        else:  # corrected: only fields a human actually set count as labels
            source_vals = effective
            changed_rows = conn.execute(
                "SELECT corrected_fields_json FROM reviews WHERE inquiry_id = ? AND status = 'corrected' ORDER BY id",
                (row["id"],),
            ).fetchall()
            fields_set = set()
            for cr in changed_rows:
                fields_set.update(json.loads(cr["corrected_fields_json"]).keys())
            fields = tuple(f for f in LABEL_FIELDS if f in fields_set)
            if not fields:
                unlabeled += 1
                continue
        for f in fields:
            if f in source_vals and not _is_blank(source_vals[f]):
                ok, nv, msg = _normalize_label(f, source_vals[f])
                if ok:
                    labels[f] = nv
                else:
                    bad.append(f"{loc}: {msg}")
        if bad:
            invalid.append({"location": loc, "message": " ".join(bad)})
            continue
        if not labels:
            unlabeled += 1
            continue
        samples.append(
            {"location": loc, "labels": labels, "prediction": original, "is_demo": bool(row["is_demo"])}
        )
    result = _score(
        samples,
        total_records=len(rows),
        unlabeled=unlabeled,
        invalid=invalid,
        source={"type": "store", "label_source": "latest human review per inquiry"},
        backend="stored_original_prediction",
    )
    result["records_rejected_not_labeled"] = rejected
    result["label_rule"] = (
        "approved = original Jev values confirmed by the reviewer; corrected = only the fields the reviewer changed; "
        "rejected and unreviewed inquiries are not labels."
    )
    return result
