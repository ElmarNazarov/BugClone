"""Experiments (FP-15, FP-14, FT-11): repeated strict attempts of the verified plan, honest unsupported kinds."""

from __future__ import annotations

from typing import Any

import pytest
from orch_testkit import FakeRunner
from sqlalchemy import select

from bugclone_api.db.models import Experiment, ExperimentAttempt, OutboxMessage
from bugclone_domain.enums import OracleOutcome, RunStatus, Verdict
from bugclone_domain.models.platform import AttemptSummary, ExperimentResult
from bugclone_orchestrator.experiments import ExperimentExecutor, wilson_interval


class FlakyRunner(FakeRunner):
    """Executes the demo; the listed executions (1-based) behave like the fixed application."""

    def __init__(self, passing: set[int]) -> None:
        super().__init__()
        self.passing = passing

    async def execute_plan(self, runtime_id: str, plan: Any, **kwargs: Any) -> Any:
        rec = self._record(runtime_id)
        number = self.executions + 1
        original = rec.fixed
        rec.fixed = number in self.passing
        try:
            return await super().execute_plan(runtime_id, plan, **kwargs)
        finally:
            rec.fixed = original


async def _verified_case(stack: Any) -> str:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    case = await stack.case(project, source)
    plan_id, _ = await stack.submit_plan(case)
    run_id = await stack.start_run(case, plan_id=plan_id)
    await stack.drain()
    run = await stack.run(run_id)
    assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
    return case


async def _result(stack: Any, experiment_id: str) -> tuple[RunStatus, ExperimentResult | None, list[AttemptSummary]]:
    async with stack.ctx.database.session() as session:
        row = await session.get(Experiment, experiment_id, populate_existing=True)
        assert row is not None
        attempts = list(
            (
                await session.execute(
                    select(ExperimentAttempt)
                    .where(ExperimentAttempt.experiment_id == experiment_id)
                    .order_by(ExperimentAttempt.attempt)
                )
            ).scalars()
        )
        result = ExperimentResult.model_validate(row.result) if row.result else None
        summaries = [
            AttemptSummary(
                attempt=a.attempt,
                seed=a.seed,
                outcome=a.outcome,
                duration_ms=a.duration_ms,
                evidence_refs=list(a.evidence_refs or []),
                parameters=dict(a.parameters or {}),
            )
            for a in attempts
        ]
        return row.status, result, summaries


@pytest.mark.req("FP-15", "FT-11")
def test_wilson_interval_is_bounded_and_honest_about_small_samples() -> None:
    assert wilson_interval(0, 0) is None
    low, high = wilson_interval(5, 5) or (0, 0)
    assert high == 1.0 and 0.5 < low < 0.6
    low, high = wilson_interval(4, 5) or (0, 0)
    assert 0.3 < low < 0.4 and 0.9 < high < 1.0
    low, high = wilson_interval(0, 5) or (1, 1)
    assert low == 0.0 and high < 0.5


