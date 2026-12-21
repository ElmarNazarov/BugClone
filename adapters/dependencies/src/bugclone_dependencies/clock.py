# SPDX-License-Identifier: Apache-2.0
"""Deterministic clock for virtualized dependencies (``DependencySpec.clock_profile``)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import Field

from bugclone_domain.models.common import StrictModel

DEFAULT_FROZEN_AT = datetime(2025, 1, 1, tzinfo=UTC)


class ClockConfig(StrictModel):
    mode: Literal["real", "frozen", "offset"] = "real"
    frozen_at: datetime = Field(default=DEFAULT_FROZEN_AT, description="Start instant for frozen mode")
    offset_ms: int = Field(default=0, description="Shift applied to the real clock in offset mode")


class StubClock:
    """``real`` follows wall time, ``frozen`` only moves via :meth:`advance`, ``offset`` shifts wall time."""

    def __init__(self, config: ClockConfig | None = None) -> None:
        self._config = config or ClockConfig()
        self._frozen = self._config.frozen_at.astimezone(UTC)
        self._extra = timedelta(milliseconds=self._config.offset_ms)

    @property
    def mode(self) -> str:
        return self._config.mode

    def now(self) -> datetime:
        if self._config.mode == "frozen":
            return self._frozen
        now = datetime.now(UTC)
        return now + self._extra if self._config.mode == "offset" else now

    def epoch_ms(self) -> int:
        return int(self.now().timestamp() * 1000)

    def advance(self, ms: int) -> datetime:
        """Move a frozen/offset clock forward (negative values move it back). Real clocks cannot move."""
        if self._config.mode == "real":
            raise ValueError("a real clock cannot be advanced; configure clock mode 'frozen' or 'offset'")
        delta = timedelta(milliseconds=ms)
        if self._config.mode == "frozen":
            self._frozen += delta
        else:
            self._extra += delta
        return self.now()

    def set(self, instant: datetime) -> datetime:
        if self._config.mode != "frozen":
            raise ValueError("only a frozen clock can be set to an absolute instant")
        self._frozen = instant.astimezone(UTC) if instant.tzinfo else instant.replace(tzinfo=UTC)
        return self._frozen

    def reset(self) -> None:
        self._frozen = self._config.frozen_at.astimezone(UTC)
        self._extra = timedelta(milliseconds=self._config.offset_ms)

    @staticmethod
    def http_date(instant: datetime) -> str:
        return instant.astimezone(UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")
