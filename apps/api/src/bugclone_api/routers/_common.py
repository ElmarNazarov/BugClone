# SPDX-License-Identifier: Apache-2.0
"""Shared helpers for route modules (not a router itself: leading underscore skips discovery)."""

from __future__ import annotations

from fastapi import Query

from bugclone_api.errors import InvalidRequestError, VersionConflictError
from bugclone_api.pagination import DEFAULT_LIMIT, MAX_LIMIT

LimitQuery = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT, description="Page size (max 100)")
CursorQuery = Query(None, max_length=200, description="Opaque cursor from a previous page")


def parse_if_match(value: str | None) -> int:
    """``If-Match: "3"`` (or ``W/"3"`` / ``3``) -> 3. Missing or malformed -> INVALID_REQUEST."""
    if value is None or not value.strip():
        raise InvalidRequestError("If-Match header with the resource version is required")
    raw = value.strip()
    if raw.startswith("W/"):
        raw = raw[2:]
    raw = raw.strip('"')
    if not raw.isdigit():
        raise InvalidRequestError("If-Match must carry the numeric resource version (ETag)")
    return int(raw)


def ensure_version(actual: int, expected: int) -> None:
    if actual != expected:
        raise VersionConflictError(
            "resource was modified; reload and retry", details={"expected": expected, "actual": actual}
        )
