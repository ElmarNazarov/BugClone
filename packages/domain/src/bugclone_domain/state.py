# SPDX-License-Identifier: Apache-2.0
"""Run and discovery-campaign state machines (§7.1, §21.7).

Run.status (process axis) and Run.verdict (quality axis) are independent. Terminal runs are
immutable: any transition out of a terminal status raises :class:`InvalidStateTransition`.
"""

from __future__ import annotations

from collections.abc import Iterable

from bugclone_domain.enums import CampaignStatus, RunStatus
from bugclone_domain.errors import InvalidStateTransition

RUN_TERMINAL: frozenset[RunStatus] = frozenset(
    {
        RunStatus.COMPLETED,
        RunStatus.CANCELLED,
        RunStatus.FAILED,
        RunStatus.BUDGET_EXHAUSTED,
        RunStatus.POLICY_DENIED,
    }
)

RUN_PAUSED: frozenset[RunStatus] = frozenset({RunStatus.WAITING_APPROVAL, RunStatus.WAITING_INPUT})

RUN_WORK_STAGES: tuple[RunStatus, ...] = (
    RunStatus.INGESTING,
    RunStatus.PLANNING,
    RunStatus.PROVISIONING,
    RunStatus.BASELINE,
    RunStatus.SEARCHING,
    RunStatus.VERIFYING,
    RunStatus.PACKAGING,
)

# Exits that every non-terminal status may take.
_UNIVERSAL_EXITS: frozenset[RunStatus] = frozenset(
    {RunStatus.CANCELLING, RunStatus.FAILED, RunStatus.BUDGET_EXHAUSTED, RunStatus.POLICY_DENIED}
)

_RUN_FORWARD: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.DRAFT: frozenset({RunStatus.QUEUED, RunStatus.CANCELLED}),
    RunStatus.QUEUED: frozenset({RunStatus.INGESTING, RunStatus.PROVISIONING, RunStatus.CANCELLED}),
    RunStatus.INGESTING: frozenset({RunStatus.PLANNING, RunStatus.WAITING_INPUT, RunStatus.RETRYING}),
    RunStatus.PLANNING: frozenset(
        {
            RunStatus.WAITING_APPROVAL,
            RunStatus.WAITING_INPUT,
            RunStatus.PROVISIONING,
            RunStatus.COMPLETED,
            RunStatus.RETRYING,
        }
    ),
    RunStatus.WAITING_APPROVAL: frozenset(
        {RunStatus.PLANNING, RunStatus.PROVISIONING, RunStatus.PACKAGING, RunStatus.COMPLETED}
    ),
    RunStatus.WAITING_INPUT: frozenset(
        {RunStatus.INGESTING, RunStatus.PLANNING, RunStatus.PROVISIONING, RunStatus.COMPLETED}
    ),
    RunStatus.PROVISIONING: frozenset(
        {RunStatus.BASELINE, RunStatus.VERIFYING, RunStatus.COMPLETED, RunStatus.RETRYING}
    ),
    RunStatus.BASELINE: frozenset({RunStatus.SEARCHING, RunStatus.VERIFYING, RunStatus.COMPLETED, RunStatus.RETRYING}),
    RunStatus.SEARCHING: frozenset({RunStatus.VERIFYING, RunStatus.COMPLETED, RunStatus.RETRYING}),
    RunStatus.VERIFYING: frozenset({RunStatus.PACKAGING, RunStatus.COMPLETED, RunStatus.RETRYING}),
    RunStatus.PACKAGING: frozenset({RunStatus.COMPLETED, RunStatus.WAITING_APPROVAL, RunStatus.RETRYING}),
    RunStatus.RETRYING: frozenset(RUN_WORK_STAGES),
    RunStatus.CANCELLING: frozenset({RunStatus.CANCELLED, RunStatus.FAILED}),
}


def is_run_terminal(status: RunStatus) -> bool:
    return status in RUN_TERMINAL


def allowed_run_transitions(current: RunStatus) -> frozenset[RunStatus]:
    if current in RUN_TERMINAL:
        return frozenset()
    forward = _RUN_FORWARD.get(current, frozenset())
    if current == RunStatus.CANCELLING:
        return forward
    if current == RunStatus.DRAFT:
        return forward | {RunStatus.FAILED, RunStatus.POLICY_DENIED}
    return forward | _UNIVERSAL_EXITS


def check_run_transition(current: RunStatus, target: RunStatus) -> RunStatus:
    """Validate a transition; returns ``target`` or raises :class:`InvalidStateTransition`."""
    if current in RUN_TERMINAL:
        raise InvalidStateTransition(
            f"run is terminal ({current}); terminal runs are immutable",
            details={"from": current.value, "to": target.value},
        )
    if target not in allowed_run_transitions(current):
        raise InvalidStateTransition(
            f"transition {current} -> {target} is not allowed",
            details={"from": current.value, "to": target.value},
        )
    return target


