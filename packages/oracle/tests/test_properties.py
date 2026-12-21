# SPDX-License-Identifier: Apache-2.0
"""Property tests of the verification invariants (FR-22, FR-25, FR-26, NFR-22; T-11, T-13, T-14)."""

from __future__ import annotations

import copy
import uuid
from datetime import UTC
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from bugclone_domain.enums import OracleOutcome, Verdict
from bugclone_domain.models.oracle import AssertionResult, FailureSignature, OracleResult, OracleSpec
from bugclone_oracle import INFRA_OUTCOMES, DefaultOracleEvaluator, aggregate_verification, derive_signature
from bugclone_oracle.testing import http_obs, make_receipt, make_result, sql_obs

from .conftest import ORDER_SPEC

EVALUATOR = DefaultOracleEvaluator()
SPEC = OracleSpec.model_validate(copy.deepcopy(ORDER_SPEC))
SIGNATURES = [
    FailureSignature(kind="invariant_violation", operation_id="createOrder", failed_check_ids=["rule-2"]),
    FailureSignature(kind="http_error", operation_id="createOrder", failed_check_ids=["rule-1"], http_status=500),
]
INFRA = sorted(INFRA_OUTCOMES, key=lambda o: o.value)

results_strategy = st.builds(
    lambda outcome, sig, pre, infra_ok, ref: make_result(
        outcome,
        signature=sig,
        preconditions_pass=pre,
        infrastructure_ok=infra_ok,
        reference_signature_id=ref,
    ),
    st.sampled_from(list(OracleOutcome)),
    st.sampled_from([None, *SIGNATURES]),
    st.booleans(),
    st.one_of(st.none(), st.booleans()),
    st.sampled_from([None, "sha256:ref"]),
)


def _indexed(results: list[OracleResult]) -> list[OracleResult]:
    return [r.model_copy(update={"run_id": f"run-{i}", "run_index": i}) for i, r in enumerate(results, start=1)]


@pytest.mark.req("FR-25", "NFR-22", "T-11")
@settings(max_examples=300, deadline=None)
@given(
    infra=st.sampled_from(
        [
            {"timed_out": True},
            {"cancelled": True},
            {"policy_denied": True},
            {"runner_ok": False},
            {"target_healthy": False},
            {"errors": ["oom"]},
        ]
    ),
    total=st.integers(min_value=-10_000, max_value=10_000),
    status=st.sampled_from([200, 201, 400, 500, 503]),
)
def test_infrastructure_failures_never_match(infra: dict[str, Any], total: int, status: int) -> None:
    receipt = make_receipt(
        http=[
            http_obs("health", 200, {}, phase="setup"),
            http_obs("create_order", status, {"total": total}, operation_id="createOrder"),
        ],
        sql=[sql_obs("negative_orders", [{"n": 1 if total < 0 else 0}])],
        infra=infra,
        reached_actions=1,
        total_actions=1,
    )
    result = EVALUATOR.evaluate_sync(SPEC, receipt, None)
    assert result.outcome in INFRA_OUTCOMES
    assert result.outcome != OracleOutcome.MATCHED_FAILURE
    assert not result.infrastructure_ok
    assert result.observed_signature is None


@pytest.mark.req("FR-25", "T-11", "T-14")
@settings(max_examples=300, deadline=None)
@given(
    outcomes=st.lists(st.sampled_from(INFRA), min_size=1, max_size=6),
    signature=st.sampled_from(SIGNATURES),
    matched=st.integers(min_value=0, max_value=5),
)
def test_infra_outcomes_are_never_counted_as_matches(
    outcomes: list[OracleOutcome], signature: FailureSignature, matched: int
) -> None:
    infra = [make_result(o, signature=signature, reference_signature_id="sha256:ref") for o in outcomes]
    good = [
        make_result(OracleOutcome.MATCHED_FAILURE, signature=signature, reference_signature_id="sha256:ref")
        for _ in range(matched)
    ]
    control = make_result(OracleOutcome.PASS, is_negative_control=True)
    summary = aggregate_verification(_indexed([*infra, *good]), control)
    assert summary.matched_replays == matched
    assert summary.verdict != Verdict.VERIFIED_REPRODUCTION


