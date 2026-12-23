"""Input and output schema validation for Jev decisions."""

from __future__ import annotations

from typing import Any, Dict, List

from .models import (
    SCHEMA_VERSION,
    SCENARIO_SCHEMAS,
    VALID_BACKENDS,
    VALID_MODES,
    VALID_REASON_CODES,
    VALID_SCENARIOS,
)


class JevValidationError(ValueError):
    """Raised when an input payload or decision output violates the Jev schema."""


def validate_scenario(scenario: str) -> str:
    if not isinstance(scenario, str) or scenario not in VALID_SCENARIOS:
        allowed = ", ".join(sorted(VALID_SCENARIOS))
        raise JevValidationError(
            f"Unknown scenario '{scenario}'. Allowed scenarios: {allowed}"
        )
    return scenario


def _has_non_empty_content(obj: Any) -> bool:
    if obj is None:
        return False
    if isinstance(obj, str):
        return bool(obj.strip())
    if isinstance(obj, (list, tuple, set)):
        return any(_has_non_empty_content(item) for item in obj)
    if isinstance(obj, dict):
        return any(_has_non_empty_content(v) for v in obj.values())
    return True


# inquiry_triage input field types (see docs/SCHEMA.md)
_INQUIRY_EMAIL_TEXT_FIELDS = ("subject", "body", "sender", "received_at")
_INQUIRY_CRM_TEXT_FIELDS = (
    "company",
    "industry",
    "country",
    "stage",
    "notes",
    "last_contact",
    "website",
    "source",
    "contact_name",
    "match_status",
)


def _check_text_field(container: Dict[str, Any], key: str, label: str) -> None:
    if key in container and container[key] is not None and not isinstance(container[key], str):
        raise JevValidationError(
            f"Field '{label}' must be a string, got {type(container[key]).__name__}."
        )


def _validate_inquiry_field_types(payload: Dict[str, Any]) -> None:
    """Reject inquiry_triage fields whose types would be silently misread by the engine."""
    email = payload.get("email")
    if isinstance(email, dict):
        for key in _INQUIRY_EMAIL_TEXT_FIELDS:
            _check_text_field(email, key, f"email.{key}")
        attachments = email.get("attachments")
        if attachments is not None:
            if isinstance(attachments, str):
                pass  # a single filename is accepted
            elif isinstance(attachments, list):
                for idx, item in enumerate(attachments):
                    if not isinstance(item, str):
                        raise JevValidationError(
                            f"Field 'email.attachments[{idx}]' must be a string, got {type(item).__name__}."
                        )
            else:
                raise JevValidationError(
                    "Field 'email.attachments' must be an array of filename strings "
                    f"(or a single string), got {type(attachments).__name__}."
                )
    crm = payload.get("crm")
    if isinstance(crm, dict):
        for key in _INQUIRY_CRM_TEXT_FIELDS:
            _check_text_field(crm, key, f"crm.{key}")
    for key in _INQUIRY_EMAIL_TEXT_FIELDS:
        _check_text_field(payload, key, key)
    for key in _INQUIRY_CRM_TEXT_FIELDS:
        _check_text_field(payload, key, key)
    if "attachments" in payload and payload["attachments"] is not None and not isinstance(email, dict):
        flat_attachments = payload["attachments"]
        if not isinstance(flat_attachments, (str, list)) or (
            isinstance(flat_attachments, list) and not all(isinstance(i, str) for i in flat_attachments)
        ):
            raise JevValidationError(
                "Field 'attachments' must be an array of filename strings (or a single string)."
            )


def validate_input(scenario: str, payload: Any) -> Dict[str, Any]:
    """Validate minimal structural requirements for scenario input payloads."""
    validate_scenario(scenario)
    if not isinstance(payload, dict):
        raise JevValidationError("Input payload must be a JSON object (dict).")
    if not payload or not _has_non_empty_content(payload):
        raise JevValidationError("Input payload cannot be empty.")

    if scenario in ("inquiry_triage", "inquiry_classification"):
        email = payload.get("email")
        crm = payload.get("crm")
        flat_email_keys = {"subject", "body", "sender", "received_at", "attachments"}
        flat_crm_keys = {
            "company",
            "industry",
            "country",
            "stage",
            "notes",
            "last_contact",
            "website",
            "source",
            "contact_name",
            "match_status",
        }
        has_email = isinstance(email, dict) and _has_non_empty_content(email)
        has_crm = isinstance(crm, dict) and _has_non_empty_content(crm)
        has_flat = any(
            k in payload and _has_non_empty_content(payload[k])
            for k in (flat_email_keys | flat_crm_keys)
        )
        if email is not None and not isinstance(email, dict):
            raise JevValidationError("Field 'email' must be an object when provided.")
        if crm is not None and not isinstance(crm, dict):
            raise JevValidationError("Field 'crm' must be an object when provided.")
        if not (has_email or has_crm or has_flat):
            raise JevValidationError(
                f"{scenario} requires at least one non-empty 'email' object, 'crm' object, or flat inquiry/CRM field."
            )
        _validate_inquiry_field_types(payload)

    elif scenario == "search_rag":
        if not (
            _has_non_empty_content(payload.get("query"))
            or _has_non_empty_content(payload.get("claim"))
        ):
            raise JevValidationError(
                "search_rag requires at least one of 'query' or 'claim'."
            )
        if not (
            _has_non_empty_content(payload.get("document"))
            or _has_non_empty_content(payload.get("passage"))
            or _has_non_empty_content(payload.get("retrieved_text"))
        ):
            raise JevValidationError(
                "search_rag requires 'document', 'passage', or 'retrieved_text'."
            )

    elif scenario == "content_moderation":
        if not (
            _has_non_empty_content(payload.get("text"))
            or _has_non_empty_content(payload.get("content"))
            or _has_non_empty_content(payload.get("body"))
        ):
            raise JevValidationError(
                "content_moderation requires 'text', 'content', or 'body'."
            )

    return payload


