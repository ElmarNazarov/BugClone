# SPDX-License-Identifier: Apache-2.0
"""Fixture value literals: timestamp and time precision is never silently lost."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, time

import pytest

from bugclone_datastores.errors import FixtureValueError
from bugclone_datastores.literals import ValueContext, parse_datetime, parse_time
from bugclone_domain.models.dataset import Column, ColumnKind, ColumnType, FixtureValue


def _ctx(kind: ColumnKind) -> ValueContext:
    return ValueContext(table="public.events", column=Column(name="at", type=ColumnType(kind=kind)), row=0)


@pytest.mark.req("FR-32", "T-07")
@pytest.mark.parametrize(
    ("parse", "kind", "value"),
    [
        (parse_datetime, ColumnKind.TIMESTAMP, "2024-01-01T00:00:00.1234567"),
        (parse_datetime, ColumnKind.TIMESTAMPTZ, "2024-01-01 00:00:00,0000001+00:00"),
        (parse_time, ColumnKind.TIME, "12:30:45.9999999"),
    ],
)
def test_sub_microsecond_fractions_are_rejected_not_truncated(
    parse: Callable[[FixtureValue, ValueContext], object], kind: ColumnKind, value: str
) -> None:
    """Regression for 02c1f4ad763e: ``fromisoformat`` dropped the seventh fractional digit silently."""
    with pytest.raises(FixtureValueError) as err:
        parse(value, _ctx(kind))
    assert err.value.details["kind"] == "precision_loss"
    assert err.value.details["column"] == "at"
    assert value not in str(err.value)


@pytest.mark.req("FR-32", "T-07")
def test_microsecond_and_zero_padded_fractions_are_kept() -> None:
    """Regression for 02c1f4ad763e: only digits that would be lost are refused."""
    ts = _ctx(ColumnKind.TIMESTAMP)
    assert parse_datetime("2024-01-01T00:00:00.123456", ts) == datetime(2024, 1, 1, 0, 0, 0, 123456)
    assert parse_datetime("2024-01-01T00:00:00.1234560", ts) == datetime(2024, 1, 1, 0, 0, 0, 123456)
    assert parse_time("12:30:45.5000000", _ctx(ColumnKind.TIME)) == time(12, 30, 45, 500000)