@pytest.mark.req("FR-25", "FR-26", "T-13")
@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(
    replays=st.lists(results_strategy, max_size=6),
    control_outcome=st.sampled_from([o for o in OracleOutcome if o != OracleOutcome.PASS]),
    has_reference=st.booleans(),
)
def test_any_negative_control_failure_blocks_verified(
    replays: list[OracleResult], control_outcome: OracleOutcome, has_reference: bool
) -> None:
    control = make_result(control_outcome, is_negative_control=True)
    summary = aggregate_verification(_indexed(replays), control, has_reference=has_reference)
    assert summary.verdict != Verdict.VERIFIED_REPRODUCTION
    unclean = make_result(OracleOutcome.PASS, is_negative_control=True, preconditions_pass=False)
    assert aggregate_verification(_indexed(replays), unclean).verdict != Verdict.VERIFIED_REPRODUCTION


@pytest.mark.req("FR-25", "FR-26", "T-13")
@settings(max_examples=400, deadline=None)
@given(
    replays=st.lists(results_strategy, max_size=6),
    control=st.one_of(st.none(), results_strategy.map(lambda r: r.model_copy(update={"is_negative_control": True}))),
    has_reference=st.booleans(),
    symptom_only=st.booleans(),
    required=st.integers(min_value=3, max_value=5),
)
def test_verified_requires_every_gate(
    replays: list[OracleResult],
    control: OracleResult | None,
    has_reference: bool,
    symptom_only: bool,
    required: int,
) -> None:
    indexed = _indexed(replays)
    summary = aggregate_verification(
        indexed, control, required=required, has_reference=has_reference, symptom_only=symptom_only
    )
    if summary.verdict == Verdict.VERIFIED_REPRODUCTION:
        assert has_reference and not symptom_only
        assert summary.negative_control == "PASS"
        assert summary.matched_replays == summary.total_replays >= required
        for r in indexed:
            assert r.outcome == OracleOutcome.MATCHED_FAILURE
            assert r.preconditions_pass and r.infrastructure_ok
            assert r.observed_signature is not None and r.reference_signature_id is not None
        assert len({r.observed_signature.signature_id() for r in indexed if r.observed_signature}) == 1
    assert summary.matched_replays <= summary.total_replays


@pytest.mark.req("FR-25")
@settings(max_examples=200, deadline=None)
@given(replays=st.lists(results_strategy, max_size=6), data=st.data())
def test_verdict_does_not_depend_on_result_order(replays: list[OracleResult], data: st.DataObject) -> None:
    indexed = _indexed(replays)
    shuffled = data.draw(st.permutations(indexed))
    control = make_result(OracleOutcome.PASS, is_negative_control=True)
    a, b = aggregate_verification(indexed, control), aggregate_verification(list(shuffled), control)
    assert (a.verdict, a.matched_replays, a.total_replays) == (b.verdict, b.matched_replays, b.total_replays)


@pytest.mark.req("FR-22")
@settings(max_examples=150, deadline=None)
@given(
    total=st.integers(min_value=-10_000, max_value=-1),
    order_id=st.uuids(version=4),
    created=st.datetimes(timezones=st.just(UTC)),
    failed=st.permutations(["rule-2", "rule-3"]),
    extra=st.dictionaries(st.sampled_from(["note", "trace_id"]), st.text(max_size=10), max_size=2),
)
def test_signature_is_deterministic_under_volatile_data(
    total: int, order_id: uuid.UUID, created: Any, failed: list[str], extra: dict[str, str]
) -> None:
    body = {"id": str(order_id), "total": total, "created_at": created.isoformat(), **extra}
    receipt = make_receipt(
        http=[
            http_obs("health", 200, {}, phase="setup"),
            http_obs("create_order", 201, body, operation_id="createOrder"),
        ],
        sql=[sql_obs("negative_orders", [{"n": 1}])],
        reached_actions=1,
        total_actions=1,
    )
    assertions = [AssertionResult(id=i, phase="expected", passed=False) for i in failed]
    signature = derive_signature(SPEC, receipt, assertions)
    reference = derive_signature(
        SPEC,
        make_receipt(
            http=[http_obs("create_order", 201, {"total": -1}, operation_id="createOrder")],
            sql=[sql_obs("negative_orders", [{"n": 3}])],
        ),
        [
            AssertionResult(id="rule-2", phase="expected", passed=False),
            AssertionResult(id="rule-3", phase="expected", passed=False),
        ],
    )
    assert signature.signature_id() == reference.signature_id()
    assert EVALUATOR.evaluate_sync(SPEC, receipt, None).outcome == OracleOutcome.MATCHED_FAILURE
