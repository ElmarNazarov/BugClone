# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import random

import pytest
from pydantic import ValidationError

from bugclone_dependencies.flaky import (
    AttemptContext,
    AttemptOutcome,
    FlakyLabConfig,
    default_strict_verdict,
    plan_attempts,
    run_flaky_experiment,
    wilson_interval,
)
from bugclone_domain.enums import OracleOutcome, Verdict


@pytest.mark.req("FP-15", "FT-11")
def test_wilson_interval_known_values() -> None:
    lo, hi = wilson_interval(3, 5)
    assert lo == pytest.approx(0.2307, abs=1e-3) and hi == pytest.approx(0.8824, abs=1e-3)
    lo, hi = wilson_interval(0, 10)
    assert lo == 0.0 and hi == pytest.approx(0.2775, abs=1e-3)
    lo, hi = wilson_interval(10, 10)
    assert hi == 1.0 and lo == pytest.approx(0.7225, abs=1e-3)
    assert wilson_interval(0, 0) == (0.0, 1.0)
    assert wilson_interval(5, 10, 0.99)[0] < wilson_interval(5, 10, 0.95)[0]
    with pytest.raises(ValueError):
        wilson_interval(6, 5)


@pytest.mark.req("FP-15", "FT-11")
def test_attempt_plan_is_reproducible_and_varied() -> None:
    cfg = FlakyLabConfig(attempts=6, base_seed=11, max_jitter_ms=250, vary_order=True, order_items=["a", "b", "c", "d"])
    p1, p2 = plan_attempts(cfg), plan_attempts(cfg)
    assert p1 == p2
    assert len({c.seed for c in p1}) == 6
    assert len({tuple(c.order) for c in p1}) > 1
    assert all(0 <= c.jitter_ms <= 250 for c in p1)
    assert plan_attempts(cfg.model_copy(update={"base_seed": 12})) != p1
    explicit = FlakyLabConfig(attempts=2, seeds=[5, 9])
    assert [c.seed for c in plan_attempts(explicit)] == [5, 9]
    with pytest.raises(ValidationError):
        FlakyLabConfig(attempts=3, seeds=[1])
    with pytest.raises(ValidationError):
        FlakyLabConfig(vary_order=True, order_items=["only"])


def race_attempt(threshold: float):  # type: ignore[no-untyped-def]
    """A fictional race: the defect shows when the seeded scheduler lets the writer lose."""

    async def attempt(ctx: AttemptContext) -> AttemptOutcome:
        await asyncio.sleep(0)
        lost = random.Random(ctx.seed).random() < threshold
        return AttemptOutcome(
            outcome=OracleOutcome.MATCHED_FAILURE if lost else OracleOutcome.PASS,
            evidence_refs=[f"receipt-{ctx.attempt}"],
            parameters={"writer_lost": lost},
        )

    return attempt


@pytest.mark.req("FP-15", "FT-11", "T-14")
async def test_flaky_experiment_reports_counts_interval_and_never_strict_verified() -> None:
    cfg = FlakyLabConfig(attempts=12, base_seed=3, max_jitter_ms=5, concurrency=4)
    result = await run_flaky_experiment(
        experiment_id="exp-1",
        case_id="case-1",
        attempt_fn=race_attempt(0.5),
        config=cfg,
        profile_fingerprint="sha256:profile",
        run_ids=["run-1"],
    )
    assert result.kind == "flaky_repeat" and result.sample_count == 12
    assert 0 < result.match_count < 12
    assert result.strict_verdict == Verdict.FLAKY.value
    lo, hi = result.confidence_interval or (None, None)
    assert lo is not None and hi is not None and lo < result.match_count / 12 < hi
    assert result.parameters["statistical_verdict"] == "INTERMITTENT_FAILURE"
    assert result.parameters["interval_method"] == "wilson"
    assert [a.attempt for a in result.attempts] == list(range(1, 13))
    assert all(a.evidence_refs == [f"receipt-{a.attempt}"] for a in result.attempts)
    again = await run_flaky_experiment(
        experiment_id="exp-1",
        case_id="case-1",
        attempt_fn=race_attempt(0.5),
        config=cfg,
        profile_fingerprint="sha256:profile",
    )
    assert again.match_count == result.match_count and again.profile_fingerprint == result.profile_fingerprint

    always = await run_flaky_experiment(
        experiment_id="exp-2", case_id="c", attempt_fn=race_attempt(1.1), config=cfg, profile_fingerprint="p"
    )
    # All attempts matched, but without fresh-sandbox verification + negative control it stays a CANDIDATE.
    assert always.match_count == 12 and always.strict_verdict == Verdict.CANDIDATE.value
    assert always.parameters["statistical_verdict"] == "CONSISTENT_FAILURE"


