# SPDX-License-Identifier: Apache-2.0
"""Shared service helpers: time, sanitization of free-form payloads, dialect-aware locking."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.base import Base
from bugclone_domain.errors import NotFoundError

REDACTED = "[REDACTED]"
_SENSITIVE_KEY = re.compile(
    r"(pass(word|wd)?|secret|token|api[_\-]?key|authorization|cookie|credential|private[_\-]?key|session|bearer)",
    re.IGNORECASE,
)
_SENSITIVE_VALUE = re.compile(
    r"(bct_[A-Za-z0-9_\-]{16,}|bcx_canary_[A-Za-z0-9]+|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"(?i:bearer)\s+[A-Za-z0-9._\-]{8,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,})"
)
MAX_STRING = 500
MAX_ITEMS = 100
MAX_DEPTH = 6


def utcnow() -> datetime:
    return datetime.now(UTC)


def sanitize_text(value: str, *, max_len: int = MAX_STRING) -> str:
    cleaned = _SENSITIVE_VALUE.sub(REDACTED, value)
    if len(cleaned) > max_len:
        cleaned = cleaned[: max_len - 3] + "..."
    return cleaned


def sanitize_payload(value: Any, *, depth: int = 0) -> Any:
    """Bounded copy of a JSON-like payload with sensitive keys/values redacted (TH-13).

    Used for run events, audit metadata and error details: these surfaces are visible to every
    project member and must never carry secrets or unbounded user content.
    """
    if depth > MAX_DEPTH:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= MAX_ITEMS:
                out["_truncated"] = True
                break
            skey = str(key)[:100]
            if _SENSITIVE_KEY.search(skey) and not skey.endswith(("_id", "_hash", "_ref", "_count", "_kinds")):
                out[skey] = REDACTED
            else:
                out[skey] = sanitize_payload(item, depth=depth + 1)
        return out
    if isinstance(value, list | tuple):
        items = [sanitize_payload(item, depth=depth + 1) for item in list(value)[:MAX_ITEMS]]
        if len(value) > MAX_ITEMS:
            items.append("[TRUNCATED]")
        return items
    if isinstance(value, str):
        return sanitize_text(value)
    if value is None or isinstance(value, bool | int | float):
        return value
    return sanitize_text(str(value))


async def get_or_404[ModelT: Base](
    session: AsyncSession, model: type[ModelT], ident: str, what: str | None = None
) -> ModelT:
    obj = await session.get(model, ident)
    if obj is None:
        raise NotFoundError(f"{what or model.__name__} not found")
    return obj


def for_update(session: AsyncSession, stmt: Select[Any], *, skip_locked: bool = False) -> Select[Any]:
    """Row locks on PostgreSQL; SQLite serializes writers and relies on conditional updates instead."""
    if session.bind is not None and session.bind.dialect.name == "postgresql":
        return stmt.with_for_update(skip_locked=skip_locked)
    return stmt


def dialect_name(session: AsyncSession) -> str:
    return session.bind.dialect.name if session.bind is not None else ""
