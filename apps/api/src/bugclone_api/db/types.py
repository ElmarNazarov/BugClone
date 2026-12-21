# SPDX-License-Identifier: Apache-2.0
"""Portable column types shared by SQLite (lite profile) and PostgreSQL (team profile).

* IDs are UUIDv7 strings (``String(36)``) so both dialects store them identically.
* Timestamps are always timezone-aware UTC (``timestamptz`` on PostgreSQL; SQLite stores naive
  ISO strings, which :class:`UTCDateTime` re-attaches UTC to on load).
* Enums are stored as plain strings (no PostgreSQL ENUM types -> forward-only migrations stay simple)
  and converted to/from the ``bugclone_domain.enums`` StrEnums.
* JSON uses the generic ``JSON`` type (``json`` on PostgreSQL, ``TEXT`` affinity on SQLite).
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator

ID_LENGTH = 36


def id_column_type() -> sa.String:
    return sa.String(ID_LENGTH)


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetime on every dialect."""

    impl = sa.DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetimes are not allowed; use timezone-aware UTC values")
        value = value.astimezone(UTC)
        if dialect.name == "sqlite":
            # SQLite has no timezone support: store a naive UTC value with a fixed ISO layout so that
            # lexical ordering equals chronological ordering.
            return value.replace(tzinfo=None)
        return value

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class StrEnumType[E: StrEnum](TypeDecorator[E]):
    """Stores a StrEnum as its string value in a VARCHAR column."""

    impl = sa.String
    cache_ok = True

    def __init__(self, enum_cls: type[E], length: int = 64) -> None:
        super().__init__(length)
        self.enum_cls = enum_cls

    def process_bind_param(self, value: E | str | None, dialect: Dialect) -> str | None:
        if value is None:
            return None
        return self.enum_cls(value).value

    def process_result_value(self, value: str | None, dialect: Dialect) -> E | None:
        if value is None:
            return None
        return self.enum_cls(value)

    def copy(self, **kw: Any) -> StrEnumType[E]:
        return StrEnumType(self.enum_cls, self.impl.length)  # type: ignore[attr-defined]


JSONType = sa.JSON