def validate_decision_fields(scenario: str, decision: Any) -> None:
    """Strictly validate scenario-specific fixed fields and enum values."""
    validate_scenario(scenario)
    if not isinstance(decision, dict):
        raise JevValidationError("Envelope field 'decision' must be an object.")

    spec = SCENARIO_SCHEMAS[scenario]["fields"]
    expected_keys = set(spec.keys())
    actual_keys = set(decision.keys())

    missing = sorted(expected_keys - actual_keys)
    extra = sorted(actual_keys - expected_keys)
    if missing:
        raise JevValidationError(
            f"Decision for '{scenario}' missing required fields: {missing}"
        )
    if extra:
        raise JevValidationError(
            f"Decision for '{scenario}' contains unexpected extra fields: {extra}"
        )

    for field_name, rule in spec.items():
        value = decision[field_name]
        ftype = rule["type"]
        if ftype == "enum":
            if not isinstance(value, str) or value not in rule["enum"]:
                raise JevValidationError(
                    f"Field '{field_name}' got invalid value {value!r}; allowed: {rule['enum']}"
                )
        elif ftype == "bool":
            if not isinstance(value, bool):
                raise JevValidationError(
                    f"Field '{field_name}' must be a boolean, got {type(value).__name__}"
                )
        elif ftype == "int":
            if isinstance(value, bool) or not isinstance(value, int):
                raise JevValidationError(
                    f"Field '{field_name}' must be an integer, got {type(value).__name__}"
                )
            if "min" in rule and value < rule["min"]:
                raise JevValidationError(
                    f"Field '{field_name}' value {value} is below minimum {rule['min']}"
                )
            if "max" in rule and value > rule["max"]:
                raise JevValidationError(
                    f"Field '{field_name}' value {value} exceeds maximum {rule['max']}"
                )


def validate_envelope(envelope: Any) -> Dict[str, Any]:
    """Validate the full Jev decision envelope against the v1 schema."""
    if not isinstance(envelope, dict):
        raise JevValidationError("Decision envelope must be a JSON object.")

    required_top = {
        "schema_version",
        "scenario",
        "decision_id",
        "decision",
        "confidence",
        "reason_codes",
        "engine",
        "evaluated",
        "evaluation_status",
    }
    missing = sorted(required_top - set(envelope.keys()))
    extra = sorted(set(envelope.keys()) - required_top)
    if missing:
        raise JevValidationError(f"Envelope missing required fields: {missing}")
    if extra:
        raise JevValidationError(f"Envelope contains unexpected extra fields: {extra}")

    if envelope["schema_version"] != SCHEMA_VERSION:
        raise JevValidationError(
            f"Unsupported schema_version: {envelope['schema_version']!r}"
        )

    scenario = validate_scenario(envelope["scenario"])

    decision_id = envelope["decision_id"]
    if not isinstance(decision_id, str) or not decision_id.strip():
        raise JevValidationError("Envelope field 'decision_id' must be a non-empty string.")

    validate_decision_fields(scenario, envelope["decision"])

    confidence = envelope["confidence"]
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise JevValidationError("Envelope field 'confidence' must be a number in [0.0, 1.0].")
    if not (0.0 <= float(confidence) <= 1.0):
        raise JevValidationError(f"Confidence {confidence} out of range [0.0, 1.0].")

    reason_codes = envelope["reason_codes"]
    if not isinstance(reason_codes, list) or not reason_codes:
        raise JevValidationError("Envelope field 'reason_codes' must be a non-empty list.")
    invalid_reasons: List[Any] = [
        r for r in reason_codes if not isinstance(r, str) or r not in VALID_REASON_CODES
    ]
    if invalid_reasons:
        raise JevValidationError(f"Invalid reason_codes: {invalid_reasons}")

    engine = envelope["engine"]
    if not isinstance(engine, dict):
        raise JevValidationError("Envelope field 'engine' must be an object.")
    if engine.get("backend") not in VALID_BACKENDS:
        raise JevValidationError(f"Invalid engine.backend: {engine.get('backend')!r}")
    if engine.get("mode") not in VALID_MODES:
        raise JevValidationError(f"Invalid engine.mode: {engine.get('mode')!r}")
    if "model" not in engine or (engine["model"] is not None and not isinstance(engine["model"], str)):
        raise JevValidationError("engine.model must be a string or null.")
    if "fallback_from" not in engine or (
        engine["fallback_from"] is not None and not isinstance(engine["fallback_from"], str)
    ):
        raise JevValidationError("engine.fallback_from must be a string or null.")

    if not isinstance(envelope["evaluated"], bool):
        raise JevValidationError("Envelope field 'evaluated' must be a boolean.")
    if not isinstance(envelope["evaluation_status"], str) or not envelope["evaluation_status"].strip():
        raise JevValidationError("Envelope field 'evaluation_status' must be a non-empty string.")

    return envelope
