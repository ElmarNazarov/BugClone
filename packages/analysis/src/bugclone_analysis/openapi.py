# SPDX-License-Identifier: Apache-2.0
"""Read-only OpenAPI 3.x index: operations, parameters, examples, security, response field paths.

Only data from the document is used; nothing is fetched. Local ``$ref`` pointers are resolved with
cycle protection. Field paths use the oracle's JSONPath subset (``$.a.b``); fields nested inside
arrays are reported separately because the oracle DSL cannot quantify over arrays.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head")
_PARAM_RE = re.compile(r"\{([^{}/]+)\}")
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_]+")
MAX_DEPTH = 24


def safe_name(value: str) -> str:
    """Identifier usable as request / variable name (``[A-Za-z_][A-Za-z0-9_]*``)."""
    name = _SAFE_NAME_RE.sub("_", value).strip("_") or "op"
    if name[0].isdigit():
        name = f"op_{name}"
    return name[:64]


@dataclass(frozen=True, slots=True)
class Param:
    name: str
    location: str
    required: bool
    schema: dict[str, Any]
    example: Any = None
    has_example: bool = False


@dataclass(frozen=True, slots=True)
class FieldInfo:
    path: str  # JSONPath subset, e.g. $.shipped
    name: str
    type: str | None
    format: str | None


@dataclass(slots=True, eq=False)
class Operation:
    """One documented operation; identity-hashable (each exists once per index)."""

    method: str
    path: str
    operation_id: str
    summary: str = ""
    tags: tuple[str, ...] = ()
    params: list[Param] = field(default_factory=list)
    request_schema: dict[str, Any] | None = None
    request_example: Any = None
    has_request_example: bool = False
    request_required: bool = False
    responses: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    requires_auth: bool = False
    roles: tuple[str, ...] = ()

    @property
    def label(self) -> str:
        return f"{self.method} {self.path}"

    @property
    def is_read(self) -> bool:
        return self.method in ("GET", "HEAD")

    def path_params(self) -> list[str]:
        return _PARAM_RE.findall(self.path)

    def path_regex(self) -> re.Pattern[str]:
        pattern = ""
        last = 0
        for match in _PARAM_RE.finditer(self.path):
            pattern += re.escape(self.path[last : match.start()]) + rf"(?P<{safe_name(match.group(1))}>[^/]+)"
            last = match.end()
        pattern += re.escape(self.path[last:])
        return re.compile(f"^{pattern}/?$")

    def documented_statuses(self) -> list[int]:
        out: list[int] = []
        for code in self.responses:
            if code.isdigit():
                out.append(int(code))
        return sorted(out)

    def success_schema(self) -> dict[str, Any] | None:
        for code in sorted(self.responses):
            if code.startswith("2") and self.responses[code] is not None:
                return self.responses[code]
        return None

    def resource_segments(self) -> list[str]:
        return [s for s in self.path.strip("/").split("/") if s and not s.startswith("{")]


class OpenApiIndex:
    def __init__(self, document: dict[str, Any]) -> None:
        if not isinstance(document, dict) or not isinstance(document.get("paths"), dict):
            raise ValueError("OpenAPI document must be an object with 'paths'")
        self.document = document
        self.operations: list[Operation] = []
        root_security = document.get("security")
        for raw_path, item in document["paths"].items():
            if not isinstance(item, dict) or not isinstance(raw_path, str) or not raw_path.startswith("/"):
                continue
            shared = [p for p in (self._resolve(p) for p in item.get("parameters", []) or []) if p]
            for method in HTTP_METHODS:
                op = item.get(method)
                if isinstance(op, dict):
                    self.operations.append(self._operation(method.upper(), raw_path, op, shared, root_security))
        self._by_id = {op.operation_id: op for op in self.operations}

    # ------------------------------------------------------------------ construction
    def _resolve(self, node: Any, depth: int = 0) -> dict[str, Any]:
        seen: set[str] = set()
        while isinstance(node, dict) and "$ref" in node and depth < MAX_DEPTH:
            ref = node["$ref"]
            if not isinstance(ref, str) or not ref.startswith("#/") or ref in seen:
                return {}
            seen.add(ref)
            target: Any = self.document
            for part in ref[2:].split("/"):
                part = part.replace("~1", "/").replace("~0", "~")
                target = target.get(part) if isinstance(target, dict) else None
            node = target
            depth += 1
        return node if isinstance(node, dict) else {}

    def schema(self, node: Any, depth: int = 0) -> dict[str, Any]:
        """Resolve refs and merge ``allOf`` (one level deep is enough for response bodies)."""
        resolved = self._resolve(node)
        if depth < MAX_DEPTH and isinstance(resolved.get("allOf"), list):
            merged: dict[str, Any] = {k: v for k, v in resolved.items() if k != "allOf"}
            props: dict[str, Any] = dict(merged.get("properties", {}))
            required: list[str] = list(merged.get("required", []))
            for part in resolved["allOf"]:
                sub = self.schema(part, depth + 1)
                props.update(sub.get("properties", {}))
                required.extend(sub.get("required", []))
                for key, value in sub.items():
                    if key not in ("properties", "required"):
                        merged.setdefault(key, value)
            merged["properties"] = props
            merged["required"] = sorted(set(required))
            merged.setdefault("type", "object")
            return merged
        return resolved

    def _operation(
        self, method: str, path: str, op: dict[str, Any], shared: list[dict[str, Any]], root_security: Any
    ) -> Operation:
        params: dict[tuple[str, str], Param] = {}
        for raw in [*shared, *(self._resolve(p) for p in op.get("parameters", []) or [])]:
            if not raw or not isinstance(raw.get("name"), str):
                continue
            schema = self.schema(raw.get("schema", {}))
            example, has_example = _first_example(raw)
            if not has_example:
                example, has_example = _first_example(schema)
            params[(raw["name"], str(raw.get("in", "query")))] = Param(
                name=raw["name"],
                location=str(raw.get("in", "query")),
                required=bool(raw.get("required", False)) or raw.get("in") == "path",
                schema=schema,
                example=example,
                has_example=has_example,
            )
        request_schema = None
        request_example: Any = None
        has_request_example = False
        body = self._resolve(op.get("requestBody", {}))
        content = body.get("content", {}) if isinstance(body.get("content"), dict) else {}
        media = content.get("application/json") or next(
            (v for k, v in content.items() if isinstance(k, str) and k.endswith("+json")), None
        )
        if isinstance(media, dict):
            request_schema = self.schema(media.get("schema", {}))
            request_example, has_request_example = _first_example(media)
            if not has_request_example:
                request_example, has_request_example = _first_example(request_schema)
        responses: dict[str, dict[str, Any] | None] = {}
        for code, raw_resp in (op.get("responses") or {}).items():
            resp = self._resolve(raw_resp)
            resp_content = resp.get("content", {}) if isinstance(resp.get("content"), dict) else {}
            json_media = resp_content.get("application/json")
            responses[str(code)] = self.schema(json_media.get("schema", {})) if isinstance(json_media, dict) else None
        security = op.get("security", root_security)
        requires_auth = isinstance(security, list) and bool(security) and all(bool(s) for s in security)
        roles_raw = op.get("x-bugclone-roles", op.get("x-roles", []))
        roles = tuple(str(r) for r in roles_raw) if isinstance(roles_raw, list) else ()
        op_id = op.get("operationId")
        operation_id = (
            safe_name(op_id)
            if isinstance(op_id, str) and op_id
            else safe_name(f"{method.lower()}_{path.replace('{', '').replace('}', '')}")
        )
        return Operation(
            method=method,
            path=path,
            operation_id=operation_id,
            summary=str(op.get("summary") or op.get("description") or "")[:300],
            tags=tuple(str(t) for t in op.get("tags", []) or []),
            params=list(params.values()),
            request_schema=request_schema,
            request_example=request_example,
            has_request_example=has_request_example,
            request_required=bool(body.get("required", False)),
            responses=responses,
            requires_auth=requires_auth,
            roles=roles,
        )

    # ------------------------------------------------------------------ queries
    def by_operation_id(self, operation_id: str) -> Operation | None:
        return self._by_id.get(operation_id) or self._by_id.get(safe_name(operation_id))

    def find(self, method: str | None, path: str) -> list[tuple[Operation, dict[str, str]]]:
        """Operations matching a template path or a concrete path (with extracted parameter values)."""
        out: list[tuple[Operation, dict[str, str]]] = []
        clean = path.split("?", 1)[0].rstrip("/") or "/"
        for op in self.operations:
            if method and op.method != method.upper():
                continue
            if op.path.rstrip("/") == clean:
                out.append((op, {}))
                continue
            match = op.path_regex().match(clean)
            if match:
                values = {name: match.group(safe_name(name)) for name in op.path_params()}
                if all("{" not in v for v in values.values()):
                    out.append((op, values))
        # Prefer literal (template-equal or fewer parameters) matches.
        out.sort(key=lambda pair: (len(pair[1]), pair[0].path))
        return out

    def response_fields(self, op: Operation) -> dict[str, FieldInfo]:
        """Scalar fields of the success response reachable without crossing arrays: name -> FieldInfo."""
        schema = op.success_schema()
        fields: dict[str, FieldInfo] = {}
        if schema is None:
            return fields
        self._walk(schema, "$", fields, 0)
        return fields

    def _walk(self, schema: dict[str, Any], prefix: str, out: dict[str, FieldInfo], depth: int) -> None:
        if depth > 6:
            return
        schema = self.schema(schema)
        for name, raw in (schema.get("properties") or {}).items():
            if not isinstance(name, str) or not re.match(r"^[A-Za-z_][A-Za-z0-9_\-]*$", name):
                continue
            sub = self.schema(raw)
            typ = sub.get("type")
            typ_name = (
                typ
                if isinstance(typ, str)
                else (next((t for t in typ if t != "null"), None) if isinstance(typ, list) else None)
            )
            path = f"{prefix}.{name}"
            if typ_name == "object" or (typ_name is None and "properties" in sub):
                self._walk(sub, path, out, depth + 1)
                continue
            if typ_name == "array":
                continue
            key = path[2:]  # dotted path without "$."
            out[key] = FieldInfo(path=path, name=name, type=typ_name, format=sub.get("format"))

    def array_fields(self, op: Operation) -> dict[str, dict[str, Any]]:
        schema = op.success_schema()
        if schema is None:
            return {}
        schema = self.schema(schema)
        out: dict[str, dict[str, Any]] = {}
        for name, raw in (schema.get("properties") or {}).items():
            sub = self.schema(raw)
            if sub.get("type") == "array":
                out[str(name)] = self.schema(sub.get("items", {}))
        return out

    def dynamic_fields(self, op: Operation) -> list[str]:
        return sorted(
            f.path
            for f in self.response_fields(op).values()
            if f.format in ("date-time", "date", "uuid") or f.name in ("created_at", "updated_at", "timestamp")
        )

    def summary(self, limit: int = 60) -> list[dict[str, Any]]:
        """Compact, value-free description for model prompts."""
        out = []
        for op in self.operations[:limit]:
            out.append(
                {
                    "operation_id": op.operation_id,
                    "method": op.method,
                    "path": op.path,
                    "summary": op.summary[:160],
                    "response_fields": sorted(self.response_fields(op))[:30],
                    "requires_auth": op.requires_auth,
                }
            )
        return out


def _first_example(node: dict[str, Any]) -> tuple[Any, bool]:
    if not isinstance(node, dict):
        return None, False
    if "example" in node:
        return node["example"], True
    examples = node.get("examples")
    if isinstance(examples, dict) and examples:
        first = next(iter(examples.values()))
        if isinstance(first, dict) and "value" in first:
            return first["value"], True
    if isinstance(examples, list) and examples:
        return examples[0], True
    if "default" in node:
        return node["default"], True
    return None, False
