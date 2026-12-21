# SPDX-License-Identifier: Apache-2.0
"""Verification gate and fix verdict (FR-25, FR-26, FR-42; T-13, T-14, T-15, T-18; §20.5 acceptance)."""

from __future__ import annotations

from typing import Any

import pytest

from bugclone_domain.enums import FixVerdict, OracleOutcome, Verdict
from bugclone_domain.models.oracle import FailureSignature, OracleResult, OracleSpec, ReferenceSignature
from bugclone_oracle import (
    DefaultOracleEvaluator,
    aggregate_verification,
    explain_fix_verdict,
    fix_verdict,
    negative_control_status,
    reference_from_result,
)
from bugclone_oracle.testing import make_receipt, make_result, ui_obs

EVALUATOR = DefaultOracleEvaluator()


@pytest.fixture
def baseline(order_spec: OracleSpec, order_receipt: Any) -> ReferenceSignature:
    first = EVALUATOR.evaluate_sync(order_spec, order_receipt(run_id="baseline"), None)
    return reference_from_result(first, run_id="baseline", provenance="baseline")


def _replays(
    spec: OracleSpec, receipt: Any, reference: ReferenceSignature | None, totals: list[Any]
) -> list[OracleResult]:
    results = []
    for index, total in enumerate(totals, start=1):
        if isinstance(total, dict):
            built = receipt(run_id=f"replay-{index}", **total)
        else:
            built = receipt(run_id=f"replay-{index}", total=total)
        results.append(EVALUATOR.evaluate_sync(spec, built, reference, run_index=index))
    return results


def _control(spec: OracleSpec, receipt: Any, reference: ReferenceSignature | None, **kwargs: Any) -> OracleResult:
    fields = {"total": 80, **kwargs}
    return EVALUATOR.evaluate_sync(spec, receipt(run_id="control", **fields), reference, is_negative_control=True)


@pytest.mark.req("FR-25", "FR-26", "T-13", "G-03")
def test_t13_three_matching_replays_and_passing_control_verify(
    order_spec: OracleSpec, order_receipt: Any, baseline: ReferenceSignature
) -> None:
    replays = _replays(order_spec, order_receipt, baseline, [-80, -1, -999])
    summary = aggregate_verification(replays, _control(order_spec, order_receipt, baseline))
    assert summary.verdict == Verdict.VERIFIED_REPRODUCTION
    assert (summary.matched_replays, summary.total_replays, summary.match_rate) == (3, 3, 1.0)
    assert summary.negative_control == "PASS"
    assert summary.outcomes == [OracleOutcome.MATCHED_FAILURE] * 3


@pytest.mark.req("FR-25", "T-14")
def test_t14_two_of_three_with_timeout_is_candidate(
    order_spec: OracleSpec, order_receipt: Any, baseline: ReferenceSignature
) -> None:
    replays = _replays(order_spec, order_receipt, baseline, [-80, -80, {"infra": {"timed_out": True}}])
    summary = aggregate_verification(replays, _control(order_spec, order_receipt, baseline))
    assert summary.verdict == Verdict.CANDIDATE
    assert summary.matched_replays == 2
    assert summary.outcomes[-1] == OracleOutcome.TIMEOUT


@pytest.mark.req("FR-25", "T-14", "FT-11")
def test_t14_two_of_three_with_mismatch_is_flaky(
    order_spec: OracleSpec, order_receipt: Any, baseline: ReferenceSignature
) -> None:
    replays = _replays(order_spec, order_receipt, baseline, [-80, 80, -80])
    summary = aggregate_verification(replays, _control(order_spec, order_receipt, baseline))
    assert summary.verdict == Verdict.FLAKY
    assert summary.matched_replays == 2
    assert summary.match_rate == pytest.approx(2 / 3)

    different = _replays(
        order_spec, order_receipt, baseline, [-80, -80, {"status": 500, "body": {"error": "BOOM"}, "negatives": 0}]
    )
    assert different[-1].outcome == OracleOutcome.DIFFERENT_FAILURE
    assert aggregate_verification(different, _control(order_spec, order_receipt, baseline)).verdict == Verdict.FLAKY


