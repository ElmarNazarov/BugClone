# SPDX-License-Identifier: Apache-2.0
"""Per-request correlation context (request id) usable from services without passing it explicitly."""

from __future__ import annotations

import re
from contextvars import ContextVar

from bugclone_domain.ids import new_id

_request_id: ContextVar[str | None] = ContextVar("bugclone_request_id", default=None)
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:\-]{1,128}$")


def current_request_id() -> str | None:
    return _request_id.get()


def set_request_id(value: str | None) -> object:
    return _request_id.set(value)


def reset_request_id(token: object) -> None:
    _request_id.reset(token)  # type: ignore[arg-type]


def normalize_request_id(candidate: str | None) -> str:
    """Accept a client-supplied ``X-Request-ID`` only if it is short and safe; otherwise mint a UUIDv7."""
    if candidate and _REQUEST_ID_RE.match(candidate):
        return candidate
    return new_id()