@pytest.mark.req("FP-15", "FT-11", "T-11")
async def test_infra_errors_and_crashes_are_excluded_from_samples() -> None:
    calls = 0

    async def attempt(ctx: AttemptContext) -> AttemptOutcome:
        nonlocal calls
        calls += 1
        if ctx.attempt % 3 == 0:
            raise RuntimeError("runner crashed")
        if ctx.attempt % 3 == 1:
            return AttemptOutcome(outcome=OracleOutcome.TIMEOUT)
        return AttemptOutcome(outcome=OracleOutcome.MATCHED_FAILURE)

    result = await run_flaky_experiment(
        experiment_id="e", case_id="c", attempt_fn=attempt, config=FlakyLabConfig(attempts=6), profile_fingerprint="p"
    )
    assert calls == 6
    assert result.sample_count == 2 and result.match_count == 2
    assert result.parameters["outcome_counts"] == {"INFRA_ERROR": 2, "MATCHED_FAILURE": 2, "TIMEOUT": 2}
    assert any("infrastructure errors" in r for r in result.blocked_reasons)
    assert result.strict_verdict == Verdict.CANDIDATE.value


@pytest.mark.req("FP-15", "FT-11")
async def test_stop_after_infra_errors_and_injected_strict_verifier() -> None:
    async def broken(ctx: AttemptContext) -> AttemptOutcome:
        return AttemptOutcome(outcome=OracleOutcome.INFRA_ERROR)

    result = await run_flaky_experiment(
        experiment_id="e",
        case_id="c",
        attempt_fn=broken,
        config=FlakyLabConfig(attempts=5, stop_after_infra_errors=2),
        profile_fingerprint="p",
    )
    assert result.sample_count == 0 and result.confidence_interval is None
    assert result.strict_verdict == Verdict.INCONCLUSIVE.value
    assert "no valid samples" in result.blocked_reasons
    assert any("stopped early" in r for r in result.blocked_reasons)

    def verifier(outcomes: list[AttemptOutcome]) -> Verdict:
        return (
            Verdict.VERIFIED_REPRODUCTION
            if all(o.outcome == OracleOutcome.MATCHED_FAILURE for o in outcomes)
            else Verdict.FLAKY
        )

    ok = await run_flaky_experiment(
        experiment_id="e",
        case_id="c",
        attempt_fn=race_attempt(2.0),
        config=FlakyLabConfig(attempts=3),
        profile_fingerprint="p",
        strict_verdict_fn=verifier,
    )
    assert ok.strict_verdict == Verdict.VERIFIED_REPRODUCTION.value


@pytest.mark.req("FP-15", "FT-11", "T-14")
def test_default_strict_verdict_mapping() -> None:
    def o(x: OracleOutcome) -> AttemptOutcome:
        return AttemptOutcome(outcome=x)

    assert default_strict_verdict([o(OracleOutcome.PASS)] * 3) == Verdict.NO_REPRODUCTION
    assert default_strict_verdict([o(OracleOutcome.MATCHED_FAILURE), o(OracleOutcome.PASS)]) == Verdict.FLAKY
    assert default_strict_verdict([o(OracleOutcome.MATCHED_FAILURE)] * 5) == Verdict.CANDIDATE
    assert default_strict_verdict([o(OracleOutcome.INFRA_ERROR)]) == Verdict.INCONCLUSIVE
