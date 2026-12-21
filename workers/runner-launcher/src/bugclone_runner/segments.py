# SPDX-License-Identifier: Apache-2.0
"""Split an ExecutablePlan into ordered executor segments.

* ``runner``  - http / sql_observe / wait / event actions -> runner-image container (sandbox_exec)
* ``command`` - approved commands -> ``exec`` in the named target service
* ``ui``      - UI actions -> browser-runner container

Consecutive actions handled by the same executor form one segment; segments run strictly in plan
order (setup -> actions -> observe), so cross-executor ordering is preserved and variables saved by
an earlier segment are handed to the next one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from bugclone_domain.compile import ExecutablePlan, Phase
from bugclone_domain.models.oracle import Action, CommandAction, UiAction
from bugclone_runner.constants import UI_ARTIFACTS_DIR

ExecutorKind = Literal["runner", "command", "ui"]


@dataclass(frozen=True)
class PlannedAction:
    phase: Phase
    index: int
    action: Action


@dataclass
class Segment:
    kind: ExecutorKind
    items: list[PlannedAction] = field(default_factory=list)


def executor_kind(action: Action) -> ExecutorKind:
    if isinstance(action, UiAction):
        return "ui"
    if isinstance(action, CommandAction):
        return "command"
    return "runner"


def plan_segments(plan: ExecutablePlan) -> list[Segment]:
    segments: list[Segment] = []
    for phase, actions in plan.phases():
        for index, action in enumerate(actions):
            kind = executor_kind(action)
            if not segments or segments[-1].kind != kind:
                segments.append(Segment(kind=kind))
            segments[-1].items.append(PlannedAction(phase=phase, index=index, action=action))
    return segments


def total_actions(plan: ExecutablePlan) -> int:
    return sum(len(actions) for _, actions in plan.phases())


def sub_plan(plan: ExecutablePlan, segment: Segment, variables: dict[str, Any]) -> ExecutablePlan:
    """The plan restricted to one runner segment (phase membership preserved)."""
    by_phase: dict[Phase, list[Action]] = {"setup": [], "actions": [], "observe": []}
    for item in segment.items:
        by_phase[item.phase].append(item.action)
    return plan.model_copy(
        update={
            "variables": {**plan.variables, **variables},
            "setup": by_phase["setup"],
            "actions": by_phase["actions"],
            "observe": by_phase["observe"],
            "has_ui": False,
        }
    )


def ui_plan_document(segment: Segment, base_urls: dict[str, str]) -> dict[str, Any]:
    """``/in/ui-plan.json`` per the browser-runner I/O contract (guide §6)."""
    items = []
    for item in segment.items:
        action = item.action
        assert isinstance(action, UiAction)
        items.append({"phase": item.phase, "action_index": item.index, "action": action.model_dump(mode="json")})
    return {"base_urls": dict(base_urls), "items": items, "artifacts_dir": UI_ARTIFACTS_DIR}