CAMPAIGN_TERMINAL: frozenset[CampaignStatus] = frozenset(
    {
        CampaignStatus.COMPLETED,
        CampaignStatus.CANCELLED,
        CampaignStatus.FAILED,
        CampaignStatus.BUDGET_EXHAUSTED,
        CampaignStatus.POLICY_DENIED,
    }
)

_CAMPAIGN_UNIVERSAL: frozenset[CampaignStatus] = frozenset(
    {
        CampaignStatus.CANCELLING,
        CampaignStatus.FAILED,
        CampaignStatus.BUDGET_EXHAUSTED,
        CampaignStatus.POLICY_DENIED,
    }
)

_CAMPAIGN_FORWARD: dict[CampaignStatus, frozenset[CampaignStatus]] = {
    CampaignStatus.DRAFT: frozenset({CampaignStatus.VALIDATING, CampaignStatus.CANCELLED}),
    CampaignStatus.VALIDATING: frozenset(
        {CampaignStatus.WAITING_APPROVAL, CampaignStatus.QUEUED, CampaignStatus.WAITING_INPUT}
    ),
    # WAITING_APPROVAL: the start approval (from VALIDATING), or - added in 0.11 - an approval a running
    # campaign needs before it can continue (e.g. ENABLE_DEPENDENCY_EGRESS for an image build, from QUEUED
    # or PROVISIONING). Approved -> QUEUED or straight back to PROVISIONING; withdrawn -> CANCELLED;
    # denied/expired -> POLICY_DENIED (universal).
    CampaignStatus.WAITING_APPROVAL: frozenset(
        {CampaignStatus.QUEUED, CampaignStatus.PROVISIONING, CampaignStatus.CANCELLED}
    ),
    CampaignStatus.WAITING_INPUT: frozenset({CampaignStatus.VALIDATING, CampaignStatus.QUEUED}),
    CampaignStatus.QUEUED: frozenset(
        {CampaignStatus.PROVISIONING, CampaignStatus.PAUSED, CampaignStatus.WAITING_APPROVAL}
    ),
    CampaignStatus.PROVISIONING: frozenset(
        {CampaignStatus.EXPLORING, CampaignStatus.PAUSED, CampaignStatus.WAITING_APPROVAL}
    ),
    CampaignStatus.EXPLORING: frozenset(
        {CampaignStatus.TRIAGING, CampaignStatus.PAUSED, CampaignStatus.PROVISIONING, CampaignStatus.COMPLETED}
    ),
    CampaignStatus.TRIAGING: frozenset(
        {CampaignStatus.VERIFYING, CampaignStatus.EXPLORING, CampaignStatus.COMPLETED, CampaignStatus.PAUSED}
    ),
    CampaignStatus.VERIFYING: frozenset(
        {CampaignStatus.COMPLETED, CampaignStatus.EXPLORING, CampaignStatus.TRIAGING, CampaignStatus.PAUSED}
    ),
    CampaignStatus.PAUSED: frozenset(
        {
            CampaignStatus.QUEUED,
            CampaignStatus.PROVISIONING,
            CampaignStatus.EXPLORING,
            CampaignStatus.TRIAGING,
            CampaignStatus.VERIFYING,
        }
    ),
    CampaignStatus.CANCELLING: frozenset({CampaignStatus.CANCELLED, CampaignStatus.FAILED}),
}


def is_campaign_terminal(status: CampaignStatus) -> bool:
    return status in CAMPAIGN_TERMINAL


def allowed_campaign_transitions(current: CampaignStatus) -> frozenset[CampaignStatus]:
    if current in CAMPAIGN_TERMINAL:
        return frozenset()
    forward = _CAMPAIGN_FORWARD.get(current, frozenset())
    if current == CampaignStatus.CANCELLING:
        return forward
    return forward | _CAMPAIGN_UNIVERSAL


def check_campaign_transition(current: CampaignStatus, target: CampaignStatus) -> CampaignStatus:
    if current in CAMPAIGN_TERMINAL:
        raise InvalidStateTransition(
            f"campaign is terminal ({current})", details={"from": current.value, "to": target.value}
        )
    if target not in allowed_campaign_transitions(current):
        raise InvalidStateTransition(
            f"campaign transition {current} -> {target} is not allowed",
            details={"from": current.value, "to": target.value},
        )
    return target


def walk(statuses: Iterable[RunStatus]) -> RunStatus:
    """Validate a whole path of run statuses (test helper); returns the last status."""
    it = iter(statuses)
    current = next(it)
    for nxt in it:
        current = check_run_transition(current, nxt)
    return current
