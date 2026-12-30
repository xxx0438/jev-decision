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
import hashlib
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
EVALUATED_LABELED = ('\u5df2\u6309\u4eba\u5de5\u6807\u6ce8\u8ba1\u7b97\u6307\u6807\uff08\u6765\u6e90\u786e\u8ba4\u548c\u8bc1\u636e\u6587\u4ef6\u5747\u4e3a\u8c03\u7528\u65b9\u58f0\u660e\uff0c\u672a\u7ecf\u72ec\u7acb\u6838\u5b9e\uff09')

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



NON_REAL_MARKERS = ("is_demo", "example", "synthetic")
NON_REAL_ORIGINS = ("synthetic", "demo", "example", "simulated")


def _truthy(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, int) and v == 1:
        return True
    if isinstance(v, str) and v.strip().lower() in ("true", "yes", "1", "y"):
        return True
    return False


def _looks_demo(payload: Dict[str, Any], is_demo: bool = False) -> bool:
    if is_demo:
        return True
    if any(_truthy(payload.get(k)) for k in NON_REAL_MARKERS):
        return True
    for k in ("origin", "dataset_origin"):
        v = payload.get(k)
        if isinstance(v, str) and v.strip().lower() in NON_REAL_ORIGINS:
            return True
    return False


def _agreement(samples: List[Dict[str, Any]]) -> Dict[str, Any]:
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
    return {
        "records_scored": len(samples),
        "dimension_predictions_scored": total_labeled,
        "dimension_predictions_correct": total_correct,
        "mean_dimension_accuracy": round(total_correct / total_labeled, 4) if total_labeled else None,
        "exact_match_records": exact,
        "exact_match_rate": round(exact / len(samples), 4) if samples else None,
        "per_field": fields_out,
        "mismatches": mismatches,
    }


def _ratio(num: int, den: int) -> Optional[float]:
    return round(num / den, 4) if den else None


