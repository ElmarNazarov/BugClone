# SPDX-License-Identifier: Apache-2.0
"""Scoped access to the observations of an ``ExecutionReceipt`` (implements ``semantics.Lookup``).

ValueRefs resolve against the *latest* observation of a request inside the check's phase scope
(preconditions -> ``setup``; expected -> ``actions`` + ``observe``), as documented in
``bugclone_domain.models.oracle``. "Latest" orders by phase first, then by position in the receipt
list (receipts list observations in execution order).

UI observations carry no selector; they are mapped back to the step that produced them through
``(phase, action_index, step_index)`` where ``action_index`` indexes the compiled phase action list
of the ``ExecutablePlan`` (the browser-runner contract ``items[].action_index``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from bugclone_domain.compile import ExecutablePlan
from bugclone_domain.models.oracle import (
    Action,
    ExecutionReceipt,
    HttpObservation,
    Selector,
    UiAction,
    UiObservation,
    UiStep,
)
from bugclone_oracle.semantics import PHASE_RANK, SCOPE_PHASES, Scope

_UI_INDEX_REF = re.compile(r"^(\d+):(\d+)$")


def selector_key(selector: Mapping[str, Any] | Selector) -> tuple[tuple[str, Any], ...]:
    data = selector.model_dump(mode="json") if isinstance(selector, Selector) else dict(selector)
    return tuple(sorted((k, v) for k, v in data.items() if v is not None))


class ReceiptLookup:
    """Read-only, scope-aware view of a receipt for check evaluation."""

    def __init__(self, receipt: ExecutionReceipt, plan: ExecutablePlan) -> None:
        self._receipt = receipt
        self._plan = plan
        self._phase_actions: dict[str, list[Action]] = {
            "setup": list(plan.setup),
            "actions": list(plan.actions),
            "observe": list(plan.observe),
        }

    # -- helpers ---------------------------------------------------------------------------------
    @staticmethod
    def phases(scope: Scope) -> tuple[str, ...]:
        return SCOPE_PHASES[scope]

    def http_observations(self, scope: Scope) -> list[HttpObservation]:
        """HTTP observations of the scope in (phase, receipt order) order."""
        phases = self.phases(scope)
        indexed = [(PHASE_RANK[o.phase], i, o) for i, o in enumerate(self._receipt.http) if o.phase in phases]
        return [o for _, _, o in sorted(indexed, key=lambda item: (item[0], item[1]))]

    def latest_http(self, request: str, scope: Scope) -> HttpObservation | None:
        matching = [o for o in self.http_observations(scope) if o.request == request]
        return matching[-1] if matching else None

    def step_for(self, observation: UiObservation) -> UiStep | None:
        actions = self._phase_actions.get(observation.phase, [])
        if not 0 <= observation.action_index < len(actions):
            return None
        action = actions[observation.action_index]
        if not isinstance(action, UiAction) or not 0 <= observation.step_index < len(action.steps):
            return None
        return action.steps[observation.step_index]

    def _ui_in_scope(self, scope: Scope) -> list[tuple[UiObservation, UiStep]]:
        phases = self.phases(scope)
        rows: list[tuple[tuple[int, int, int, int], UiObservation, UiStep]] = []
        for i, obs in enumerate(self._receipt.ui):
            if obs.phase not in phases:
                continue
            step = self.step_for(obs)
            if step is None:
                continue
            rows.append(((PHASE_RANK[obs.phase], obs.action_index, obs.step_index, i), obs, step))
        rows.sort(key=lambda row: row[0])
        return [(obs, step) for _, obs, step in rows]

    @staticmethod
    def _ui_dict(obs: UiObservation, step: UiStep) -> dict[str, Any]:
        data: dict[str, Any] = dict(obs.model_dump(mode="json"))
        data["step_action"] = step.action
        return data

    # -- semantics.Lookup ------------------------------------------------------------------------
    def http(self, request: str, scope: Scope) -> Mapping[str, Any] | None:
        obs = self.latest_http(request, scope)
        return obs.model_dump(mode="json") if obs is not None else None

    def http_all(self, scope: Scope) -> list[Mapping[str, Any]]:
        return [o.model_dump(mode="json") for o in self.http_observations(scope)]

    def sql(self, name: str, scope: Scope) -> Mapping[str, Any] | None:
        phases = self.phases(scope)
        best: tuple[tuple[int, int], Any] | None = None
        for i, obs in enumerate(self._receipt.sql):
            if obs.phase in phases and obs.name == name:
                key = (PHASE_RANK[obs.phase], i)
                if best is None or key > best[0]:
                    best = (key, obs)
        return best[1].model_dump(mode="json") if best is not None else None

    def command(self, name: str, scope: Scope) -> Mapping[str, Any] | None:
        phases = self.phases(scope)
        best: tuple[tuple[int, int], Any] | None = None
        for i, obs in enumerate(self._receipt.commands):
            if obs.phase in phases and obs.command == name:
                key = (PHASE_RANK[obs.phase], i)
                if best is None or key > best[0]:
                    best = (key, obs)
        return best[1].model_dump(mode="json") if best is not None else None

    def ui_for_selector(self, selector: Mapping[str, Any], scope: Scope) -> list[Mapping[str, Any]]:
        wanted = selector_key(selector)
        return [
            self._ui_dict(obs, step)
            for obs, step in self._ui_in_scope(scope)
            if step.target is not None and selector_key(step.target) == wanted
        ]

    def ui_ref(self, ref: str, scope: Scope) -> Mapping[str, Any] | None:
        match = _UI_INDEX_REF.match(ref)
        candidates = []
        for obs, step in self._ui_in_scope(scope):
            if match is not None:
                if (obs.action_index, obs.step_index) == (int(match.group(1)), int(match.group(2))):
                    candidates.append(self._ui_dict(obs, step))
            elif step.target is not None and step.target.testid == ref:
                candidates.append(self._ui_dict(obs, step))
        return candidates[-1] if candidates else None

    def logs(self, service: str | None) -> Mapping[str, str] | None:
        excerpts = self._receipt.logs_excerpt
        if service is not None:
            return {service: excerpts[service]} if service in excerpts else None
        return dict(excerpts) if excerpts else None

    def variable(self, name: str) -> tuple[bool, Any]:
        if name in self._receipt.variables:
            return True, self._receipt.variables[name]
        if name in self._plan.variables:
            return True, self._plan.variables[name]
        return False, None

    def unsupported_reason(self, source: str) -> str | None:
        return None
