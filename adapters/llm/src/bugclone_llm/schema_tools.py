# SPDX-License-Identifier: Apache-2.0
"""Strict JSON-schema helpers: schema checking, value-free validation messages, output parsing,
OpenAI strict-mode compatibility and deterministic minimal instances (mock fallback)."""

from __future__ import annotations

import json
import re
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from jsonschema.exceptions import ValidationError as JsonSchemaValidationError

from bugclone_domain.enums import ModelErrorClass
from bugclone_domain.errors import ValidationFailedError
from bugclone_llm.errors import ModelError

MAX_VALIDATION_MESSAGES = 20
_FENCE_RE = re.compile(r"^```(?:json|JSON)?\s*\n(?P<body>.*)\n```\s*$", re.DOTALL)


def check_schema(schema: Any) -> None:
    """Raise :class:`ValidationFailedError` if ``schema`` is not a valid JSON object schema."""
    if not isinstance(schema, dict):
        raise ValidationFailedError("structured output schema must be a JSON object")
    if schema.get("type") not in (None, "object"):
        raise ValidationFailedError("structured output schema must describe a JSON object (type: object)")
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValidationFailedError(f"invalid JSON schema: {exc.message[:200]}") from None


def _json_path(parts: Any) -> str:
    out = "$"
    for part in parts:
        out += f"[{part}]" if isinstance(part, int) else f".{part}"
    return out


def _describe(error: JsonSchemaValidationError) -> str:
    """Describe a validation error without echoing instance values (they may carry data)."""
    validator = str(error.validator)
    value = error.validator_value
    if validator == "required":
        missing = [p for p in value if isinstance(error.instance, dict) and p not in error.instance]
        return f"missing required properties {missing}"
    if validator == "additionalProperties":
        extra: list[str] = []
        if isinstance(error.instance, dict) and isinstance(error.schema, dict):
            allowed = set(error.schema.get("properties", {}))
            extra = sorted(str(k) for k in error.instance if k not in allowed)[:10]
        return f"unexpected properties {extra}"
    if validator == "type":
        return f"expected type {value}"
    if validator == "enum":
        return f"value is not one of {json.dumps(value)[:200]}"
    if validator == "const":
        return f"value must equal {json.dumps(value)[:120]}"
    return f"violates {validator}={json.dumps(value, default=str)[:120]}"


def validation_errors(schema: dict[str, Any], instance: Any, *, limit: int = MAX_VALIDATION_MESSAGES) -> list[str]:
    """Return value-free validation messages (empty list = valid)."""
    validator = Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(instance), key=lambda e: [str(p) for p in e.absolute_path])
    return [f"{_json_path(e.absolute_path)}: {_describe(e)}" for e in errors[:limit]]


def parse_json_object(text: str) -> dict[str, Any]:
    """Parse model output text into a JSON object. Accepts a single fenced ```json block."""
    candidate = text.strip()
    match = _FENCE_RE.match(candidate)
    if match:
        candidate = match.group("body").strip()
    try:
        value = json.loads(candidate)
    except (json.JSONDecodeError, RecursionError):
        raise ModelError(ModelErrorClass.INVALID_SCHEMA, "model output is not valid JSON", retryable=False) from None
    if not isinstance(value, dict):
        raise ModelError(ModelErrorClass.INVALID_SCHEMA, "model output is not a JSON object", retryable=False)
    return value


def is_strict_compatible(schema: Any) -> bool:
    """True when every object schema closes ``additionalProperties`` and requires all properties
    (the subset accepted by OpenAI ``strict: true`` structured outputs)."""
    if isinstance(schema, list):
        return all(is_strict_compatible(s) for s in schema)
    if not isinstance(schema, dict):
        return True
    props = schema.get("properties")
    is_object = schema.get("type") == "object" or (isinstance(schema.get("type"), list) and "object" in schema["type"])
    if is_object or props is not None:
        if schema.get("additionalProperties") is not False:
            return False
        if set(schema.get("required", [])) != set((props or {}).keys()):
            return False
    for key in ("properties", "$defs", "definitions"):
        if isinstance(schema.get(key), dict) and not all(is_strict_compatible(s) for s in schema[key].values()):
            return False
    for key in ("items", "anyOf", "oneOf", "allOf"):
        if key in schema and not is_strict_compatible(schema[key]):
            return False
    return True


def _resolve_ref(ref: str, root: dict[str, Any]) -> dict[str, Any]:
    if not ref.startswith("#/"):
        return {}
    node: Any = root
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or part not in node:
            return {}
        node = node[part]
    return node if isinstance(node, dict) else {}


def minimal_instance(schema: dict[str, Any], *, root: dict[str, Any] | None = None, depth: int = 0) -> Any:
    """Deterministic smallest-effort instance of ``schema`` (used by the mock provider fallback)."""
    root = schema if root is None else root
    if depth > 32:
        return None
    if "$ref" in schema:
        return minimal_instance(_resolve_ref(schema["$ref"], root), root=root, depth=depth + 1)
    if "const" in schema:
        return schema["const"]
    if schema.get("enum"):
        return schema["enum"][0]
    if "default" in schema:
        return schema["default"]
    for key in ("anyOf", "oneOf"):
        if isinstance(schema.get(key), list) and schema[key]:
            return minimal_instance(schema[key][0], root=root, depth=depth + 1)
    if isinstance(schema.get("allOf"), list) and schema["allOf"]:
        merged: dict[str, Any] = {}
        for part in schema["allOf"]:
            merged.update(part)
        return minimal_instance(merged, root=root, depth=depth + 1)
    typ = schema.get("type")
    if isinstance(typ, list):
        typ = typ[0] if typ else None
    if typ == "object" or (typ is None and "properties" in schema):
        props: dict[str, Any] = schema.get("properties", {})
        return {
            name: minimal_instance(props.get(name, {}), root=root, depth=depth + 1)
            for name in schema.get("required", [])
        }
    if typ == "array":
        count = int(schema.get("minItems", 0))
        item_schema = schema.get("items", {}) if isinstance(schema.get("items"), dict) else {}
        return [minimal_instance(item_schema, root=root, depth=depth + 1) for _ in range(count)]
    if typ == "string":
        return "x" * int(schema.get("minLength", 0))
    if typ in ("integer", "number"):
        low = schema.get("minimum", schema.get("exclusiveMinimum"))
        value: float = (
            0 if low is None else low + (1 if "exclusiveMinimum" in schema and "minimum" not in schema else 0)
        )
        return int(value) if typ == "integer" else value
    if typ == "boolean":
        return False
    if typ == "null":
        return None
    return None
