# SPDX-License-Identifier: Apache-2.0
"""Bounded outputs (§10.4: "structured small outputs ... no giant raw payloads by default").

Every structured tool result and resource body passes through :func:`bound`. Long strings and long
lists are cut first; if the JSON is still larger than the byte budget the limits are halved until it
fits. Truncation never changes types, so a truncated result still matches the tool's output schema,
and the caller records what was cut together with a pointer to the complete REST resource.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from bugclone_domain.enums import ErrorCode
from bugclone_mcp.errors import ToolError

_MIN_ITEMS = 1
_MIN_TEXT = 64
_MAX_NOTES = 12


@dataclass
class BoundResult:
    value: Any
    truncated: bool = False
    omitted: list[str] = field(default_factory=list)
    size: int = 0


def json_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8"))


def _shrink(value: Any, path: str, max_items: int, max_text: int, notes: list[str]) -> Any:
    if isinstance(value, str):
        if len(value) > max_text:
            if len(notes) < _MAX_NOTES:
                notes.append(f"{path or '$'}: text cut to {max_text} of {len(value)} characters")
            return value[:max_text] + f"… [truncated {len(value) - max_text} characters]"
        return value
    if isinstance(value, list):
        items = value
        if len(value) > max_items:
            if len(notes) < _MAX_NOTES:
                notes.append(f"{path or '$'}: {len(value) - max_items} of {len(value)} items omitted")
            items = value[:max_items]
        return [_shrink(item, f"{path}[{i}]", max_items, max_text, notes) for i, item in enumerate(items)]
    if isinstance(value, dict):
        return {
            key: _shrink(item, f"{path}.{key}" if path else str(key), max_items, max_text, notes)
            for key, item in value.items()
        }
    return value


def bound(value: Any, *, max_bytes: int, max_items: int, max_text: int) -> BoundResult:
    """Return ``value`` cut to the limits. Raises PAYLOAD_TOO_LARGE if even minimal limits do not fit."""
    size = json_size(value)
    notes: list[str] = []
    shrunk = _shrink(value, "", max_items, max_text, notes)
    size = json_size(shrunk)
    items, text = max_items, max_text
    while size > max_bytes:
        if items <= _MIN_ITEMS and text <= _MIN_TEXT:
            raise ToolError(
                ErrorCode.PAYLOAD_TOO_LARGE,
                "the result does not fit the MCP output limit; read it through the referenced REST resource",
                retryable=False,
            )
        items = max(_MIN_ITEMS, items // 2)
        text = max(_MIN_TEXT, text // 2)
        notes = []
        shrunk = _shrink(value, "", items, text, notes)
        size = json_size(shrunk)
    return BoundResult(value=shrunk, truncated=bool(notes), omitted=notes, size=size)
