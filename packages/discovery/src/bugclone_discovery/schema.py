# SPDX-License-Identifier: Apache-2.0
"""Dependency-free JSON Schema subset (OpenAPI 3.0/3.1) used by the discovery engine.

Covers what API exploration needs: local ``$ref`` resolution, ``allOf`` merging, nullable unions,
validation of response bodies (contract conformance) and typed value generation (valid, boundary and
intentionally invalid inputs). Validation errors name JSON paths and rule kinds, never values.
"""

from __future__ import annotations

import random
import re
import string
from collections.abc import Mapping
from typing import Any

MAX_DEPTH = 16
MAX_ERRORS = 20
MAX_PATTERN_LEN = 200
_NUMBER_TYPES = ("integer", "number")


class SchemaResolver:
    """Resolve and validate schemas of one OpenAPI document (local references only)."""

    def __init__(self, document: Mapping[str, Any]) -> None:
        self.document = document

    # ------------------------------------------------------------------ resolution
    def _lookup(self, ref: str) -> dict[str, Any]:
        if not ref.startswith("#/"):
            return {}
        node: Any = self.document
        for part in ref[2:].split("/"):
            key = part.replace("~1", "/").replace("~0", "~")
            if not isinstance(node, Mapping) or key not in node:
                return {}
            node = node[key]
        return dict(node) if isinstance(node, Mapping) else {}

    def ref_name(self, schema: Any) -> str | None:
        """Component name of a ``$ref`` schema (``#/components/schemas/Order`` -> ``Order``)."""
        if isinstance(schema, Mapping):
            ref = schema.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/"):
                return ref.rsplit("/", 1)[-1]
            for key in ("allOf", "anyOf", "oneOf"):
                options = schema.get(key)
                if isinstance(options, list):
                    names = [n for n in (self.ref_name(o) for o in options) if n]
                    if len(names) == 1:
                        return names[0]
        return None

    def resolve(self, schema: Any, depth: int = 0) -> dict[str, Any]:
        """Follow ``$ref`` chains and merge ``allOf``; the result is a plain dict (possibly empty)."""
        if not isinstance(schema, Mapping) or depth > MAX_DEPTH:
            return {}
        current = dict(schema)
        seen: set[str] = set()
        while isinstance(current.get("$ref"), str):
            ref = current.pop("$ref")
            if ref in seen:
                break
            seen.add(ref)
            target = self._lookup(ref)
            current = {**target, **current}
        if isinstance(current.get("allOf"), list):
            merged: dict[str, Any] = {k: v for k, v in current.items() if k != "allOf"}
            props: dict[str, Any] = dict(merged.get("properties") or {})
            required: list[str] = list(merged.get("required") or [])
            for part in current["allOf"]:
                sub = self.resolve(part, depth + 1)
                props.update(sub.get("properties") or {})
                required.extend(r for r in sub.get("required") or [] if r not in required)
                for key, value in sub.items():
                    if key not in ("properties", "required"):
                        merged.setdefault(key, value)
            if props:
                merged["properties"] = props
            if required:
                merged["required"] = required
            current = merged
        return current

    def split_nullable(self, schema: Any) -> tuple[dict[str, Any], bool]:
        """``anyOf: [X, {type: null}]`` / ``nullable: true`` -> (X, True)."""
        resolved = self.resolve(schema)
        nullable = bool(resolved.get("nullable"))
        for key in ("anyOf", "oneOf"):
            options = resolved.get(key)
            if isinstance(options, list):
                non_null = [o for o in options if self.resolve(o).get("type") != "null"]
                if len(non_null) < len(options):
                    nullable = True
                if len(non_null) == 1:
                    rest = {k: v for k, v in resolved.items() if k != key}
                    return {**rest, **self.resolve(non_null[0])}, nullable
        if isinstance(resolved.get("type"), list):
            types = [t for t in resolved["type"] if t != "null"]
            if len(types) < len(resolved["type"]):
                nullable = True
            if len(types) == 1:
                resolved = {**resolved, "type": types[0]}
        return resolved, nullable

    def properties(self, schema: Any) -> dict[str, dict[str, Any]]:
        resolved, _ = self.split_nullable(schema)
        props = resolved.get("properties")
        return {str(k): v for k, v in props.items()} if isinstance(props, Mapping) else {}

    # ------------------------------------------------------------------ validation
    def validate(self, value: Any, schema: Any) -> list[str]:
        """Validate ``value``; returns ``["$.items[0].id: type"]``-style errors (no values)."""
        errors: list[str] = []
        self._validate(value, schema, "$", 0, errors)
        return errors[:MAX_ERRORS]

    def _validate(self, value: Any, schema: Any, path: str, depth: int, errors: list[str]) -> None:
        if len(errors) >= MAX_ERRORS or depth > MAX_DEPTH or not isinstance(schema, Mapping) or not schema:
            return
        resolved = self.resolve(schema)
        for key in ("anyOf", "oneOf"):
            options = resolved.get(key)
            if isinstance(options, list) and options:
                if not any(not self._errors_of(value, o, path, depth + 1) for o in options):
                    errors.append(f"{path}: {key}")
                return
        if resolved.get("nullable") and value is None:
            return
        if "const" in resolved and value != resolved["const"]:
            errors.append(f"{path}: const")
            return
        enum = resolved.get("enum")
        if isinstance(enum, list) and value not in enum:
            errors.append(f"{path}: enum")
            return
        expected = resolved.get("type")
        types = expected if isinstance(expected, list) else [expected] if isinstance(expected, str) else []
        if types and not any(type_matches(value, t) for t in types):
            errors.append(f"{path}: type")
            return
        if isinstance(value, bool):
            return
        if isinstance(value, int | float):
            self._check_number(value, resolved, path, errors)
        elif isinstance(value, str):
            self._check_string(value, resolved, path, errors)
        elif isinstance(value, list):
            if isinstance(resolved.get("minItems"), int) and len(value) < resolved["minItems"]:
                errors.append(f"{path}: minItems")
            if isinstance(resolved.get("maxItems"), int) and len(value) > resolved["maxItems"]:
                errors.append(f"{path}: maxItems")
            items = resolved.get("items")
            if isinstance(items, Mapping):
                for index, item in enumerate(value[:200]):
                    self._validate(item, items, f"{path}[{index}]", depth + 1, errors)
        elif isinstance(value, Mapping):
            self._check_object(value, resolved, path, depth, errors)

    def _errors_of(self, value: Any, schema: Any, path: str, depth: int) -> list[str]:
        errors: list[str] = []
        self._validate(value, schema, path, depth, errors)
        return errors

    @staticmethod
    def _check_number(value: float, schema: Mapping[str, Any], path: str, errors: list[str]) -> None:
        minimum, maximum = schema.get("minimum"), schema.get("maximum")
        if isinstance(minimum, int | float) and value < minimum:
            errors.append(f"{path}: minimum")
        if isinstance(maximum, int | float) and value > maximum:
            errors.append(f"{path}: maximum")
        ex_min, ex_max = schema.get("exclusiveMinimum"), schema.get("exclusiveMaximum")
        if isinstance(ex_min, int | float) and not isinstance(ex_min, bool) and value <= ex_min:
            errors.append(f"{path}: exclusiveMinimum")
        if isinstance(ex_max, int | float) and not isinstance(ex_max, bool) and value >= ex_max:
            errors.append(f"{path}: exclusiveMaximum")

    @staticmethod
    def _check_string(value: str, schema: Mapping[str, Any], path: str, errors: list[str]) -> None:
        if isinstance(schema.get("minLength"), int) and len(value) < schema["minLength"]:
            errors.append(f"{path}: minLength")
        if isinstance(schema.get("maxLength"), int) and len(value) > schema["maxLength"]:
            errors.append(f"{path}: maxLength")
        pattern = schema.get("pattern")
        if isinstance(pattern, str) and len(pattern) <= MAX_PATTERN_LEN:
            try:
                if re.search(pattern, value[:10_000]) is None:
                    errors.append(f"{path}: pattern")
            except re.error:
                return

    def _check_object(
        self, value: Mapping[str, Any], schema: Mapping[str, Any], path: str, depth: int, errors: list[str]
    ) -> None:
        props = schema.get("properties") if isinstance(schema.get("properties"), Mapping) else {}
        for name in schema.get("required") or []:
            if name not in value:
                errors.append(f"{path}.{name}: required")
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in props:
                self._validate(item, props[key], f"{path}.{key}", depth + 1, errors)
            elif additional is False:
                errors.append(f"{path}.{key}: additionalProperties")
            elif isinstance(additional, Mapping):
                self._validate(item, additional, f"{path}.{key}", depth + 1, errors)


