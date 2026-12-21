# SPDX-License-Identifier: Apache-2.0
"""Type-aware validation of fixture values before they become SQL literals.

Fixture values are JSON scalars (``null | bool | int | string``; numerics, dates and timestamps are
strings). Every value is checked against its column kind and either normalized or rejected with a
:class:`~bugclone_datastores.errors.FixtureValueError` that names table / column / row only.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time

from bugclone_datastores.errors import FixtureValueError
from bugclone_domain.models.dataset import Column, FixtureValue

_INT_RE = re.compile(r"[+-]?\d+")
_DECIMAL_RE = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_HEX_BYTEA_RE = re.compile(r"\\x(?:[0-9A-Fa-f]{2})*")
_FRACTION_RE = re.compile(r"\d{2}:\d{2}:\d{2}[.,](\d+)")
_TRUE_WORDS = frozenset({"true", "t", "yes", "y", "on", "1"})
_FALSE_WORDS = frozenset({"false", "f", "no", "n", "off", "0"})
SPECIAL_FLOATS = frozenset({"nan", "infinity", "+infinity", "-infinity", "inf", "+inf", "-inf"})


@dataclass(frozen=True)
class ValueContext:
    table: str
    column: Column
    row: int

    def fail(self, message: str, kind: str = "type_mismatch") -> FixtureValueError:
        return FixtureValueError(
            message,
            table=self.table,
            column=self.column.name,
            row=self.row,
            kind=kind,
            extra={"column_kind": self.column.type.kind.value},
        )


def as_int_text(value: FixtureValue, ctx: ValueContext) -> str:
    if isinstance(value, bool):
        raise ctx.fail("boolean value for an integer column")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and _INT_RE.fullmatch(value.strip()):
        return str(int(value.strip()))
    raise ctx.fail("value is not an integer")


def as_decimal_text(value: FixtureValue, ctx: ValueContext, *, allow_special: bool) -> str:
    """Plain decimal text; special float words are returned lower-cased only when allowed."""
    if isinstance(value, bool):
        raise ctx.fail("boolean value for a numeric column")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        text = value.strip()
        if _DECIMAL_RE.fullmatch(text):
            return text[1:] if text.startswith("+") else text
        if allow_special and text.lower() in SPECIAL_FLOATS:
            return text.lower()
    raise ctx.fail("value is not a decimal number")


def as_bool(value: FixtureValue, ctx: ValueContext) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        word = value.strip().lower()
        if word in _TRUE_WORDS:
            return True
        if word in _FALSE_WORDS:
            return False
    raise ctx.fail("value is not a boolean")


def as_text(value: FixtureValue, ctx: ValueContext) -> str:
    if isinstance(value, bool):
        text = "true" if value else "false"
    elif isinstance(value, int):
        text = str(value)
    elif isinstance(value, str):
        text = value
    else:  # pragma: no cover - Fixture validation restricts value types
        raise ctx.fail("unsupported value type")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ctx.fail("text is not valid Unicode (lone surrogate)", kind="invalid_character") from exc
    return text


def as_json_text(value: FixtureValue, ctx: ValueContext) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    text = as_text(value, ctx)
    try:
        json.loads(text)
    except ValueError as exc:
        raise ctx.fail("value is not valid JSON text") from exc
    return text


def as_uuid_text(value: FixtureValue, ctx: ValueContext) -> str:
    if not isinstance(value, str):
        raise ctx.fail("value is not a UUID")
    try:
        return str(uuid.UUID(value.strip()))
    except ValueError as exc:
        raise ctx.fail("value is not a UUID") from exc


def parse_date(value: FixtureValue, ctx: ValueContext) -> date:
    if not isinstance(value, str):
        raise ctx.fail("value is not an ISO 8601 date")
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise ctx.fail("value is not an ISO 8601 date") from exc


def _check_fraction(text: str, ctx: ValueContext) -> None:
    """``fromisoformat`` silently truncates sub-microsecond digits; refuse instead of losing precision."""
    match = _FRACTION_RE.search(text)
    if match and len(match.group(1)) > 6 and match.group(1)[6:].strip("0"):
        raise ctx.fail("fractional seconds beyond microsecond precision", kind="precision_loss")


def parse_datetime(value: FixtureValue, ctx: ValueContext) -> datetime:
    if not isinstance(value, str):
        raise ctx.fail("value is not an ISO 8601 timestamp")
    _check_fraction(value, ctx)
    try:
        return datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise ctx.fail("value is not an ISO 8601 timestamp") from exc


def parse_time(value: FixtureValue, ctx: ValueContext) -> time:
    if not isinstance(value, str):
        raise ctx.fail("value is not an ISO 8601 time")
    _check_fraction(value, ctx)
    try:
        return time.fromisoformat(value.strip())
    except ValueError as exc:
        raise ctx.fail("value is not an ISO 8601 time") from exc


def to_utc_naive(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt
    return dt.astimezone(UTC).replace(tzinfo=None)


def as_bytes(value: FixtureValue, ctx: ValueContext) -> bytes:
    """Binary fixture values are PostgreSQL hex text (``\\x0a1b``); other text is taken as UTF-8."""
    if not isinstance(value, str):
        raise ctx.fail("binary value must be a string")
    if value.startswith("\\x"):
        if not _HEX_BYTEA_RE.fullmatch(value):
            raise ctx.fail("malformed hex binary value")
        return bytes.fromhex(value[2:])
    return as_text(value, ctx).encode("utf-8")


def check_enum(text: str, ctx: ValueContext) -> str:
    allowed = ctx.column.type.enum_values
    if allowed is not None and text not in allowed:
        raise ctx.fail("value is not one of the enum labels")
    return text