@pytest.mark.req("FR-25", "FR-22", "T-15")
def test_t15_ui_symptom_without_reference_is_symptom_reproduced() -> None:
    spec = OracleSpec.model_validate(
        {
            "oracle_id": "cart-total-nan",
            "actions": [
                {
                    "kind": "ui",
                    "steps": [
                        {"action": "goto", "url": "/cart"},
                        {"action": "expect_text", "target": {"testid": "cart-total"}},
                    ],
                }
            ],
            "expected": [{"kind": "ui_text", "target": {"testid": "cart-total"}, "regex": r"^\$[0-9]+\.[0-9]{2}$"}],
            "reference_failure": {
                "category": "ui_state",
                "predicate": "cart total renders as NaN",
                "stable_markers": ["NaN"],
                "failed_check_ids": ["rule-1"],
            },
            "negative_control": {"fixture_ref": "generated:negative"},
        }
    )

    def receipt(run_id: str, text: str) -> Any:
        return make_receipt(
            run_id=run_id,
            ui=[ui_obs(0, 0, "goto"), ui_obs(0, 1, "expect_text", text=text)],
            reached_actions=1,
            total_actions=1,
        )

    replays = [EVALUATOR.evaluate_sync(spec, receipt(f"r{i}", "$NaN"), None, run_index=i) for i in (1, 2, 3)]
    assert [r.outcome for r in replays] == [OracleOutcome.MATCHED_FAILURE] * 3
    assert replays[0].observed_signature is not None
    assert replays[0].observed_signature.stable_markers == ["NaN"]
    control = EVALUATOR.evaluate_sync(spec, receipt("c", "$12.00"), None, is_negative_control=True)
    assert control.outcome == OracleOutcome.PASS
    summary = aggregate_verification(replays, control, has_reference=False)
    assert summary.verdict == Verdict.SYMPTOM_REPRODUCED
    assert any("only the symptom" in r for r in summary.reasons)
    # even claiming a reference exists does not help: the results were not compared with one
    assert aggregate_verification(replays, control, has_reference=True).verdict == Verdict.SYMPTOM_REPRODUCED


@pytest.mark.req("FR-25", "FR-22")
def test_symptom_only_oracle_is_capped(
    order_spec: OracleSpec, order_receipt: Any, baseline: ReferenceSignature
) -> None:
    replays = _replays(order_spec, order_receipt, baseline, [-80, -80, -80])
    control = _control(order_spec, order_receipt, baseline)
    assert aggregate_verification(replays, control, symptom_only=True).verdict == Verdict.SYMPTOM_REPRODUCED


@pytest.mark.req("FR-25", "FR-26", "T-13")
def test_negative_control_gates_verification(
    order_spec: OracleSpec, order_receipt: Any, baseline: ReferenceSignature
) -> None:
    replays = _replays(order_spec, order_receipt, baseline, [-80, -80, -80])
    failing_control = _control(order_spec, order_receipt, baseline, total=-80)
    assert failing_control.outcome == OracleOutcome.MATCHED_FAILURE
    summary = aggregate_verification(replays, failing_control)
    assert summary.verdict == Verdict.CANDIDATE
    assert summary.negative_control == "FAIL"

    timed_out = _control(order_spec, order_receipt, baseline, infra={"timed_out": True})
    summary = aggregate_verification(replays, timed_out)
    assert (summary.verdict, summary.negative_control) == (Verdict.CANDIDATE, "NOT_RUN")

    summary = aggregate_verification(replays, None)
    assert (summary.verdict, summary.negative_control) == (Verdict.CANDIDATE, "NOT_RUN")

    inconclusive = _control(order_spec, order_receipt, baseline, health=503)
    assert negative_control_status(inconclusive)[0] == "FAIL"
    assert aggregate_verification(replays, inconclusive).verdict == Verdict.CANDIDATE