def type_matches(value: Any, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return (isinstance(value, int) and not isinstance(value, bool)) or (
            isinstance(value, float) and value.is_integer()
        )
    if expected == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, Mapping)
    return True


# ---------------------------------------------------------------------- value generation
def _bounds(schema: Mapping[str, Any]) -> tuple[float | None, float | None]:
    low = schema.get("minimum")
    high = schema.get("maximum")
    ex_low = schema.get("exclusiveMinimum")
    ex_high = schema.get("exclusiveMaximum")
    if isinstance(ex_low, int | float) and not isinstance(ex_low, bool):
        low = ex_low + 1
    if isinstance(ex_high, int | float) and not isinstance(ex_high, bool):
        high = ex_high - 1
    return (low if isinstance(low, int | float) else None, high if isinstance(high, int | float) else None)


def number_range(schema: Mapping[str, Any]) -> tuple[int, int]:
    """Inclusive integer range of a numeric schema with conservative defaults for open bounds."""
    low, high = _bounds(schema)
    lo = int(low) if low is not None else 0
    hi = int(high) if high is not None else max(lo + 1000, 1000)
    return lo, max(lo, hi)


def _string_for(schema: Mapping[str, Any], token: str) -> str:
    min_len = schema.get("minLength") if isinstance(schema.get("minLength"), int) else 0
    max_len = schema.get("maxLength") if isinstance(schema.get("maxLength"), int) else 64
    text = token
    if len(text) < min_len:
        text = text + "x" * (min_len - len(text))
    text = text[: max(max_len, 1)]
    pattern = schema.get("pattern")
    if isinstance(pattern, str) and len(pattern) <= MAX_PATTERN_LEN:
        try:
            if re.search(pattern, text) is None:
                alnum = "".join(ch for ch in text if ch.isalnum()) or "a1"
                text = alnum[: max(max_len, 1)]
        except re.error:
            return text
    return text


