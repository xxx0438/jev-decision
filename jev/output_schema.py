"""JSON Schema for the Jev decision envelope.

The schema is generated from the same field tables that ``validate_envelope`` uses, so the
published file and the runtime check cannot drift apart. ``schema_version`` stays ``1.0.0``.
``missing_fields`` and ``quote_readiness`` are optional in the schema so decisions stored by
older versions still validate. Current heuristic and LLM decisions always include them for
``inquiry_triage`` and ``inquiry_classification``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

from .models import (
    EVALUATION_STATUS_DEFAULT,
    SCENARIO_SCHEMAS,
    SCHEMA_VERSION,
    VALID_BACKENDS,
    VALID_MODES,
    VALID_REASON_CODES,
    VALID_SCENARIOS,
)

SCHEMA_ID = f"https://github.com/xxx0438/jev-decision/schemas/jev-decision-output-{SCHEMA_VERSION}.schema.json"
SCHEMA_FILENAME = f"jev-decision-output-{SCHEMA_VERSION}.schema.json"


def _field_schema(rule: Dict[str, Any]) -> Dict[str, Any]:
    kind = rule["type"]
    if kind == "enum":
        schema: Dict[str, Any] = {"type": "string", "enum": list(rule["enum"])}
    elif kind == "bool":
        schema = {"type": "boolean"}
    elif kind == "int":
        schema = {"type": "integer"}
        if "min" in rule:
            schema["minimum"] = rule["min"]
        if "max" in rule:
            schema["maximum"] = rule["max"]
    elif kind == "float":
        schema = {"type": "number"}
        if "min" in rule:
            schema["minimum"] = rule["min"]
        if "max" in rule:
            schema["maximum"] = rule["max"]
    elif kind == "str":
        schema = {"type": "string", "minLength": 1}
    elif kind == "list":
        schema = {"type": "array", "items": _field_schema(rule["items"])}
    elif kind == "object":
        schema = _object_schema(rule["fields"])
    else:
        raise ValueError(f"Unsupported field type: {kind}")
    if rule.get("nullable"):
        return {"anyOf": [schema, {"type": "null"}]}
    return schema


def _object_schema(fields: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    required = [name for name, rule in fields.items() if not rule.get("optional")]
    return {
        "type": "object",
        "additionalProperties": False,
        "required": required,
        "properties": {name: _field_schema(rule) for name, rule in fields.items()},
    }


def decision_output_schema() -> Dict[str, Any]:
    """Return the JSON Schema for one Jev decision envelope."""
    scenarios: List[Dict[str, Any]] = []
    for name in sorted(VALID_SCENARIOS):
        scenarios.append({
            "if": {"properties": {"scenario": {"const": name}}, "required": ["scenario"]},
            "then": {"properties": {"decision": _object_schema(SCENARIO_SCHEMAS[name]["fields"])}},
        })
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": "Jev decision envelope",
        "description": (
            "Output of jev_decide and the other Jev decision commands. "
            "schema_version 1.0.0. Evaluation status stays 未评测 until a real labeled set is measured."
        ),
        "type": "object",
        "additionalProperties": False,
        "required": [
            "schema_version", "scenario", "decision_id", "decision", "confidence",
            "reason_codes", "engine", "evaluated", "evaluation_status",
        ],
        "properties": {
            "schema_version": {"type": "string", "const": SCHEMA_VERSION},
            "scenario": {"type": "string", "enum": sorted(VALID_SCENARIOS)},
            "decision_id": {"type": "string", "pattern": "^jev-[0-9a-f]{12}$"},
            "decision": {"type": "object"},
            "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            "reason_codes": {
                "type": "array",
                "minItems": 1,
                "items": {"type": "string", "enum": sorted(VALID_REASON_CODES)},
            },
            "engine": {
                "type": "object",
                "additionalProperties": False,
                "required": ["backend", "mode", "model", "fallback_from"],
                "properties": {
                    "backend": {"type": "string", "enum": sorted(VALID_BACKENDS)},
                    "mode": {"type": "string", "enum": sorted(VALID_MODES)},
                    "model": {"type": ["string", "null"]},
                    "fallback_from": {"type": ["string", "null"]},
                },
            },
            "evaluated": {"type": "boolean"},
            "evaluation_status": {"type": "string", "minLength": 1},
        },
        "allOf": scenarios,
        "examples": [{"evaluation_status": EVALUATION_STATUS_DEFAULT}],
    }


def schema_path() -> Path:
    return Path(__file__).resolve().parent.parent / "schemas" / SCHEMA_FILENAME


def write_schema(path: Path | None = None) -> Path:
    target = path or schema_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(decision_output_schema(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target
