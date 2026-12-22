# SPDX-License-Identifier: Apache-2.0
"""Run and discovery-campaign state machines (§7.1, §21.7): allowed exits, terminal immutability, walks."""

from __future__ import annotations

import pytest

from bugclone_domain.enums import CampaignStatus, RunStatus
from bugclone_domain.errors import InvalidStateTransition
from bugclone_domain.state import (
    CAMPAIGN_TERMINAL,
    RUN_TERMINAL,
    allowed_campaign_transitions,
    allowed_run_transitions,
    check_campaign_transition,
    check_run_transition,
    is_campaign_terminal,
    is_run_terminal,
    walk,
)


@pytest.mark.req("FR-39", "T-22")
@pytest.mark.parametrize("status", sorted(RUN_TERMINAL, key=lambda s: s.value))
def test_terminal_runs_have_no_exits(status: RunStatus) -> None:
    assert is_run_terminal(status)
    assert allowed_run_transitions(status) == frozenset()
    with pytest.raises(InvalidStateTransition, match="terminal runs are immutable") as info:
        check_run_transition(status, RunStatus.QUEUED)
    assert info.value.details == {"from": status.value, "to": RunStatus.QUEUED.value}


@pytest.mark.req("FR-39", "T-22")
def test_cancelling_run_only_finishes_as_cancelled_or_failed() -> None:
    assert allowed_run_transitions(RunStatus.CANCELLING) == {RunStatus.CANCELLED, RunStatus.FAILED}
    assert check_run_transition(RunStatus.CANCELLING, RunStatus.FAILED) is RunStatus.FAILED
    for target in (RunStatus.BUDGET_EXHAUSTED, RunStatus.POLICY_DENIED, RunStatus.CANCELLING, RunStatus.SEARCHING):
        with pytest.raises(InvalidStateTransition, match="is not allowed"):
            check_run_transition(RunStatus.CANCELLING, target)


@pytest.mark.req("FR-39", "T-22")
def test_draft_run_exits() -> None:
    assert allowed_run_transitions(RunStatus.DRAFT) == {
        RunStatus.QUEUED,
        RunStatus.CANCELLED,
        RunStatus.FAILED,
        RunStatus.POLICY_DENIED,
    }
    for target in (RunStatus.CANCELLING, RunStatus.BUDGET_EXHAUSTED, RunStatus.INGESTING):
        with pytest.raises(InvalidStateTransition) as info:
            check_run_transition(RunStatus.DRAFT, target)
        assert info.value.details == {"from": "DRAFT", "to": target.value}


@pytest.mark.req("FR-39", "T-22")
def test_working_runs_take_universal_exits_and_retry_any_stage() -> None:
    universal = {RunStatus.CANCELLING, RunStatus.FAILED, RunStatus.BUDGET_EXHAUSTED, RunStatus.POLICY_DENIED}
    for status in (RunStatus.QUEUED, RunStatus.SEARCHING, RunStatus.WAITING_APPROVAL, RunStatus.RETRYING):
        assert universal <= allowed_run_transitions(status)
    assert RunStatus.SEARCHING in allowed_run_transitions(RunStatus.RETRYING)
    assert RunStatus.COMPLETED not in allowed_run_transitions(RunStatus.RETRYING)
    assert not is_run_terminal(RunStatus.CANCELLING)


@pytest.mark.req("FR-39", "T-22")
def test_walk_validates_whole_paths() -> None:
    assert walk([RunStatus.DRAFT]) is RunStatus.DRAFT
    assert (
        walk(
            [
                RunStatus.QUEUED,
                RunStatus.INGESTING,
                RunStatus.RETRYING,
                RunStatus.PLANNING,
                RunStatus.WAITING_APPROVAL,
                RunStatus.PROVISIONING,
                RunStatus.CANCELLING,
                RunStatus.CANCELLED,
            ]
        )
        is RunStatus.CANCELLED
    )
    with pytest.raises(InvalidStateTransition, match=r"QUEUED -> .*VERIFYING is not allowed"):
        walk([RunStatus.DRAFT, RunStatus.QUEUED, RunStatus.VERIFYING])
    with pytest.raises(StopIteration):
        walk([])


@pytest.mark.req("BD-17", "NFR-21")
@pytest.mark.parametrize("status", sorted(CAMPAIGN_TERMINAL, key=lambda s: s.value))
def test_terminal_campaigns_are_immutable(status: CampaignStatus) -> None:
    assert is_campaign_terminal(status)
    assert allowed_campaign_transitions(status) == frozenset()
    with pytest.raises(InvalidStateTransition, match="campaign is terminal") as info:
        check_campaign_transition(status, CampaignStatus.QUEUED)
    assert info.value.details == {"from": status.value, "to": "QUEUED"}


@pytest.mark.req("BD-17", "NFR-21")
def test_campaign_cancelling_and_forbidden_transitions() -> None:
    assert allowed_campaign_transitions(CampaignStatus.CANCELLING) == {CampaignStatus.CANCELLED, CampaignStatus.FAILED}
    assert check_campaign_transition(CampaignStatus.CANCELLING, CampaignStatus.CANCELLED) is CampaignStatus.CANCELLED
    with pytest.raises(InvalidStateTransition, match="campaign transition"):
        check_campaign_transition(CampaignStatus.CANCELLING, CampaignStatus.POLICY_DENIED)
    with pytest.raises(InvalidStateTransition, match="is not allowed") as info:
        check_campaign_transition(CampaignStatus.DRAFT, CampaignStatus.EXPLORING)
    assert info.value.details == {"from": "DRAFT", "to": "EXPLORING"}
    assert check_campaign_transition(CampaignStatus.PAUSED, CampaignStatus.VERIFYING) is CampaignStatus.VERIFYING
    assert check_campaign_transition(CampaignStatus.EXPLORING, CampaignStatus.BUDGET_EXHAUSTED) is (
        CampaignStatus.BUDGET_EXHAUSTED
    )
    assert not is_campaign_terminal(CampaignStatus.PAUSED)