def typical_value(
    resolver: SchemaResolver, schema: Any, rng: random.Random, *, marker: str = "bc", depth: int = 0
) -> Any:
    """A schema-valid, small, deterministic (seeded) value."""
    resolved, nullable = resolver.split_nullable(schema)
    if depth > MAX_DEPTH:
        return None
    if "const" in resolved:
        return resolved["const"]
    if "default" in resolved and resolved["default"] is not None:
        return resolved["default"]
    if isinstance(resolved.get("enum"), list) and resolved["enum"]:
        options = [v for v in resolved["enum"] if v is not None] or resolved["enum"]
        return options[rng.randrange(len(options))]
    kind = resolved.get("type")
    if kind == "integer":
        lo, hi = number_range(resolved)
        lo = max(lo, 1) if hi >= 1 else lo
        return rng.randint(lo, min(hi, lo + 9))
    if kind == "number":
        lo, hi = number_range(resolved)
        return float(rng.randint(max(lo, 1) if hi >= 1 else lo, min(hi, max(lo, 1) + 9)))
    if kind == "boolean":
        return rng.random() < 0.5
    if kind == "string":
        fmt = resolved.get("format")
        if fmt == "date":
            return "2026-01-15"
        if fmt == "date-time":
            return "2026-01-15T10:00:00Z"
        if fmt == "email":
            return f"{marker}@example.test"
        if fmt == "uuid":
            return "00000000-0000-4000-8000-" + f"{rng.randrange(16**12):012x}"
        suffix = "".join(rng.choice(string.ascii_lowercase + string.digits) for _ in range(6))
        return _string_for(resolved, f"{marker}-{suffix}")
    if kind == "array":
        items = resolved.get("items")
        min_items = resolved.get("minItems") if isinstance(resolved.get("minItems"), int) else 0
        count = max(min_items, 1) if isinstance(items, Mapping) else 0
        return [typical_value(resolver, items, rng, marker=marker, depth=depth + 1) for _ in range(count)]
    if kind == "object" or resolved.get("properties"):
        out: dict[str, Any] = {}
        for name in resolved.get("required") or []:
            prop = (resolved.get("properties") or {}).get(name, {})
            out[str(name)] = typical_value(resolver, prop, rng, marker=marker, depth=depth + 1)
        return out
    return None if nullable else marker


def boundary_values(resolver: SchemaResolver, schema: Any) -> list[tuple[Any, bool, str]]:
    """``(value, schema_valid, label)`` boundary cases for one scalar schema (BD-08/BD-09)."""
    resolved, nullable = resolver.split_nullable(schema)
    out: list[tuple[Any, bool, str]] = []
    kind = resolved.get("type")
    if kind in _NUMBER_TYPES:
        low, high = _bounds(resolved)
        if low is not None:
            out += [(int(low), True, "min"), (int(low) - 1, False, "below_min")]
        else:
            out += [(0, True, "zero"), (-1, True, "negative")]
        if high is not None:
            out += [(int(high), True, "max"), (int(high) + 1, False, "above_max")]
        out.append(("not-a-number", False, "wrong_type"))
    elif kind == "string":
        if isinstance(resolved.get("enum"), list):
            out.append(("__bc_not_in_enum__", False, "not_in_enum"))
        min_len = resolved.get("minLength")
        max_len = resolved.get("maxLength")
        if isinstance(min_len, int) and min_len > 0:
            out.append(("", False, "empty"))
        if isinstance(max_len, int) and max_len < 10_000:
            out.append(("a" * max_len, True, "max_length"))
            out.append(("a" * (max_len + 1), False, "above_max_length"))
        out.append((12345, False, "wrong_type"))
    elif kind == "boolean":
        out.append(("yes", False, "wrong_type"))
    out.append((None, nullable, "null"))
    return out
