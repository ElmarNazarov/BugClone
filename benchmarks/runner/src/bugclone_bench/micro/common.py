# SPDX-License-Identifier: Apache-2.0
"""Shared helpers for the micro-benchmarks (no BugClone stack needed)."""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Timing:
    """Median of repeated wall-clock samples of one operation."""

    samples: list[float]

    @property
    def median_s(self) -> float:
        return statistics.median(self.samples)

    @property
    def per_second(self) -> float:
        median = self.median_s
        return 0.0 if median <= 0 else 1.0 / median


def measure(fn: Callable[[], Any], *, repeat: int, warmup: int = 1) -> tuple[Timing, Any]:
    """Run ``fn`` ``warmup`` times unmeasured, then ``repeat`` times; returns the timing and last result."""
    result: Any = None
    for _ in range(max(0, warmup)):
        result = fn()
    samples: list[float] = []
    for _ in range(max(1, repeat)):
        started = time.perf_counter()
        result = fn()
        samples.append(time.perf_counter() - started)
    return Timing(samples), result


def rate(count: float, seconds: float) -> float:
    return 0.0 if seconds <= 0 else count / seconds


MIB = 1024.0 * 1024.0
