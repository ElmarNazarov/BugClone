# SPDX-License-Identifier: Apache-2.0
"""DT-07: a campaign may run with an AI-proposed invariant that is not approved yet; its findings stay
NEEDS_ORACLE_REVIEW and never become strict defects (BD-10)."""

from __future__ import annotations

from typing import Any

import pytest

from bugclone_discovery.appmodel import LoadedApp
from bugclone_discovery.bench import run_campaign
from bugclone_discovery.replicas import WarehouseReplica
from bugclone_discovery.testing import InProcessSandbox
from bugclone_discovery.worker import effective_invariants
from bugclone_domain.enums import (
    DiscoveryCapability,
    FindingStatus,
    InvariantProvenance,
    InvariantReviewStatus,
)
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.discovery import DiscoveryBudget, DiscoverySpec, InvariantSpec

RULE = "allocation-lte-order-v1"


def _proposal(app: LoadedApp, *, version: int = 1) -> InvariantSpec:
    base = next(s for s in app.declared_invariants if s.invariant_id == RULE)
    return base.model_copy(
        update={
            "invariant_id": "ai-allocation-guess",
            "version": version,
            "provenance": InvariantProvenance.AI_PROPOSED,
            "review_status": InvariantReviewStatus.PROPOSED,
        }
    )


@pytest.mark.req("DT-07", "BD-10")
def test_a_named_proposal_runs_as_proposed_and_unknown_names_stay_errors(warehouse_app: LoadedApp) -> None:
    declared = list(warehouse_app.declared_invariants)
    v1, v2 = _proposal(warehouse_app), _proposal(warehouse_app, version=2)
    (chosen,) = effective_invariants(declared, [], ["ai-allocation-guess"], [v1, v2])
    assert chosen.version == 2 and chosen.review_status == InvariantReviewStatus.PROPOSED
    assert not chosen.supports_strict_verification()
    # an approved registry version always wins over a pending proposal
    approved = v1.model_copy(update={"provenance": InvariantProvenance.USER_APPROVED,
                                     "review_status": InvariantReviewStatus.APPROVED, "version": 3})  # fmt: skip
    (winner,) = effective_invariants(declared, [approved], ["ai-allocation-guess"], [v2])
    assert winner.version == 3 and winner.supports_strict_verification()
    # without naming it a campaign never picks a pending proposal up
    assert "ai-allocation-guess" not in {s.invariant_id for s in effective_invariants(declared, [], None, [v1])}
    with pytest.raises(ValidationFailedError) as unknown:
        effective_invariants(declared, [], ["ai-allocation-guess", "no-such-rule"], [v1])
    assert unknown.value.details["missing"] == ["no-such-rule"]


@pytest.mark.req("DT-07", "BD-10", "BD-16")
async def test_findings_of_an_unapproved_ai_invariant_need_oracle_review(warehouse_app: LoadedApp) -> None:
    spec = DiscoverySpec(
        project_id="p1",
        source_ref="src",
        actor_profiles=["buyer", "warehouse_operator"],
        allowed_capabilities=[DiscoveryCapability.REST_CONTRACT, DiscoveryCapability.STORE_OBSERVATION],
        strategies=["model_based", "multi_actor"],
        budget=DiscoveryBudget(max_episodes=6, max_actions=300),
        seed=7,
        invariants=["ai-allocation-guess"],
    )
    invariants = effective_invariants(
        list(warehouse_app.declared_invariants), [], spec.invariants, [_proposal(warehouse_app)]
    )
    result, _ = await run_campaign(
        warehouse_app,
        spec,
        InProcessSandbox(WarehouseReplica(warehouse_app)),
        invariants=invariants,
        campaign_id="c-dt07",
    )
    assert result.stop_reason == "completed"
    against: list[Any] = [f for f in result.findings if f.violation.invariant_id == "ai-allocation-guess"]
    assert against, "the planted over-allocation is found by the proposed rule"
    assert {f.status for f in against} == {FindingStatus.NEEDS_ORACLE_REVIEW}
    assert all(f.confidence != "strict" for f in against)
    assert not [f for f in result.findings if f.status in (FindingStatus.CANDIDATE, FindingStatus.VERIFIED_DEFECT)]
