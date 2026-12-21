# SPDX-License-Identifier: Apache-2.0
"""Binding of a reviewed test plan to the AppSpec it runs against (LAUNCH_PLAN gate, FR-19, TH-11)."""

from __future__ import annotations

import pytest
from orch_testkit import demo_oracle

from bugclone_domain.errors import PolicyDeniedError
from bugclone_domain.models.oracle import TestPlan
from bugclone_orchestrator.workflow.gates import ensure_plan_matches_app, normalized_plan

APP_HASH = "sha256:" + "a" * 64
OTHER_HASH = "sha256:" + "b" * 64


@pytest.mark.req("FR-19", "TH-11")
def test_a_hand_written_plan_keeps_the_spec_hash_its_launch_approval_was_granted_for() -> None:
    """Regression for 1f64975: a plan without a pinned AppSpec hash was rewritten with the current hash,
    which changed its spec hash, invalidated the human LAUNCH_PLAN approval and made the run wait for a
    second review of the same plan. It is now used exactly as reviewed."""
    plan = TestPlan(plan_id="plan-hand-written", case_id="case-synthetic", oracle=demo_oracle())
    reviewed = normalized_plan(plan).spec_hash()

    bound = ensure_plan_matches_app(plan, APP_HASH)

    assert bound.app_spec_hash is None
    assert normalized_plan(bound).spec_hash() == reviewed, "the approved plan hash must not change"


@pytest.mark.req("FR-19", "TH-11")
def test_a_plan_pinned_to_another_app_spec_is_refused() -> None:
    plan = TestPlan(plan_id="plan-pinned", case_id="case-synthetic", oracle=demo_oracle(), app_spec_hash=APP_HASH)
    assert ensure_plan_matches_app(plan, APP_HASH) is plan
    with pytest.raises(PolicyDeniedError):
        ensure_plan_matches_app(plan, OTHER_HASH)
