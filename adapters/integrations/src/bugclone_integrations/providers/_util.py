# SPDX-License-Identifier: Apache-2.0
"""Small shared helpers for provider response parsing (defensive against unexpected shapes)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from bugclone_integrations.errors import IntegrationResponseError


def parse_dt(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    # Jira uses +0000 offsets without a colon.
    if len(text) > 5 and text[-5] in "+-" and text[-4:].isdigit() and text[-3] != ":":
        text = text[:-2] + ":" + text[-2:]
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def as_mapping(value: Any, *, provider: str, operation: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise IntegrationResponseError(
            f"{provider} returned an unexpected response shape for {operation}",
            provider=provider,
            operation=operation,
        )
    return value


def get_str(data: Mapping[str, Any], *keys: str) -> str | None:
    node: Any = data
    for key in keys:
        if not isinstance(node, Mapping):
            return None
        node = node.get(key)
    if node is None:
        return None
    return str(node)


def get_list(data: Mapping[str, Any], *keys: str) -> list[Any]:
    node: Any = data
    for key in keys:
        if not isinstance(node, Mapping):
            return []
        node = node.get(key)
    return list(node) if isinstance(node, list) else []


__all__ = ["as_mapping", "get_list", "get_str", "parse_dt"]