def classification_metrics(samples: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Per-class precision, recall and false-positive counts for the categorical label fields.

    precision(c) = TP / (TP + FP): of the records predicted as c, how many are labeled c.
    recall(c)    = TP / (TP + FN): of the records labeled c, how many are predicted as c.
    A ratio whose denominator is 0 is null (undefined), never invented.
    """
    fields_out: Dict[str, Any] = {}
    categorical = tuple(ENUM_LABEL_FIELDS) + BOOL_LABEL_FIELDS
    for field in categorical:
        rows = [s for s in samples if field in s["labels"]]
        if not rows:
            continue
        classes = set()
        counts: Dict[Any, Dict[str, int]] = {}

        def stat(c: Any) -> Dict[str, int]:
            return counts.setdefault(c, {"tp": 0, "fp": 0, "fn": 0})

        missing_pred = 0
        for s in rows:
            gold = s["labels"][field]
            pred = s["prediction"].get(field)
            classes.add(gold)
            if pred is None:
                missing_pred += 1
                stat(gold)["fn"] += 1
                continue
            classes.add(pred)
            if pred == gold:
                stat(gold)["tp"] += 1
            else:
                stat(pred)["fp"] += 1
                stat(gold)["fn"] += 1
        per_class = {}
        precisions = []
        recalls = []
        for c in sorted(classes, key=lambda x: (str(type(x)), str(x))):
            st = stat(c)
            p = _ratio(st["tp"], st["tp"] + st["fp"])
            rc = _ratio(st["tp"], st["tp"] + st["fn"])
            if p is not None:
                precisions.append(p)
            if rc is not None:
                recalls.append(rc)
            per_class[str(c).lower() if isinstance(c, bool) else str(c)] = {
                "true_positives": st["tp"],
                "false_positives": st["fp"],
                "false_negatives": st["fn"],
                "precision": p,
                "recall": rc,
            }
        fields_out[field] = {
            "labeled": len(rows),
            "predictions_missing": missing_pred,
            "false_positive_count": sum(st["fp"] for st in counts.values()),
            "macro_precision": round(sum(precisions) / len(precisions), 4) if precisions else None,
            "macro_recall": round(sum(recalls) / len(recalls), 4) if recalls else None,
            "per_class": per_class,
        }
    not_computed = {
        f: "Ordinal 1-5 score; per-class precision/recall are not defined for it here. See agreement (exact match)."
        for f in INT_LABEL_FIELDS
        if any(f in s["labels"] for s in samples)
    }
    for f in categorical:
        if f not in fields_out:
            not_computed[f] = "No scored record has a human label for this field."
    return {
        "fields": fields_out,
        "not_computed": not_computed,
        "definitions": (
            "Per class: precision = TP/(TP+FP), recall = TP/(TP+FN); false_positive_count is the number of "
            "records predicted as a class whose human label is a different class. null means undefined "
            "(zero denominator). macro_* averages over classes where the ratio is defined."
        ),
    }


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check_confirmation_evidence(conf: Optional[Dict[str, Any]], dataset_path: Optional[str | Path]) -> Dict[str, Any]:
    """Check that the source confirmation points at a stored local evidence file with a recorded hash.

    The evidence file must exist, its current SHA-256 must equal the recorded --confirmation-sha256,
    and the evidence file must contain the SHA-256 of the labeling file being evaluated, so it is tied
    to this dataset. None of this proves the data is a real customer RFQ.
    """
    info: Dict[str, Any] = {
        "evidence_file": None,
        "evidence_sha256_recorded": None,
        "evidence_sha256_current": None,
        "dataset_sha256": None,
        "evidence_binds_dataset": False,
        "problems": [],
    }
    conf = conf or {}
    evidence = conf.get("evidence_file")
    recorded = (conf.get("evidence_sha256") or "").strip().lower() or None
    info["evidence_sha256_recorded"] = recorded
    if dataset_path is not None and Path(dataset_path).is_file():
        info["dataset_sha256"] = _sha256_file(Path(dataset_path))
    if not evidence:
        info["problems"].append(
            "confirmation_evidence_missing: --confirmation-evidence <local evidence file> is required; "
            "free-text --confirmed-by/--confirmation-ref alone is not enough."
        )
        return info
    info["evidence_file"] = str(evidence)
    ep = Path(evidence)
    if not ep.is_file():
        info["problems"].append(f"confirmation_evidence_missing: evidence file not found: {ep}")
        return info
    current = _sha256_file(ep)
    info["evidence_sha256_current"] = current
    if not recorded:
        info["problems"].append(
            "confirmation_evidence_hash_missing: --confirmation-sha256 <recorded SHA-256 of the evidence file> is required."
        )
    elif recorded != current:
        info["problems"].append(
            "confirmation_evidence_hash_changed: the evidence file hash does not match the recorded --confirmation-sha256."
        )
    if dataset_path is None:
        info["problems"].append("confirmation_evidence_unbound: store evaluation has no labeling file to bind.")
    elif info["dataset_sha256"] is None:
        info["problems"].append("confirmation_evidence_unbound: labeling file not found for binding.")
    else:
        try:
            text = ep.read_text(encoding="utf-8", errors="replace").lower()
        except OSError as exc:
            text = ""
            info["problems"].append(f"confirmation_evidence_unreadable: {exc}")
        if info["dataset_sha256"] in text:
            info["evidence_binds_dataset"] = True
        elif not any(p.startswith("confirmation_evidence_unreadable") for p in info["problems"]):
            info["problems"].append(
                "confirmation_evidence_not_bound_to_dataset: the evidence file does not contain the SHA-256 of "
                "this labeling file."
            )
    return info


def _confirmation_problems(conf: Optional[Dict[str, Any]]) -> List[str]:
    if not conf or not conf.get("confirmed"):
        return [
            "source_not_confirmed: no named person confirmed that this dataset is real, authorized, "
            "desensitized RFQ data (--confirm-real-source --confirmed-by <name> --confirmation-ref <ref>)."
        ]
    problems = []
    if _is_blank(conf.get("confirmed_by")):
        problems.append("source_not_confirmed: --confirmed-by <name> is required.")
    if _is_blank(conf.get("confirmation_ref")):
        problems.append("source_not_confirmed: --confirmation-ref <written authorization/review reference> is required.")
    return problems


def _score(
    samples: List[Dict[str, Any]],
    *,
    total_records: int,
    unlabeled: int,
    invalid: List[Dict[str, str]],
    source: Dict[str, Any],
    backend: str,
    source_confirmation: Optional[Dict[str, Any]] = None,
    store_source: bool = False,
) -> Dict[str, Any]:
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
                "real_evaluation_blockers": ["no_usable_human_labels"],
                "message": (
                    "No usable human labels were found, so nothing was scored. Labels are never inferred. "
                    "Provide labels via 'labels': {...} or label_<field> columns, or review inquiries in the store."
                ),
            }
        )
        return result

    demo_scored = sum(1 for s in samples if s["is_demo"])
    eligible = sum(1 for s in samples if s.get("real_eligible"))
    blockers: List[str] = []
    if demo_scored:
        blockers.append(
            f"non_real_records_scored: {demo_scored} of {len(samples)} scored records are marked demo, example, "
            "synthetic, or simulated."
        )
    if store_source:
        blockers.append(
            "store_source_unconfirmed: inquiry-store reviews carry no labeling-spec origin, desensitization, "
            "record_id, or labeler metadata, so labeling-check cannot accept them as real desensitized RFQs. "
            "Evaluate a labeling-spec file with --input instead."
        )
    else:
        not_eligible = len(samples) - eligible
        if not_eligible:
            blockers.append(
                f"not_eligible_by_labeling_check: {not_eligible} of {len(samples)} scored records are not accepted "
                "by labeling-check as real desensitized RFQ rows (see real_evaluation_eligibility)."
            )
    blockers.extend(_confirmation_problems(source_confirmation))
    evidence_info = None
    if not store_source:
        evidence_info = check_confirmation_evidence(
            source_confirmation, (source_confirmation or {}).get("dataset_path") or source.get("path")
        )
        if source_confirmation and source_confirmation.get("confirmed"):
            blockers.extend(evidence_info["problems"])

    agreement = _agreement(samples)
    real = not blockers
    result.update(
        {
            "evaluated": real,
            "evaluation_status": EVALUATED_LABELED if real else NOT_EVALUATED,
            "labeled_accuracy_on_caller_claimed_source": agreement["mean_dimension_accuracy"] if real else None,
            "labeled_accuracy_on_caller_claimed_source_note": (
                "Mean dimension agreement between Jev predictions and the supplied labels. When it is not null, the "
                "source confirmation and the evidence file are claims made by the caller and have not been "
                "independently verified, so this is not measured real-world accuracy. The former field name was removed because it suggested otherwise."
            ),
            "demo_records_scored": demo_scored,
            "demo_only": demo_scored == len(samples),
            "real_evaluation_blockers": blockers,
            "source_confirmation": {
                "confirmed": bool(source_confirmation and source_confirmation.get("confirmed")),
                "confirmed_by": (source_confirmation or {}).get("confirmed_by"),
                "confirmation_ref": (source_confirmation or {}).get("confirmation_ref"),
                "confirming_operator": (source_confirmation or {}).get("confirming_operator"),
                "independently_verified": False,
                "evidence": (
                    {k: v for k, v in evidence_info.items() if k != "problems"} if evidence_info is not None else None
                ),
                "claim_type": "caller_claim",
                "note": (
                    "The source confirmation is a claim made by the caller (--confirmed-by / --confirmation-ref). "
                    "A self-declared origin of real_desensitized is not proof either. Jev records the claim, and the "
                    "authenticated operator when operators are configured, but cannot verify that the data is real, "
                    "authorized, or desensitized. A real evaluation status therefore depends on the honesty of that "
                    "human confirmation. A stored evidence file with a matching hash only shows that the recorded "
                    "file has not changed; it is not independent proof that the data is a real customer RFQ."
                ),
            },
        }
    )
    if real:
        result.update(agreement)
        result["classification_metrics"] = classification_metrics(samples)
        result["scope_note"] = SCOPE_NOTE
    else:
        result["accuracy"] = None
        result["demo_consistency"] = dict(
            agreement,
            is_real_evaluation=False,
            note=(
                "Agreement between Jev predictions and the supplied labels on these records only. This is NOT a "
                "real evaluation: the evaluation status stays 未评测 because the records are demo/example/synthetic "
                "or their source is not confirmed as real desensitized RFQs."
            ),
        )
        result["classification_metrics"] = None
        result["classification_metrics_note"] = (
            "Precision, recall, and false-positive counts are reported only when a real evaluation is allowed. "
            "They are omitted here because: " + " ".join(blockers)
        )
        result["message"] = (
            "Scored records exist, but this is not a real evaluation. evaluation_status stays 未评测. "
            "See demo_consistency for the agreement figure, which is not a real evaluation."
        )
    if demo_scored:
        result["demo_note"] = (
            f"{demo_scored} of {len(samples)} scored records are marked demo/example/synthetic (fictional data); "
            "scores on demo data are not real-world accuracy."
        )
    return result


def _predict(engine: JevEngine, payload: Dict[str, Any]) -> Dict[str, Any]:
    return engine.decide("inquiry_classification", payload)["decision"]


def evaluate_file(
    input_path: str | Path,
    *,
    backend: str = "heuristic",
    source_confirmation: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Score a labeled file. Real evaluation only if every scored row is accepted by labeling-check
    as a real desensitized RFQ row and a named person confirmed the source."""
    from .labeling import LabelingInputError, check_labeling_file, load_labeling_file

    path = Path(input_path)
    try:
        loaded = load_labeling_file(path)
        check = check_labeling_file(path, backend=backend)
    except LabelingInputError as exc:
        raise EvaluationInputError(str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise EvaluationInputError(str(exc)) from exc
    checks = check["records"]
    engine = JevEngine(backend=backend)
    samples: List[Dict[str, Any]] = []
    invalid: List[Dict[str, str]] = []
    unlabeled = 0
    eligibility: List[Dict[str, Any]] = []
    for idx, (meta, record, location) in enumerate(loaded):
        row_check = checks[idx] if idx < len(checks) else {"eligible_for_real_evaluation": False, "exclusion_reasons": ["not_checked"]}
        if meta.get("_row_error"):
            invalid.append({"location": location, "message": f"{location}: {meta['_row_error']}"})
            continue
        labels, problems = _extract_labels(record, location)
        if isinstance(record.get("input"), dict):
            payload = dict(record["input"])
        else:
            payload = _strip_label_keys(record)
            payload.pop("input", None)
        merged = dict(payload)
        for k in ("is_demo", "example", "synthetic", "origin", "dataset_origin"):
            if k in meta and k not in merged:
                merged[k] = meta[k]
            if k in record and k not in merged:
                merged[k] = record[k]
        is_demo = _looks_demo(merged) or _looks_demo(record) or _looks_demo(meta)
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
        clean_payload = {k: v for k, v in payload.items() if k not in (
            "record_id", "origin", "desensitized", "labeler", "labeled_at", "second_labeler",
            "adjudication_status", "is_demo", "synthetic", "dataset_origin", "spec_version",
        )}
        try:
            validate_input("inquiry_classification", clean_payload)
            prediction = _predict(engine, clean_payload)
        except JevValidationError as exc:
            invalid.append({"location": location, "message": f"{location}: inquiry input invalid: {exc}"})
            continue
        real_eligible = bool(row_check.get("eligible_for_real_evaluation")) and not is_demo
        samples.append(
            {
                "location": location,
                "labels": norm,
                "prediction": prediction,
                "is_demo": is_demo,
                "real_eligible": real_eligible,
            }
        )
        eligibility.append(
            {
                "location": location,
                "record_id": row_check.get("record_id"),
                "eligible_for_real_evaluation": real_eligible,
                "exclusion_reasons": row_check.get("exclusion_reasons", []),
            }
        )
    result = _score(
        samples,
        total_records=len(loaded),
        unlabeled=unlabeled,
        invalid=invalid,
        source={"type": "file", "path": str(path)},
        backend=backend,
        source_confirmation=source_confirmation,
    )
    result["real_evaluation_eligibility"] = {
        "checked_by": "labeling-check (docs/RFQ_LABELING_SPEC.md)",
        "scored_records_eligible": sum(1 for e in eligibility if e["eligible_for_real_evaluation"]),
        "records": eligibility[:200],
    }
    return result


def evaluate_store(
    conn: sqlite3.Connection, *, source_confirmation: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    rows = conn.execute(
        "SELECT i.id, i.is_demo, i.source_type, c.decision_json AS original, r.status, r.effective_decision_json "
        "FROM inquiries i "
        "LEFT JOIN classifications c ON c.inquiry_id = i.id AND c.scenario = 'inquiry_classification' AND c.is_latest = 1 "
        "LEFT JOIN reviews r ON r.id = (SELECT MAX(r2.id) FROM reviews r2 WHERE r2.inquiry_id = i.id) "
        "WHERE i.id NOT IN (SELECT inquiry_id FROM inquiry_deletions) "
        "ORDER BY i.id"
    ).fetchall()
    samples: List[Dict[str, Any]] = []
    invalid: List[Dict[str, str]] = []
    unlabeled = 0
    rejected = 0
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
            {
                "location": loc,
                "labels": labels,
                "prediction": original,
                "is_demo": bool(row["is_demo"]) or row["source_type"] == "demo",
                "real_eligible": False,
            }
        )
    result = _score(
        samples,
        total_records=len(rows),
        unlabeled=unlabeled,
        invalid=invalid,
        source={"type": "store", "label_source": "latest human review per inquiry"},
        backend="stored_original_prediction",
        source_confirmation=source_confirmation,
        store_source=True,
    )
    result["records_rejected_not_labeled"] = rejected
    result["label_rule"] = (
        "approved = original Jev values confirmed by the reviewer; corrected = only the fields the reviewer changed; "
        "rejected and unreviewed inquiries are not labels."
    )
    return result