@pytest.mark.req("FR-21", "FR-22", "FR-25", "FR-26", "T-13", "T-14")
def test_acceptance_20_5(
    order_spec_data: dict[str, Any], order_spec: OracleSpec, order_receipt: Any, baseline: ReferenceSignature
) -> None:
    """Acceptance of the Failure Oracle feature example (technical specification §20.5)."""
    control = _control(order_spec, order_receipt, baseline)
    # 3 matches + passing control -> VERIFIED
    three = _replays(order_spec, order_receipt, baseline, [-80, -80, -80])
    assert aggregate_verification(three, control).verdict == Verdict.VERIFIED_REPRODUCTION
    # 2 matches + 1 timeout -> not VERIFIED
    two = _replays(order_spec, order_receipt, baseline, [-80, -80, {"infra": {"timed_out": True}}])
    assert aggregate_verification(two, control).verdict != Verdict.VERIFIED_REPRODUCTION
    # the untrusted receipt cannot relabel the operation: identity comes from the approved spec
    relabeled = _replays(order_spec, order_receipt, baseline, [{"operation_id": "createOrderV2", "total": -80}] * 3)
    assert {r.outcome for r in relabeled} == {OracleOutcome.MATCHED_FAILURE}
    # wrong endpoint -> not VERIFIED
    order_spec_data["requests"]["create_order"]["operation_id"] = "createOrderV2"
    moved = OracleSpec.model_validate(order_spec_data)
    moved_results = [
        EVALUATOR.evaluate_sync(moved, order_receipt(run_id=f"m{i}"), baseline, run_index=i) for i in (1, 2, 3)
    ]
    assert {r.outcome for r in moved_results} == {OracleOutcome.DIFFERENT_FAILURE}
    assert aggregate_verification(moved_results, control).verdict == Verdict.NO_REPRODUCTION
    # non-matching fingerprint -> not VERIFIED
    forged = baseline.signature.model_copy(update={"stable_markers": ["OverflowError"]})
    other_reference = ReferenceSignature(
        signature=forged,
        signature_id=forged.signature_id(),
        provenance="declared",
        recorded_at=baseline.recorded_at,
    )
    mismatched = _replays(order_spec, order_receipt, other_reference, [-80, -80, -80])
    assert {r.outcome for r in mismatched} == {OracleOutcome.DIFFERENT_FAILURE}
    assert aggregate_verification(mismatched, control).verdict != Verdict.VERIFIED_REPRODUCTION


@pytest.mark.req("FR-25", "T-11")
def test_infrastructure_outcomes_are_never_counted() -> None:
    results = [make_result(OracleOutcome.TIMEOUT, run_index=i) for i in (1, 2, 3)]
    summary = aggregate_verification(results, make_result(OracleOutcome.PASS, is_negative_control=True))
    assert summary.verdict == Verdict.NOT_EVALUATED
    assert summary.matched_replays == 0
    mixed = [make_result(OracleOutcome.INFRA_ERROR, run_index=1), make_result(OracleOutcome.INCONCLUSIVE, run_index=2)]
    assert aggregate_verification(mixed, None).verdict == Verdict.INCONCLUSIVE


