# SPDX-License-Identifier: Apache-2.0
"""Campaign schedules (BD-21): five-field cron expressions evaluated in UTC.

Supported syntax per field: ``*``, numbers, ranges ``a-b``, lists ``a,b`` and steps ``*/n`` /
``a-b/n``. Day-of-week accepts 0-7 (0 and 7 are Sunday). When both day-of-month and day-of-week are
restricted, a day matches if either does (classic cron semantics). Names (``MON``) and macros
(``@daily``) are rejected with a clear validation error rather than guessed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from bugclone_domain.errors import ValidationFailedError

_FIELDS = (("minute", 0, 59), ("hour", 0, 23), ("day_of_month", 1, 31), ("month", 1, 12), ("day_of_week", 0, 7))
SEARCH_HORIZON = timedelta(days=366 * 9)
"""Feb 29 schedules may wait up to eight years (no leap day in 2100); anything later never fires."""
MAX_SEARCH_MINUTES = 366 * 24 * 60 * 5


def _invalid(expression: str, reason: str) -> ValidationFailedError:
    return ValidationFailedError(
        f"invalid cron expression: {reason}",
        details={"cron": expression[:100], "remediation": "use five numeric fields, e.g. '0 3 * * 1-5'"},
    )


def _parse_field(text: str, name: str, low: int, high: int, expression: str) -> frozenset[int]:
    values: set[int] = set()
    for part in text.split(","):
        if not part:
            raise _invalid(expression, f"empty list item in {name}")
        base, _, step_text = part.partition("/")
        step = 1
        if step_text:
            if not step_text.isdigit() or int(step_text) < 1:
                raise _invalid(expression, f"bad step in {name}")
            step = int(step_text)
        if base == "*":
            start, end = low, high
        elif "-" in base:
            a, _, b = base.partition("-")
            if not (a.isdigit() and b.isdigit()):
                raise _invalid(expression, f"bad range in {name}")
            start, end = int(a), int(b)
        elif base.isdigit():
            start = end = int(base)
            if step_text:
                end = high
        else:
            raise _invalid(expression, f"unsupported token {base[:10]!r} in {name}")
        if start < low or end > high or start > end:
            raise _invalid(expression, f"{name} out of range {low}-{high}")
        values.update(range(start, end + 1, step))
    if name == "day_of_week" and 7 in values:
        values.discard(7)
        values.add(0)
    return frozenset(values)


@dataclass(frozen=True)
class CronSchedule:
    expression: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    days_restricted: bool
    weekdays_restricted: bool

    @classmethod
    def parse(cls, expression: str) -> CronSchedule:
        parts = expression.split()
        if len(parts) != 5:
            raise _invalid(expression, "expected five fields (minute hour day-of-month month day-of-week)")
        parsed = [_parse_field(p, n, lo, hi, expression) for p, (n, lo, hi) in zip(parts, _FIELDS, strict=True)]
        return cls(
            expression=" ".join(parts),
            minutes=parsed[0],
            hours=parsed[1],
            days=parsed[2],
            months=parsed[3],
            weekdays=parsed[4],
            days_restricted=parts[2] != "*",
            weekdays_restricted=parts[4] != "*",
        )

    def _day_matches(self, moment: datetime) -> bool:
        dom = moment.day in self.days
        dow = (moment.isoweekday() % 7) in self.weekdays
        if self.days_restricted and self.weekdays_restricted:
            return dom or dow
        return dom and dow

    def matches(self, moment: datetime) -> bool:
        return (
            moment.minute in self.minutes
            and moment.hour in self.hours
            and moment.month in self.months
            and self._day_matches(moment)
        )

    def next_after(self, moment: datetime) -> datetime:
        """First matching minute strictly after ``moment`` (UTC)."""
        current = moment.astimezone(UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
        horizon = current + SEARCH_HORIZON
        for _ in range(MAX_SEARCH_MINUTES):
            if current > horizon:
                break
            if current.month not in self.months:
                year, month = (current.year + 1, 1) if current.month == 12 else (current.year, current.month + 1)
                current = current.replace(year=year, month=month, day=1, hour=0, minute=0)
                continue
            if not self._day_matches(current):
                current = (current + timedelta(days=1)).replace(hour=0, minute=0)
                continue
            if current.hour not in self.hours:
                current = (current + timedelta(hours=1)).replace(minute=0)
                continue
            if current.minute in self.minutes:
                return current
            current += timedelta(minutes=1)
        raise _invalid(self.expression, "the expression never matches a real date")


def next_run(expression: str, after: datetime | None = None) -> datetime:
    return CronSchedule.parse(expression).next_after(after or datetime.now(UTC))
