"""Configurable InquiryOS taxonomy: extra category values and custom fields.

A taxonomy config is an optional JSON file. Without a config, Jev behaves exactly as
before: the built-in category values and the fixed ``inquiry_classification`` output
schema are unchanged.

Config format::

    {
      "extra_categories": {
        "industry": [{"value": "plastics", "keywords": ["injection molding", "\u6ce8\u5851"]}]
      },
      "custom_fields": [
        {"name": "region", "type": "enum", "values": ["europe", "asia"],
         "keywords": {"europe": ["germany", "poland"], "asia": ["vietnam"]}},
        {"name": "internal_note", "type": "text"}
      ]
    }

Extra category values and custom field values are stored separately from the original
Jev prediction (which keeps its fixed schema). Keyword hints are configured by the
user and are not evaluated predictions.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .backends.heuristic import _contains_any_words, _flatten_text, _normalize_inquiry_payload
from .inquiry_classification import (
    BUYING_STAGES,
    CUSTOMER_TYPES,
    INDUSTRIES,
    INQUIRY_TYPES,
    PRODUCT_CATEGORIES,
)

CATEGORY_DIMENSIONS: Dict[str, Tuple[str, ...]] = {
    "inquiry_type": INQUIRY_TYPES,
    "customer_type": CUSTOMER_TYPES,
    "industry": INDUSTRIES,
    "product_category": PRODUCT_CATEGORIES,
    "buying_stage": BUYING_STAGES,
}

RESERVED_FIELD_NAMES = set(CATEGORY_DIMENSIONS) | {
    "purchase_intent_score",
    "urgency_score",
    "is_spam",
    "probabilities_available",
    "triage_inquiry_type",
    "triage_next_branch",
    "triage_priority",
    "status",
    "reviewer",
    "note",
}

_VALUE_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,63}$")
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class TaxonomyConfigError(ValueError):
    """Raised when a taxonomy config file is missing or invalid."""


def _keywords(value: Any, where: str) -> Tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(k, str) and k.strip() for k in value):
        raise TaxonomyConfigError(f"{where}: keywords must be a list of non-empty strings.")
    return tuple(k.strip().lower() for k in value)


def validate_taxonomy_config(data: Any) -> Dict[str, Any]:
    """Validate and normalize a taxonomy config object. Raises TaxonomyConfigError."""
    if not isinstance(data, dict):
        raise TaxonomyConfigError("Taxonomy config must be a JSON object.")
    unknown = sorted(set(data) - {"extra_categories", "custom_fields"})
    if unknown:
        raise TaxonomyConfigError(
            f"Unknown taxonomy config key(s): {', '.join(unknown)}. Allowed: extra_categories, custom_fields."
        )

    extra_in = data.get("extra_categories")
    if extra_in is None:
        extra_in = {}
    if not isinstance(extra_in, dict):
        raise TaxonomyConfigError("'extra_categories' must be an object keyed by dimension name.")
    extra: Dict[str, List[Dict[str, Any]]] = {}
    for dim, entries in extra_in.items():
        if dim not in CATEGORY_DIMENSIONS:
            raise TaxonomyConfigError(
                f"extra_categories: unknown dimension {dim!r}. Allowed: {', '.join(CATEGORY_DIMENSIONS)}"
            )
        if not isinstance(entries, list):
            raise TaxonomyConfigError(f"extra_categories.{dim} must be a list.")
        seen = set(CATEGORY_DIMENSIONS[dim])
        norm_entries = []
        for i, entry in enumerate(entries):
            where = f"extra_categories.{dim}[{i}]"
            if not isinstance(entry, dict):
                raise TaxonomyConfigError(f"{where} must be an object with 'value' and 'keywords'.")
            bad = sorted(set(entry) - {"value", "keywords"})
            if bad:
                raise TaxonomyConfigError(f"{where}: unknown key(s): {', '.join(bad)}.")
            value = entry.get("value")
            if not isinstance(value, str) or not _VALUE_RE.match(value):
                raise TaxonomyConfigError(
                    f"{where}: 'value' must be a lowercase identifier (a-z, 0-9, _ or -), got {value!r}."
                )
            if value in seen:
                raise TaxonomyConfigError(
                    f"{where}: value {value!r} already exists for {dim} (built-in or duplicate)."
                )
            kws = _keywords(entry.get("keywords"), where)
            if not kws:
                raise TaxonomyConfigError(f"{where}: at least one keyword is required for {value!r}.")
            seen.add(value)
            norm_entries.append({"value": value, "keywords": list(kws)})
        if norm_entries:
            extra[dim] = norm_entries

    fields_in = data.get("custom_fields")
    if fields_in is None:
        fields_in = []
    if not isinstance(fields_in, list):
        raise TaxonomyConfigError("'custom_fields' must be a list.")
    fields: List[Dict[str, Any]] = []
    names = set()
    for i, field in enumerate(fields_in):
        where = f"custom_fields[{i}]"
        if not isinstance(field, dict):
            raise TaxonomyConfigError(f"{where} must be an object.")
        bad = sorted(set(field) - {"name", "type", "values", "keywords"})
        if bad:
            raise TaxonomyConfigError(f"{where}: unknown key(s): {', '.join(bad)}.")
        name = field.get("name")
        if not isinstance(name, str) or not _NAME_RE.match(name):
            raise TaxonomyConfigError(f"{where}: 'name' must be a lowercase identifier starting with a letter.")
        if name in RESERVED_FIELD_NAMES:
            raise TaxonomyConfigError(f"{where}: name {name!r} is reserved by built-in fields.")
        if name in names:
            raise TaxonomyConfigError(f"{where}: duplicate custom field name {name!r}.")
        names.add(name)
        ftype = field.get("type", "enum")
        if ftype not in ("enum", "text"):
            raise TaxonomyConfigError(f"{where}: 'type' must be 'enum' or 'text'.")
        norm: Dict[str, Any] = {"name": name, "type": ftype}
        if ftype == "enum":
            values = field.get("values")
            if (
                not isinstance(values, list)
                or not values
                or not all(isinstance(v, str) and _VALUE_RE.match(v) for v in values)
            ):
                raise TaxonomyConfigError(
                    f"{where}: enum field needs a non-empty 'values' list of lowercase identifiers."
                )
            if len(set(values)) != len(values):
                raise TaxonomyConfigError(f"{where}: duplicate values.")
            kw_in = field.get("keywords")
            if kw_in is None:
                kw_in = {}
            if not isinstance(kw_in, dict):
                raise TaxonomyConfigError(f"{where}: 'keywords' must be an object mapping value to keyword list.")
            kw_out = {}
            for v, kws in kw_in.items():
                if v not in values:
                    raise TaxonomyConfigError(f"{where}: keywords given for value {v!r} which is not in 'values'.")
                kw_out[v] = list(_keywords(kws, f"{where}.keywords.{v}"))
            norm["values"] = list(values)
            norm["keywords"] = kw_out
        else:
            if field.get("values") or field.get("keywords"):
                raise TaxonomyConfigError(f"{where}: text fields cannot define 'values' or 'keywords'.")
        fields.append(norm)

    return {"extra_categories": extra, "custom_fields": fields}


def load_taxonomy_config(path: str | Path) -> Dict[str, Any]:
    p = Path(path)
    if not p.exists():
        raise TaxonomyConfigError(f"Taxonomy config file not found: {p}")
    if p.is_dir():
        raise TaxonomyConfigError(f"Taxonomy config path is a directory, not a file: {p}")
    try:
        text = p.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise TaxonomyConfigError(f"Taxonomy config {p} is not valid UTF-8.") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise TaxonomyConfigError(f"Taxonomy config {p}: invalid JSON at line {exc.lineno}: {exc.msg}") from exc
    return validate_taxonomy_config(data)


def _payload_text(payload: Dict[str, Any]) -> str:
    email, crm = _normalize_inquiry_payload(payload)
    parts = [
        email.get("subject", ""),
        email.get("body", ""),
        crm.get("company", ""),
        crm.get("industry", ""),
        crm.get("stage", ""),
        crm.get("notes", ""),
        crm.get("country", ""),
        crm.get("website", ""),
    ]
    return _flatten_text(parts).lower()


def _hits(text: str, kws: Tuple[str, ...]) -> int:
    return sum(1 for kw in kws if _contains_any_words(text, (kw,)))


def allowed_values(config: Dict[str, Any], dimension: str) -> Tuple[str, ...]:
    extra = tuple(e["value"] for e in config.get("extra_categories", {}).get(dimension, []))
    return tuple(CATEGORY_DIMENSIONS[dimension]) + extra


def custom_field_map(config: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {f["name"]: f for f in config.get("custom_fields", [])}


def assign_taxonomy(
    payload: Dict[str, Any], config: Dict[str, Any], base_decision: Optional[Dict[str, Any]] = None
) -> Dict[str, Dict[str, Any]]:
    """Return {field: {"value": ..., "source": ...}} for configured dimensions and custom fields."""
    text = _payload_text(payload)
    out: Dict[str, Dict[str, Any]] = {}
    base_decision = base_decision or {}
    for dim in CATEGORY_DIMENSIONS:
        entries = config.get("extra_categories", {}).get(dim, [])
        if not entries:
            continue
        best: Optional[str] = None
        best_hits = 0
        for entry in entries:
            h = _hits(text, tuple(entry["keywords"]))
            if h > best_hits:
                best, best_hits = entry["value"], h
        if best is not None:
            out[dim] = {"value": best, "source": "config_keyword"}
        else:
            out[dim] = {"value": base_decision.get(dim), "source": "jev_original"}
    for field in config.get("custom_fields", []):
        name = field["name"]
        if field["type"] == "text":
            out[name] = {"value": None, "source": "unset"}
            continue
        best = None
        best_hits = 0
        for v in field["values"]:
            h = _hits(text, tuple(field["keywords"].get(v, [])))
            if h > best_hits:
                best, best_hits = v, h
        if best is not None:
            out[name] = {"value": best, "source": "config_keyword"}
        else:
            out[name] = {
                "value": "unknown" if "unknown" in field["values"] else None,
                "source": "unset",
            }
    return out
