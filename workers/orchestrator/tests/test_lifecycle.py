# SPDX-License-Identifier: Apache-2.0
"""Run lifecycle: approval waits, cancellation, budgets, retries and crash recovery (Master §7.2, T-19)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from orch_testkit import FakeEngine, FakeRunner
from sqlalchemy import func, select, update

from bugclone_api.db.models import Activity, Approval, OracleRun, Run, RunEvent, UsageCounter
from bugclone_domain.enums import ActivityState, ApprovalType, OracleOutcome, RunEventType, RunStatus, Verdict
from bugclone_domain.models.common import utcnow
from bugclone_orchestrator.workflow.driver import drive_run


async def _case(stack: Any, **extra: Any) -> str:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    return str(await stack.case(project, source, **extra))


async def _oracle_keys(stack: Any, run_id: str) -> list[tuple[str, int]]:
    async with stack.ctx.database.session() as session:
        rows = (
            await session.execute(select(OracleRun.logical_key, OracleRun.replay_idx).where(OracleRun.run_id == run_id))
        ).all()
    return [(str(k), int(i)) for k, i in rows]


@pytest.mark.req("FR-17", "FR-18", "T-07")
async def test_run_waits_for_plan_approval_and_resumes_after_human_decision(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _case(stack)
        plan_id, approval_id = await stack.submit_plan(case, approve=False)
        run_id = await stack.start_run(case, plan_id=plan_id)
        await stack.drain()
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.WAITING_APPROVAL.value, await stack.explain(run_id)
        assert run["pending_approval_id"] == approval_id
        assert stack.runner.provisioned == [], "nothing runs before the launch plan is approved"

        await stack.approve(approval_id)
        await stack.drain()
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value


@pytest.mark.req("FR-17", "T-07")
async def test_rejected_plan_ends_the_run_as_policy_denied(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        case = await _case(stack)
        plan_id, approval_id = await stack.submit_plan(case, approve=False)
        run_id = await stack.start_run(case, plan_id=plan_id)
        await stack.drain()
        await stack.approve(approval_id, decision="reject")
        await stack.drain()
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.POLICY_DENIED.value, await stack.explain(run_id)
        assert stack.runner.provisioned == []


@pytest.mark.req("FR-17", "FR-19", "T-07")
async def test_offline_build_failure_asks_for_dependency_egress_then_resumes(stack_factory: Any) -> None:
    runner = FakeRunner(needs_egress=True)
    async with stack_factory(runner=runner) as stack:
        case = await _case(stack)
        plan_id, _ = await stack.submit_plan(case)
        run_id = await stack.start_run(case, plan_id=plan_id)
        await stack.drain()
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.WAITING_APPROVAL.value, await stack.explain(run_id)
        assert runner.offline_build_failures == 1
        async with stack.ctx.database.session() as session:
            approval = await session.get(Approval, run["pending_approval_id"])
            assert approval is not None
            assert approval.approval_type == ApprovalType.ENABLE_DEPENDENCY_EGRESS

        await stack.approve(run["pending_approval_id"])
        await stack.drain()
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        assert all(rec.manifest.build_egress_allowed for rec in runner.records.values())


@pytest.mark.req("FR-13", "TH-02")
async def test_an_approved_build_egress_is_reused_by_other_cases_of_the_same_app(stack_factory: Any) -> None:
    """INTERFACES 3: one approved ENABLE_DEPENDENCY_EGRESS per AppSpec hash and project; a second case
    of the same source builds with it instead of failing offline and asking again."""
    from sqlalchemy import func, select

    runner = FakeRunner(needs_egress=True)
    async with stack_factory(runner=runner) as stack:
        first = await _case(stack)
        plan_id, _ = await stack.submit_plan(first)
        run_id = await stack.start_run(first, plan_id=plan_id)
        await stack.drain()
        await stack.approve((await stack.run(run_id))["pending_approval_id"])
        await stack.drain()
        assert (await stack.run(run_id))["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert runner.offline_build_failures == 1

        project = (await stack.get(f"/cases/{first}"))["project_id"]
        case_row = await stack.get(f"/cases/{first}")
        second = await stack.case(project, case_row["source_id"])
        plan_id, _ = await stack.submit_plan(second)
        other = await stack.start_run(second, plan_id=plan_id)
        await stack.drain()
        run = await stack.run(other)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(other)
        assert runner.offline_build_failures == 1, "no second offline attempt and no second request"
        async with stack.ctx.database.session() as session:
            count = (
                await session.execute(
                    select(func.count())
                    .select_from(Approval)
                    .where(Approval.approval_type == ApprovalType.ENABLE_DEPENDENCY_EGRESS)
                )
            ).scalar_one()
        assert count == 1


@pytest.mark.req("FR-27", "T-15", "G-07")
async def test_cancel_before_claim_and_during_a_run(stack_factory: Any) -> None:
    class CancellingRunner(FakeRunner):
        stack: Any = None
        cancel_run: str | None = None

        async def execute_plan(self, runtime_id: str, plan: Any, **kwargs: Any) -> Any:
            if self.cancel_run is not None and self.executions == 3:
                await self.stack.post(f"/runs/{self.cancel_run}/cancel", {})
            return await super().execute_plan(runtime_id, plan, **kwargs)

    runner = CancellingRunner()
    async with stack_factory(runner=runner) as stack:
        runner.stack = stack
        case = await _case(stack)
        plan_id, _ = await stack.submit_plan(case)

        queued = await stack.start_run(case, plan_id=plan_id)
        await stack.post(f"/runs/{queued}/cancel", {})
        await stack.drain()
        assert (await stack.run(queued))["status"] == RunStatus.CANCELLED.value
        assert runner.provisioned == []

        running = await stack.start_run(case, plan_id=plan_id)
        runner.cancel_run = running
        await stack.drain()
        run = await stack.run(running)
        assert run["status"] == RunStatus.CANCELLED.value, await stack.explain(running)
        assert runner.provisioned and not runner.live, "sandboxes are cleaned on cancellation"


@pytest.mark.req("NFR-07", "T-16")
async def test_exhausted_candidate_budget_ends_the_run_as_budget_exhausted(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        budgets = {"wall_seconds": 600, "max_candidates": 0, "max_llm_calls": 0, "max_tokens": 0}
        case = await _case(stack, budgets=budgets)
        plan_id, _ = await stack.submit_plan(case)
        run_id = await stack.start_run(case, plan_id=plan_id)
        await stack.drain()
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.BUDGET_EXHAUSTED.value, await stack.explain(run_id)
        assert stack.runner.executions == 0
        assert not stack.runner.live


@pytest.mark.req("NFR-07", "FR-24", "T-16")
async def test_budget_hit_while_reducing_keeps_the_best_verified_dataset(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        budgets = {"wall_seconds": 600, "max_candidates": 2, "max_llm_calls": 0, "max_tokens": 0}
        case = await _case(stack, budgets=budgets)
        plan_id, _ = await stack.submit_plan(case)
        run_id = await stack.start_run(case, plan_id=plan_id)
        await stack.drain()
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        dataset = await stack.get(f"/runs/{run_id}/datasets")
        assert dataset["report"]["status"] == "budget_exhausted"
        assert dataset["report"]["coverage"]["one_minimal"] is False
        async with stack.ctx.database.session() as session:
            usage = (
                await session.execute(
                    select(UsageCounter.used).where(UsageCounter.run_id == run_id, UsageCounter.metric == "candidates")
                )
            ).scalar_one()
        assert usage == 2


@pytest.mark.req("FR-23", "T-12")
async def test_transient_infrastructure_failure_is_retried_not_judged(stack_factory: Any) -> None:
    runner = FakeRunner(infra_failures=1)
    async with stack_factory(runner=runner) as stack:
        case = await _case(stack)
        plan_id, _ = await stack.submit_plan(case)
        run_id = await stack.start_run(case, plan_id=plan_id)
        await stack.drain()
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        async with stack.ctx.database.session() as session:
            outcomes = (await session.execute(select(OracleRun.outcome).where(OracleRun.run_id == run_id))).scalars()
            assert OracleOutcome.MATCHED_FAILURE in set(outcomes)


@pytest.mark.req("FR-23", "FR-24", "T-11", "T-12")
async def test_a_candidate_that_stays_infrastructure_is_kept_and_the_reduction_moves_on(stack_factory: Any) -> None:
    class EmptyDatasetBreaksTarget(FakeRunner):
        """The target cannot serve the oracle for one reduction candidate (as when a candidate removes
        the synthetic accounts the token issue needs): an infrastructure outcome, every time."""

        seen: list[str]
        broken: str | None = None
        empty_hits: int = 0

        async def execute_plan(self, runtime_id: str, plan: Any, **kwargs: Any) -> Any:
            digest = kwargs.get("candidate_hash")
            if not hasattr(self, "seen"):
                self.seen = []
            if digest and digest not in self.seen:
                self.seen.append(digest)
                if len(self.seen) == 3:  # baseline, closure, then the first reduction candidate
                    self.broken = digest
            if digest is not None and digest == self.broken and self.empty_hits < 3:
                # every attempt of the reduction (1 + infra_retries) fails; the target recovers afterwards
                self.empty_hits += 1
                self.infra_failures = 1
            return await super().execute_plan(runtime_id, plan, **kwargs)

    class RetryingEngine(FakeEngine):
        """Like the Rust reducer: an ``infra`` outcome proposes the same candidate again (until the
        evaluation budget is spent)."""

        previous: Any = None
        repeats: int = 0

        async def reduce_next(self, request: Any) -> Any:
            if request.last_result is not None and request.last_result.outcome == "infra" and self.previous:
                self.repeats += 1
                if self.repeats >= request.max_evaluations:
                    return self.previous.model_copy(
                        update={"candidate": None, "done": True, "status": "budget_exhausted"}
                    )
                return self.previous
            self.previous = await super().reduce_next(request)
            return self.previous

    runner = EmptyDatasetBreaksTarget()
    engine = RetryingEngine()
    async with stack_factory(runner=runner, engine=engine) as stack:
        case = await _case(stack)
        plan_id, _ = await stack.submit_plan(case)
        run_id = await stack.start_run(case, plan_id=plan_id)
        await stack.drain()
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
        datasets = await stack.get(f"/runs/{run_id}/datasets")
        report = datasets["report"]
        assert runner.empty_hits == 3, "the broken candidate was retried, then left alone"
        assert report["iterations"] < 10, report
        assert report["status"] == "one_minimal", report
        assert 0 < report["final_rows"] < report["baseline_rows"], report
        assert any("kept, not removed" in item for item in report["limitations"]), report["limitations"]
        assert engine.repeats == 0, "the unresolvable candidate is never proposed again"


@pytest.mark.req("FR-23", "FR-39", "T-12", "T-19")
async def test_a_baseline_retried_after_infrastructure_failures_records_new_attempts(stack_factory: Any) -> None:
    """Regression (BugCloneBench, 7 of 22 cases): the baseline hit ``1 + infra_retries`` infrastructure
    outcomes, the run went RETRYING, and the retried workflow recorded ``#infra1`` again with another
    duration; the API refused it as an idempotency conflict and the run ended FAILED/NOT_EVALUATED.
    Every physical attempt now has its own logical key, so the retry continues to a verdict."""

    class SlowlyRecoveringRunner(FakeRunner):
        async def execute_plan(self, runtime_id: str, plan: Any, **kwargs: Any) -> Any:
            receipt = await super().execute_plan(runtime_id, plan, **kwargs)
            if not receipt.infra.runner_ok:
                # every failed attempt takes a different time, as on a real host
                finished = receipt.started_at + timedelta(milliseconds=25 * self.executions)
                receipt = receipt.model_copy(update={"finished_at": finished})
            return receipt

    runner = SlowlyRecoveringRunner(infra_failures=5)  # one claim fails 3 attempts, the retry fails twice more
    async with stack_factory(runner=runner) as stack:
        case = await _case(stack)
        plan_id, _ = await stack.submit_plan(case)
        run_id = await stack.start_run(case, plan_id=plan_id)
        await stack.drain()
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        keys = [key for key, _ in await _oracle_keys(stack, run_id)]
        infra = sorted(key for key in keys if "#infra" in key)
        assert len(infra) == 5 and len(set(infra)) == 5, infra
        assert {key.rpartition("#")[2] for key in infra} == {f"infra{n}" for n in range(1, 6)}
        async with stack.ctx.database.session() as session:
            outcomes = (
                await session.execute(
                    select(OracleRun.outcome).where(OracleRun.run_id == run_id, OracleRun.logical_key.in_(infra))
                )
            ).scalars()
            assert set(outcomes) <= {OracleOutcome.INFRA_ERROR, OracleOutcome.TIMEOUT}
            states = (
                await session.execute(
                    select(RunEvent.state).where(
                        RunEvent.run_id == run_id, RunEvent.event_type == RunEventType.STATUS_CHANGED
                    )
                )
            ).scalars()
            assert RunStatus.RETRYING in set(states), "the baseline was retried by a new claim"


class SimulatedCrash(BaseException):
    """Stands in for the worker process dying (not an ``Exception``: nothing may handle it)."""


@pytest.mark.req("FR-39", "T-19")
async def test_crashed_worker_run_is_resumed_without_repeating_completed_activities(stack_factory: Any) -> None:
    class CrashingRunner(FakeRunner):
        crash_at: int | None = None
        calls: int = 0

        async def execute_plan(self, runtime_id: str, plan: Any, **kwargs: Any) -> Any:
            self.calls += 1
            if self.crash_at is not None and self.calls == self.crash_at:
                raise SimulatedCrash
            return await super().execute_plan(runtime_id, plan, **kwargs)

    baseline_runner = CrashingRunner()
    async with stack_factory(runner=baseline_runner) as stack:
        case = await _case(stack)
        plan_id, _ = await stack.submit_plan(case)
        run_id = await stack.start_run(case, plan_id=plan_id)
        await stack.drain()
        assert (await stack.run(run_id))["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        uninterrupted = baseline_runner.executions

    runner = CrashingRunner()
    runner.crash_at = 4
    async with stack_factory(runner=runner) as stack:
        case = await _case(stack)
        plan_id, _ = await stack.submit_plan(case)
        run_id = await stack.start_run(case, plan_id=plan_id)
        executor = stack.executor()
        await executor.start()
        claim = await executor.claim_run()
        assert claim is not None
        with pytest.raises(SimulatedCrash):
            await drive_run(stack.ctx, *claim)
        before = await _oracle_keys(stack, run_id)
        assert before, "some evaluations completed before the crash"
        async with stack.ctx.database.transaction() as session:
            run = await session.get(Run, run_id)
            assert run is not None and run.status not in (RunStatus.COMPLETED, RunStatus.FAILED)
            # the lease of the dead worker runs out
            await session.execute(
                update(Run).where(Run.id == run_id).values(lease_until=utcnow() - timedelta(seconds=1))
            )
            await session.execute(
                update(Activity)
                .where(Activity.run_id == run_id, Activity.lease_until.is_not(None))
                .values(lease_until=utcnow() - timedelta(seconds=1))
            )
        runner.crash_at = None
        await stack.drain()
        run_out = await stack.run(run_id)
        assert run_out["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert run_out["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        after = await _oracle_keys(stack, run_id)
        assert len(after) == len(set(after)), "no oracle run was recorded twice"
        assert set(before) <= set(after)
        # completed evaluations were not executed again: only the interrupted one is repeated
        assert runner.executions == uninterrupted, (runner.executions, uninterrupted)
        async with stack.ctx.database.session() as session:
            duplicates = (
                await session.execute(
                    select(Activity.logical_key, func.count())
                    .where(Activity.run_id == run_id, Activity.state == ActivityState.SUCCEEDED)
                    .group_by(Activity.logical_key)
                    .having(func.count() > 1)
                )
            ).all()
        assert duplicates == []
        assert not runner.live


@pytest.mark.req("NFR-07", "FR-39", "T-16", "T-19")
async def test_a_resumed_run_is_charged_once_per_candidate_evaluation(stack_factory: Any) -> None:
    """Regression for 87abd48: candidate budget reservations were plain calls, so a crashed worker's run,
    resumed by another claim, charged the run budget again for every evaluation it had already paid for.
    Reservations are now activities keyed by the evaluation: the resumed run uses exactly the budget of an
    uninterrupted one."""

    class CrashingRunner(FakeRunner):
        crash_at: int | None = None
        calls: int = 0

        async def execute_plan(self, runtime_id: str, plan: Any, **kwargs: Any) -> Any:
            self.calls += 1
            if self.crash_at is not None and self.calls == self.crash_at:
                raise SimulatedCrash
            return await super().execute_plan(runtime_id, plan, **kwargs)

    async def candidates_used(stack: Any, run_id: str) -> int:
        async with stack.ctx.database.session() as session:
            used = (
                await session.execute(
                    select(UsageCounter.used).where(UsageCounter.run_id == run_id, UsageCounter.metric == "candidates")
                )
            ).scalar_one()
        return int(used)

    async with stack_factory(runner=CrashingRunner()) as stack:
        case = await _case(stack)
        plan_id, _ = await stack.submit_plan(case)
        run_id = await stack.start_run(case, plan_id=plan_id)
        await stack.drain()
        assert (await stack.run(run_id))["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        uninterrupted = await candidates_used(stack, run_id)
    assert uninterrupted > 2, "the run reserves several candidate evaluations"

    runner = CrashingRunner()
    runner.crash_at = 5  # after the baseline, the closure and some reduction candidates were paid for
    async with stack_factory(runner=runner) as stack:
        case = await _case(stack)
        plan_id, _ = await stack.submit_plan(case)
        run_id = await stack.start_run(case, plan_id=plan_id)
        executor = stack.executor()
        await executor.start()
        claim = await executor.claim_run()
        assert claim is not None
        with pytest.raises(SimulatedCrash):
            await drive_run(stack.ctx, *claim)
        charged_before_crash = await candidates_used(stack, run_id)
        assert charged_before_crash > 1
        async with stack.ctx.database.transaction() as session:
            await session.execute(
                update(Run).where(Run.id == run_id).values(lease_until=utcnow() - timedelta(seconds=1))
            )
            await session.execute(
                update(Activity)
                .where(Activity.run_id == run_id, Activity.lease_until.is_not(None))
                .values(lease_until=utcnow() - timedelta(seconds=1))
            )
        runner.crash_at = None
        await stack.drain()
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        assert await candidates_used(stack, run_id) == uninterrupted


@pytest.mark.req("FR-23", "T-12")
async def test_infrastructure_outcomes_of_an_evaluation_are_retried_within_the_activity(stack_factory: Any) -> None:
    """Regression for 87abd48: an evaluation that ended in an infrastructure outcome completed its activity,
    so the infra result was stored as the evaluation's receipt instead of being retried. Each attempt is now
    recorded under its own ``#infraN`` key and the evaluation is retried (``infra_retries``) in the same claim."""
    runner = FakeRunner(infra_failures=2)
    async with stack_factory(runner=runner) as stack:
        case = await _case(stack)
        plan_id, _ = await stack.submit_plan(case)
        run_id = await stack.start_run(case, plan_id=plan_id)
        await stack.drain()
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        keys = [key for key, _ in await _oracle_keys(stack, run_id)]
        infra = sorted(key for key in keys if "#infra" in key)
        assert [key.rpartition("#")[2] for key in infra] == ["infra1", "infra2"], keys
        assert infra[0].rpartition("#")[0] in keys, "the third attempt completed the same evaluation"
        async with stack.ctx.database.session() as session:
            states = (
                await session.execute(
                    select(RunEvent.state).where(
                        RunEvent.run_id == run_id, RunEvent.event_type == RunEventType.STATUS_CHANGED
                    )
                )
            ).scalars()
            assert RunStatus.RETRYING not in set(states), "retried inside the evaluation, not by a new claim"
