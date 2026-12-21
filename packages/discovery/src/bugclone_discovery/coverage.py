# SPDX-License-Identifier: Apache-2.0
"""Coverage model (BD-14, DT-11): endpoints x methods x roles x status classes x states.

Denominators come only from a known universe (the approved OpenAPI document and declared roles);
states and transitions have no known universe and are reported with ``denominator=None``. Source
line/branch coverage is never inferred from HTTP traffic: without instrumentation it is reported as
unsupported ("DOM/HTTP coverage is not code coverage").
"""

from __future__ import annotations

from dataclasses import dataclass, field

from bugclone_discovery.appmodel import AppModel
from bugclone_domain.models.discovery import CoverageMetric, CoverageReport

STATUS_CLASSES = ("2xx", "4xx")
MAX_UNVISITED = 200


def status_class(status: int | None) -> str:
    if status is None:
        return "none"
    return f"{status // 100}xx"


def coverage_key(operation_id: str, role: str | None, status: int | None) -> str:
    return f"{operation_id}|{role or '-'}|{status_class(status)}"


@dataclass
class CoverageTracker:
    model: AppModel
    universe_version: str = "1"
    cells: set[str] = field(default_factory=set)
    actions: set[tuple[str, str]] = field(default_factory=set)
    endpoints: set[str] = field(default_factory=set)
    roles: set[str] = field(default_factory=set)
    states: set[str] = field(default_factory=set)
    transitions: set[tuple[str, str, str, str]] = field(default_factory=set)
    unsupported: list[str] = field(default_factory=list)

    def _roles_for(self, secured: bool) -> list[str]:
        return list(self.model.roles) if secured and self.model.roles else ["-"]

    def hit(self, operation_id: str, role: str | None, status: int | None) -> bool:
        """Record one executed request; returns True when the (op, role, status class) cell is new."""
        op = self.model.operations.get(operation_id)
        if op is None:
            return False
        role_key = role or "-"
        self.endpoints.add(f"{op.method} {op.path}")
        self.actions.add((operation_id, role_key))
        if role:
            self.roles.add(role)
        key = coverage_key(operation_id, role, status)
        new = key not in self.cells
        self.cells.add(key)
        return new

    def seen_cell(self, operation_id: str, role: str | None, status_cls: str) -> bool:
        return f"{operation_id}|{role or '-'}|{status_cls}" in self.cells

    def add_state(self, state_hash: str) -> bool:
        new = state_hash not in self.states
        self.states.add(state_hash)
        return new

    def add_transition(self, before: str, after: str, handle: str, actor: str) -> bool:
        key = (before, after, handle, actor)
        new = key not in self.transitions
        self.transitions.add(key)
        return new

    def restore(self, cells: set[str], states: set[str], transitions: set[tuple[str, str, str, str]]) -> None:
        """Rehydrate from persisted progress (resume after pause or a lost lease)."""
        for cell in cells:
            op_id, role, _cls = [*cell.split("|"), "", "", ""][:3]
            op = self.model.operations.get(op_id)
            if op is None:
                continue
            self.cells.add(cell)
            self.actions.add((op_id, role))
            self.endpoints.add(f"{op.method} {op.path}")
            if role and role != "-":
                self.roles.add(role)
        self.states |= states
        self.transitions |= transitions

    def report(self, campaign_id: str) -> CoverageReport:
        ops = self.model.operations
        action_universe = {(op_id, r) for op_id, op in ops.items() for r in self._roles_for(op.secured)}
        cell_universe = {f"{op_id}|{r}|{c}" for op_id, r in action_universe for c in STATUS_CLASSES}
        endpoints_universe = {f"{op.method} {op.path}" for op in ops.values()}
        metrics = [
            CoverageMetric(
                metric_kind="endpoints",
                numerator=len(self.endpoints & endpoints_universe),
                denominator=len(endpoints_universe),
                source="openapi",
                universe_version=self.universe_version,
            ),
            CoverageMetric(
                metric_kind="actions",
                numerator=len(self.actions & action_universe),
                denominator=len(action_universe),
                source="openapi",
                universe_version=self.universe_version,
                exclusions=["operation x role pairs; status classes are reported in notes"],
            ),
            CoverageMetric(
                metric_kind="roles",
                numerator=len(self.roles & set(self.model.roles)),
                denominator=len(self.model.roles) or None,
                source="semantic_runner",
                universe_version=self.universe_version,
            ),
            CoverageMetric(
                metric_kind="states", numerator=len(self.states), denominator=None, source="semantic_runner"
            ),
            CoverageMetric(
                metric_kind="transitions", numerator=len(self.transitions), denominator=None, source="semantic_runner"
            ),
            CoverageMetric(
                metric_kind="branches",
                numerator=0,
                denominator=None,
                source="unknown",
                exclusions=["no source instrumentation in this profile: source coverage is unknown"],
            ),
        ]
        unvisited = sorted(f"endpoint {e}" for e in endpoints_universe - self.endpoints)
        unvisited += sorted(f"action {op}/{role}" for op, role in action_universe - self.actions)
        covered_cells = len(self.cells & cell_universe)
        notes = [
            "DOM/HTTP coverage is not code coverage",
            f"endpoint x role x status-class cells covered: {covered_cells} of {len(cell_universe)} (2xx/4xx)",
            "zero findings in a budgeted campaign is not proof that the application is free of defects",
        ]
        unsupported = list(dict.fromkeys(self.unsupported))
        unsupported.append("lines/branches: no instrumentation adapter configured")
        if not self.model.ui_routes:
            unsupported.append("routes: no UI routes in the approved inputs (API-only campaign)")
        return CoverageReport(
            campaign_id=campaign_id,
            metrics=metrics,
            unvisited=unvisited[:MAX_UNVISITED],
            unsupported=unsupported,
            notes=notes,
        )
