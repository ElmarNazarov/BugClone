# SPDX-License-Identifier: Apache-2.0
"""Campaign budget accounting and stop conditions (BD-19, DT-15)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from bugclone_domain.models.discovery import DiscoveryBudget

StopReason = Literal[
    "completed",
    "frontier_exhausted",
    "no_progress",
    "budget_actions",
    "budget_episodes",
    "budget_wall_time",
    "budget_storage",
    "paused",
    "cancelled",
    "infra_failure",
    "policy_denied",
]
BUDGET_REASONS: frozenset[str] = frozenset({"budget_actions", "budget_episodes", "budget_wall_time", "budget_storage"})


@dataclass
class BudgetTracker:
    budget: DiscoveryBudget
    clock: Callable[[], float] = time.monotonic
    actions_used: int = 0
    episodes_used: int = 0
    storage_bytes: int = 0
    started: float = field(default=0.0)
    elapsed_offset: float = 0.0

    def __post_init__(self) -> None:
        self.started = self.clock()

    def elapsed(self) -> float:
        return self.elapsed_offset + (self.clock() - self.started)

    def remaining_seconds(self) -> float:
        return max(0.0, self.budget.max_wall_seconds - self.elapsed())

    def remaining_actions(self) -> int:
        return max(0, self.budget.max_actions - self.actions_used)

    def exhausted(self) -> StopReason | None:
        if self.actions_used >= self.budget.max_actions:
            return "budget_actions"
        if self.episodes_used >= self.budget.max_episodes:
            return "budget_episodes"
        if self.elapsed() >= self.budget.max_wall_seconds:
            return "budget_wall_time"
        if self.storage_bytes >= self.budget.max_storage_mib * 1024 * 1024:
            return "budget_storage"
        return None

    def charge_actions(self, count: int) -> None:
        self.actions_used += max(0, count)

    def charge_storage(self, count: int) -> None:
        self.storage_bytes += max(0, count)