@pytest.mark.req("FR-25")
def test_matches_must_be_strict_independent_and_consistent() -> None:
    sig = FailureSignature(kind="invariant_violation", operation_id="op", failed_check_ids=["rule-1"])
    ok = dict(signature=sig, reference_signature_id="sha256:ref")
    control = make_result(OracleOutcome.PASS, is_negative_control=True)
    strict = [make_result(OracleOutcome.MATCHED_FAILURE, run_index=i, **ok) for i in (1, 2, 3)]
    assert aggregate_verification(strict, control).verdict == Verdict.VERIFIED_REPRODUCTION

    duplicated = [strict[0], strict[0], strict[0]]
    summary = aggregate_verification(duplicated, control)
    assert (summary.verdict, summary.total_replays) == (Verdict.CANDIDATE, 1)

    no_pre = [
        make_result(OracleOutcome.MATCHED_FAILURE, run_index=i, preconditions_pass=False, **ok) for i in (1, 2, 3)
    ]
    assert aggregate_verification(no_pre, control).verdict == Verdict.INCONCLUSIVE

    other_sig = FailureSignature(kind="invariant_violation", operation_id="op", failed_check_ids=["rule-2"])
    split = [
        *strict[:2],
        make_result(
            OracleOutcome.MATCHED_FAILURE, run_index=3, signature=other_sig, reference_signature_id="sha256:ref"
        ),
    ]
    assert aggregate_verification(split, control).verdict == Verdict.FLAKY

    controls_as_replays = [make_result(OracleOutcome.PASS, run_index=4, is_negative_control=True), *strict]
    assert aggregate_verification(controls_as_replays, control).total_replays == 3

    lowered = aggregate_verification(strict[:2], control, required=1)
    assert lowered.verdict == Verdict.CANDIDATE
    assert any("minimum of 3" in r for r in lowered.reasons)
    assert aggregate_verification(strict, control, required=1).verdict == Verdict.VERIFIED_REPRODUCTION
    four = [*strict, make_result(OracleOutcome.MATCHED_FAILURE, run_index=4, **ok)]
    assert aggregate_verification(strict, control, required=4).verdict == Verdict.CANDIDATE
    assert aggregate_verification(four, control, required=4).verdict == Verdict.VERIFIED_REPRODUCTION
    assert aggregate_verification([], control).verdict == Verdict.NOT_EVALUATED


@pytest.mark.req("FR-25")
def test_no_reproduction_when_every_replay_passes() -> None:
    passes = [make_result(OracleOutcome.PASS, run_index=i) for i in (1, 2, 3)]
    summary = aggregate_verification(passes, make_result(OracleOutcome.PASS, is_negative_control=True))
    assert summary.verdict == Verdict.NO_REPRODUCTION


# ------------------------------------------------------------------------------------------ fix verdict
@pytest.mark.req("FR-42", "T-18", "FT-12")
def test_t18_known_good_patch_is_verified_on_patch(
    order_spec: OracleSpec, order_receipt: Any, baseline: ReferenceSignature
) -> None:
    on_patch = _replays(order_spec, order_receipt, baseline, [80, 80, 80])
    patch_control = _control(order_spec, order_receipt, baseline)
    baseline_rerun = EVALUATOR.evaluate_sync(order_spec, order_receipt(run_id="old"), baseline)
    still_fails = baseline_rerun.outcome == OracleOutcome.MATCHED_FAILURE
    assert fix_verdict(on_patch, patch_control, still_fails) == FixVerdict.VERIFIED_ON_PATCH


@pytest.mark.req("FR-42", "T-18", "FT-12")
def test_fix_verdict_rules(order_spec: OracleSpec, order_receipt: Any, baseline: ReferenceSignature) -> None:
    passing = _replays(order_spec, order_receipt, baseline, [80, 80, 80])
    control = _control(order_spec, order_receipt, baseline)
    assert fix_verdict([], control, True) == FixVerdict.NOT_TESTED
    # irrelevant patch: the bug persists
    still = _replays(order_spec, order_receipt, baseline, [-80, 80, 80])
    verdict, reasons = explain_fix_verdict(still, control, True)
    assert verdict == FixVerdict.REGRESSION_FOUND and "still fail" in reasons[0]
    # the patch breaks the negative control
    broken_control = _control(order_spec, order_receipt, baseline, status=500, body={"error": "X"}, negatives=0)
    assert fix_verdict(passing, broken_control, True) == FixVerdict.REGRESSION_FOUND
    # baseline not re-checked / no longer failing / control missing / timeouts -> INCONCLUSIVE
    assert fix_verdict(passing, control, None) == FixVerdict.INCONCLUSIVE
    assert fix_verdict(passing, control, False) == FixVerdict.INCONCLUSIVE
    assert fix_verdict(passing, None, True) == FixVerdict.INCONCLUSIVE
    timeouts = _replays(order_spec, order_receipt, baseline, [80, {"infra": {"timed_out": True}}])
    assert fix_verdict(timeouts, control, True) == FixVerdict.INCONCLUSIVE