@pytest.mark.req("FP-15", "FT-11", "FR-25")
async def test_flaky_repeat_runs_strict_attempts_of_the_verified_plan(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _verified_case(stack)
        created = await stack.post(
            f"/cases/{case}/experiments",
            {"kind": "flaky_repeat", "attempts": 5, "seeds": [11, 12, 13, 14, 15], "idempotency_key": "e1"},
        )
        await stack.drain()
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.COMPLETED, result
        assert result is not None
        assert [a.attempt for a in attempts] == [1, 2, 3, 4, 5]
        assert [a.seed for a in attempts] == [11, 12, 13, 14, 15]
        assert all(a.outcome == OracleOutcome.MATCHED_FAILURE.value for a in attempts)
        assert all(a.parameters["strict_match"] for a in attempts)
        assert result.strict_verdict == Verdict.VERIFIED_REPRODUCTION.value
        assert result.match_count == 5 and result.sample_count == 5
        assert result.confidence_interval is not None and result.confidence_interval[1] == 1.0
        assert result.parameters["negative_control"] == "PASS"
        assert result.profile_fingerprint.startswith("sha256:")
        assert result.blocked_reasons == []
        out = await stack.get(f"/experiments/{created['id']}")
        assert out["status"] == "COMPLETED" and out["result"]["match_count"] == 5
        assert stack.runner.live == [], "the experiment sandbox is cleaned up"


@pytest.mark.req("FP-15", "FT-11", "T-14")
async def test_flaky_repeat_reports_the_rate_and_a_flaky_strict_verdict(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _verified_case(stack)
        flaky = FlakyRunner(passing=set())
        executor = stack.executor()
        executor.ctx = stack.with_context(runner_factory=lambda: flaky)
        created = await stack.post(
            f"/cases/{case}/experiments", {"kind": "flaky_repeat", "attempts": 5, "idempotency_key": "e2"}
        )
        flaky.passing = {2, 4}
        await stack.drain(executor)
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.COMPLETED and result is not None
        assert [a.outcome for a in attempts].count(OracleOutcome.PASS.value) == 2
        assert result.match_count == 3 and result.sample_count == 5
        assert result.strict_verdict == Verdict.FLAKY.value, result.parameters
        assert result.parameters["match_rate"] == 0.6
        low, high = result.confidence_interval or (0.0, 0.0)
        assert low < 0.6 < high


@pytest.mark.req("FP-15", "FT-11", "T-11")
async def test_infrastructure_attempts_are_excluded_from_the_rate(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _verified_case(stack)
        created = await stack.post(
            f"/cases/{case}/experiments", {"kind": "flaky_repeat", "attempts": 3, "idempotency_key": "e3"}
        )
        stack.runner.infra_failures = 3  # the first attempt exhausts its infrastructure retries
        await stack.drain()
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.COMPLETED and result is not None
        assert attempts[0].outcome == OracleOutcome.INFRA_ERROR.value
        assert result.parameters["infra_attempts"] == 1 and result.parameters["definite_samples"] == 2
        assert result.match_count == 2
        assert any("infrastructure" in r for r in result.blocked_reasons)
        assert result.strict_verdict != Verdict.VERIFIED_REPRODUCTION.value or result.match_count >= 3


@pytest.mark.req("FP-15", "FT-11", "T-22")
async def test_cancellation_stops_between_attempts_and_keeps_recorded_ones(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _verified_case(stack)
        created = await stack.post(
            f"/cases/{case}/experiments", {"kind": "flaky_repeat", "attempts": 6, "idempotency_key": "e4"}
        )
        experiments = ExperimentExecutor(stack.ctx)
        original = experiments._record

        async def record_then_cancel(experiment_id: str, summary: Any) -> bool:
            stored = await original(experiment_id, summary)
            if summary.attempt == 2:
                await stack.post(f"/experiments/{experiment_id}/cancel", {})
            return stored

        experiments._record = record_then_cancel  # type: ignore[method-assign]
        await experiments.start({"experiment_id": created["id"]})
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.CANCELLED
        assert [a.attempt for a in attempts] == [1, 2]
        assert result is not None and result.strict_verdict == Verdict.NOT_EVALUATED.value
        assert result.parameters["cancelled_after_attempts"] == 2
        assert stack.runner.live == []
        # the queued cancel message finds the experiment finished and does nothing
        await stack.drain()
        assert (await _result(stack, created["id"]))[0] == RunStatus.CANCELLED


@pytest.mark.req("FP-15", "T-19")
async def test_a_redelivered_start_resumes_without_repeating_recorded_attempts(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _verified_case(stack)
        created = await stack.post(
            f"/cases/{case}/experiments", {"kind": "flaky_repeat", "attempts": 4, "idempotency_key": "e5"}
        )
        crashing = ExperimentExecutor(stack.ctx)
        original = crashing._record

        async def crash_after_two(experiment_id: str, summary: Any) -> bool:
            stored = await original(experiment_id, summary)
            if summary.attempt == 2:
                raise RuntimeError("worker lost")
            return stored

        crashing._record = crash_after_two  # type: ignore[method-assign]
        with pytest.raises(RuntimeError):
            await crashing.start({"experiment_id": created["id"]})
        before = stack.runner.executions
        await ExperimentExecutor(stack.ctx).start({"experiment_id": created["id"]})
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.COMPLETED and result is not None
        assert [a.attempt for a in attempts] == [1, 2, 3, 4]
        assert stack.runner.executions - before == 3, "two attempts plus the negative control"
        assert result.match_count == 4 and result.strict_verdict == Verdict.VERIFIED_REPRODUCTION.value


@pytest.mark.req("FP-14", "FP-15")
@pytest.mark.parametrize(
    ("kind", "extra", "needle"),
    [
        ("fault_injection", {"fault_profile": {"service": "api", "fault": "latency"}}, "fault hook"),
        ("cross_browser", {"browsers": ["chromium", "firefox"]}, "Firefox and WebKit"),
        ("event_order", {}, "EventPlan"),
        ("differential", {}, "contract gap"),
    ],
)
async def test_unsupported_kinds_end_blocked_with_the_missing_capability(
    stack_factory: Any, kind: str, extra: dict[str, Any], needle: str
) -> None:
    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        case = await stack.case(project, source)
        created = await stack.post(
            f"/cases/{case}/experiments", {"kind": kind, "attempts": 3, "idempotency_key": kind, **extra}
        )
        await stack.drain()
        status, result, attempts = await _result(stack, created["id"])
        assert status == RunStatus.FAILED and result is not None
        assert attempts == []
        assert result.strict_verdict == Verdict.NOT_EVALUATED.value
        assert any(needle in reason for reason in result.blocked_reasons), result.blocked_reasons
        assert any(reason.startswith("remediation:") for reason in result.blocked_reasons)
        assert stack.runner.executions == 0


@pytest.mark.req("FP-15")
async def test_flaky_repeat_without_a_verified_reproduction_is_blocked(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        case = await stack.case(project, source)
        created = await stack.post(
            f"/cases/{case}/experiments", {"kind": "flaky_repeat", "attempts": 3, "idempotency_key": "nv"}
        )
        await stack.drain()
        status, result, _ = await _result(stack, created["id"])
        assert status == RunStatus.FAILED and result is not None
        assert any("no verified reproduction" in r for r in result.blocked_reasons)
        async with stack.ctx.database.session() as session:
            pending = (
                await session.execute(
                    select(OutboxMessage).where(
                        OutboxMessage.event_type == "experiment.start", OutboxMessage.status != "DONE"
                    )
                )
            ).scalars()
            assert list(pending) == []
