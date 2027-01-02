"""A small JSON Schema checker for the published Jev decision schema.

The standard-library test job has no jsonschema package. This checker covers the keywords
that schema uses: type, const, enum, required, properties, additionalProperties, items,
minItems, minLength, minimum, maximum, pattern, anyOf, allOf, if/then, and nullable type lists.
"""

from __future__ import annotations

import re
from typing import Any, List


def schema_errors(instance: Any, schema: dict, path: str = "$") -> List[str]:
    errors: List[str] = []
    if "anyOf" in schema:
        if not any(not schema_errors(instance, option, path) for option in schema["anyOf"]):
            errors.append(f"{path}: matches none of anyOf")
        return errors
    if "allOf" in schema:
        for option in schema["allOf"]:
            errors.extend(schema_errors(instance, option, path))
    if "if" in schema:
        if not schema_errors(instance, schema["if"], path) and "then" in schema:
            errors.extend(schema_errors(instance, schema["then"], path))
    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}")
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: {instance!r} is not in the enum")
    if "type" in schema and not _matches_type(instance, schema["type"]):
        errors.append(f"{path}: expected type {schema['type']}, got {type(instance).__name__}")
        return errors
    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: shorter than minLength")
        if "pattern" in schema and re.search(schema["pattern"], instance) is None:
            errors.append(f"{path}: does not match pattern")
    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: below minimum")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: above maximum")
    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: fewer than minItems")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, item in enumerate(instance):
                errors.extend(schema_errors(item, item_schema, f"{path}[{index}]"))
    if isinstance(instance, dict):
        for key in schema.get("required", ()):
            if key not in instance:
                errors.append(f"{path}: missing {key}")
        properties = schema.get("properties") or {}
        if schema.get("additionalProperties") is False:
            extra = sorted(set(instance) - set(properties))
            if extra:
                errors.append(f"{path}: unexpected keys {extra}")
        for key, value in instance.items():
            if key in properties:
                errors.extend(schema_errors(value, properties[key], f"{path}.{key}"))
    return errors


def _matches_type(instance: Any, expected: Any) -> bool:
    names = expected if isinstance(expected, list) else [expected]
    for name in names:
        if name == "object" and isinstance(instance, dict):
            return True
        if name == "array" and isinstance(instance, list):
            return True
        if name == "string" and isinstance(instance, str):
            return True
        if name == "boolean" and isinstance(instance, bool):
            return True
        if name == "integer" and isinstance(instance, int) and not isinstance(instance, bool):
            return True
        if name == "number" and isinstance(instance, (int, float)) and not isinstance(instance, bool):
            return True
        if name == "null" and instance is None:
            return True
    return False
