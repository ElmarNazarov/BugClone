# SPDX-License-Identifier: Apache-2.0
"""Safe response templating for HTTP stubs (no ``eval``; a closed expression grammar).

Placeholders have the form ``{{ expr }}``. A string that is exactly one placeholder is replaced by
the typed value (numbers stay numbers); placeholders embedded in longer strings are rendered as text.

Supported expressions::

    request.method | request.path
    request.path_params.<name> | request.query.<name> | request.headers.<name>
    request.body | request.body.<field>[<index>]...     (JSONPath subset on the JSON body)
    state | state.<scenario>        current scenario state
    hits                             how many times this rule matched (1-based)
    seq                              global request sequence number of the stub server
    now | now_epoch_ms               from the (possibly frozen) stub clock
    uuid                             deterministic UUID derived from the server seed and ``seq``
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from bugclone_dependencies.matching import MatcherError, jsonpath_get

_PLACEHOLDER = re.compile(r"\{\{\s*([^{}]+?)\s*\}\}")
_EXPR = re.compile(
    r"^(?:request\.(?:method|path|body(?:(?:\.[A-Za-z_][A-Za-z0-9_\-]*)|\[\d+\])*"
    r"|(?:path_params|query|headers)\.[A-Za-z0-9_\-]+)"
    r"|state(?:\.[A-Za-z0-9_\-]+)?|hits|seq|now|now_epoch_ms|uuid)$"
)
_MISSING = object()


class TemplateError(MatcherError):
    pass


@dataclass
class TemplateContext:
    method: str
    path: str
    path_params: dict[str, str]
    query: dict[str, str]
    headers: dict[str, str]
    body: Any
    states: dict[str, str]
    scenario: str
    hits: int
    seq: int
    now: datetime
    seed: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    def resolve(self, expr: str) -> Any:
        if expr == "request.method":
            return self.method
        if expr == "request.path":
            return self.path
        if expr == "request.body":
            return self.body
        if expr.startswith("request.body"):
            rest = expr[len("request.body") :]
            path = "$" + rest
            return jsonpath_get(self.body, path, default=None) if self.body is not None else None
        for prefix, source in (
            ("request.path_params.", self.path_params),
            ("request.query.", self.query),
            ("request.headers.", self.headers),
        ):
            if expr.startswith(prefix):
                key = expr[len(prefix) :]
                if source is self.headers:
                    key = key.lower()
                return source.get(key)
        if expr == "state":
            return self.states.get(self.scenario)
        if expr.startswith("state."):
            return self.states.get(expr[len("state.") :])
        if expr == "hits":
            return self.hits
        if expr == "seq":
            return self.seq
        if expr == "now":
            return self.now.isoformat().replace("+00:00", "Z")
        if expr == "now_epoch_ms":
            return int(self.now.timestamp() * 1000)
        if expr == "uuid":
            digest = hashlib.sha256(f"{self.seed}:{self.seq}:{self.hits}".encode()).digest()[:16]
            return str(uuid.UUID(bytes=digest, version=4))
        raise TemplateError(f"unsupported template expression {expr!r}")


def iter_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        out: list[str] = []
        for k, v in value.items():
            out += iter_strings(k) + iter_strings(v)
        return out
    if isinstance(value, list):
        out = []
        for v in value:
            out += iter_strings(v)
        return out
    return []


def validate_template(value: Any) -> None:
    for text in iter_strings(value):
        for m in _PLACEHOLDER.finditer(text):
            if not _EXPR.match(m.group(1)):
                raise TemplateError(f"unsupported template expression {m.group(1)!r}")


def _render_str(text: str, ctx: TemplateContext) -> Any:
    whole = _PLACEHOLDER.fullmatch(text.strip())
    if whole is not None:
        return ctx.resolve(whole.group(1))

    def repl(m: re.Match[str]) -> str:
        value = ctx.resolve(m.group(1))
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    return _PLACEHOLDER.sub(repl, text)


def render(value: Any, ctx: TemplateContext) -> Any:
    if isinstance(value, str):
        return _render_str(value, ctx)
    if isinstance(value, dict):
        return {(k if not isinstance(k, str) else str(_render_str(k, ctx))): render(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, ctx) for v in value]
    return value
