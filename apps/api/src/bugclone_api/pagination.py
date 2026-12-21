# SPDX-License-Identifier: Apache-2.0
"""Opaque cursor pagination (``?limit=20&cursor=...`` -> ``Page[T]``, limit max 100)."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Sequence
from typing import Any

from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from bugclone_api.errors import InvalidRequestError

DEFAULT_LIMIT = 20
MAX_LIMIT = 100
_VERSION = "v1"


def encode_cursor(value: str | int) -> str:
    tag = "i" if isinstance(value, int) else "s"
    raw = f"{_VERSION}|{tag}|{value}".encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def decode_cursor(cursor: str | None) -> str | int | None:
    if cursor is None or cursor == "":
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        version, tag, value = raw.split("|", 2)
        if version != _VERSION or tag not in ("i", "s") or not value:
            raise ValueError("bad cursor")
        return int(value) if tag == "i" else value
    except (ValueError, binascii.Error, UnicodeError) as exc:
        raise InvalidRequestError("invalid pagination cursor") from exc


def clamp_limit(limit: int | None) -> int:
    if limit is None:
        return DEFAULT_LIMIT
    if limit < 1 or limit > MAX_LIMIT:
        raise InvalidRequestError(f"limit must be between 1 and {MAX_LIMIT}")
    return limit


async def paginate(
    session: AsyncSession,
    stmt: Select[Any],
    key: InstrumentedAttribute[Any],
    *,
    limit: int | None,
    cursor: str | None,
    descending: bool = True,
) -> tuple[Sequence[Any], str | None]:
    """Keyset pagination over a unique, ordered column (UUIDv7 ids are time-ordered)."""
    size = clamp_limit(limit)
    after = decode_cursor(cursor)
    if after is not None:
        stmt = stmt.where(key < after) if descending else stmt.where(key > after)
    stmt = stmt.order_by(key.desc() if descending else key.asc()).limit(size + 1)
    rows = list((await session.execute(stmt)).scalars().all())
    next_cursor = None
    if len(rows) > size:
        rows = rows[:size]
        next_cursor = encode_cursor(getattr(rows[-1], key.key))
    return rows, next_cursor
