# SPDX-License-Identifier: Apache-2.0
"""Durability drills (FT-21): a lost worker, an API restart and queue overload.

Recovery must be durable (another executor resumes from receipts), bounded (claims, slots and
per-project caps) and must never produce a repeated or false final result.
"""

from __future__ import annotations

import asyncio
import dataclasses
from datetime import timedelta
from typing import Any

import httpx
import pytest
from orch_testkit import API, FAST_CONFIG, FakeRunner
from sqlalchemy import func, select, update

from bugclone_api.app import create_app
from bugclone_api.db.models import (
    Activity,
    ActivityReceipt,
    Analysis,
    Capsule,
    OracleRun,
    OutboxMessage,
    Project,
    Run,
    RunEvent,
    Sandbox,
    Worker,
    WorkerLease,
)
from bugclone_api.services import activities, outbox
from bugclone_domain.enums import ActivityState, RunEventType, RunStatus, Verdict
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.common import utcnow
from bugclone_orchestrator.context import ActivityInProgress
from bugclone_orchestrator.executor import LocalExecutor
from bugclone_orchestrator.workflow.driver import drive_run

pytestmark = pytest.mark.reliability


class SimulatedCrash(BaseException):
    """The worker process dies (not an exception any handler would catch)."""


class CrashingRunner(FakeRunner):
    """Kills the worker at the ``crash_at``-th execution; a dead process cleans nothing up."""

    def __init__(self) -> None:
        super().__init__()
        self.crash_at: int | None = None
        self.dead = False

    def revive(self) -> None:
        self.crash_at = None
        self.dead = False

    async def execute_plan(self, runtime_id: str, plan: Any, **kwargs: Any) -> Any:
        if self.crash_at is not None and self.executions + 1 == self.crash_at:
            self.executions += 1
            self.dead = True
            raise SimulatedCrash
        return await super().execute_plan(runtime_id, plan, **kwargs)

    async def cleanup(self, runtime_id: str, reason: str = "") -> Any:
        if self.dead:
            raise SimulatedCrash  # the process is gone: no finally block runs
        return await super().cleanup(runtime_id, reason)


class GatedRunner(FakeRunner):
    """Holds every execution until the gate opens (keeps runs in flight)."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = asyncio.Event()
        self.waiting = 0

    async def execute_plan(self, runtime_id: str, plan: Any, **kwargs: Any) -> Any:
        self.waiting += 1
        await self.gate.wait()
        return await super().execute_plan(runtime_id, plan, **kwargs)


async def _queued_run(stack: Any, project: str | None = None) -> tuple[str, str]:
    project = project or await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    case = await stack.case(project, source)
    plan_id, _ = await stack.submit_plan(case)
    return project, await stack.start_run(case, plan_id=plan_id)


async def _final_records(stack: Any, run_id: str) -> dict[str, int]:
    """How often each final artefact of a run exists (each must be exactly one)."""
    async with stack.ctx.database.session() as session:
        terminal = (
            await session.execute(
                select(func.count())
                .select_from(OutboxMessage)
                .where(OutboxMessage.event_type == "run.terminal", OutboxMessage.aggregate_id == run_id)
            )
        ).scalar_one()
        capsules = (
            await session.execute(select(func.count()).select_from(Capsule).where(Capsule.run_id == run_id))
        ).scalar_one()
        completed = (
            await session.execute(
                select(func.count())
                .select_from(RunEvent)
                .where(RunEvent.run_id == run_id, RunEvent.event_type == RunEventType.RUN_TERMINAL)
            )
        ).scalar_one()
        duplicated = (
            await session.execute(
                select(Activity.logical_key)
                .where(Activity.run_id == run_id, Activity.state == ActivityState.SUCCEEDED)
                .group_by(Activity.logical_key)
                .having(func.count() > 1)
            )
        ).all()
        oracle = (
            await session.execute(select(OracleRun.logical_key, OracleRun.replay_idx).where(OracleRun.run_id == run_id))
        ).all()
    return {
        "run.terminal": int(terminal),
        "capsules": int(capsules),
        "terminal_events": int(completed),
        "duplicated_activities": len(duplicated),
        "duplicated_oracle_runs": len(oracle) - len(set(oracle)),
    }


async def _expire_leases(stack: Any, run_id: str) -> None:
    past = utcnow() - timedelta(seconds=1)
    async with stack.ctx.database.transaction() as session:
        await session.execute(update(Run).where(Run.id == run_id).values(lease_until=past))
        await session.execute(
            update(Activity)
            .where(Activity.run_id == run_id, Activity.lease_until.is_not(None))
            .values(lease_until=past)
        )


@pytest.mark.req("FT-21", "T-19", "NFR-12")
async def test_a_lost_worker_is_replaced_by_another_executor_without_repeats_or_a_second_result(
    stack_factory: Any,
) -> None:
    clean = CrashingRunner()
    async with stack_factory(runner=clean) as stack:
        _, run_id = await _queued_run(stack)
        await stack.drain()
        assert (await stack.run(run_id))["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        uninterrupted = clean.executions

    runner = CrashingRunner()
    runner.crash_at = 4
    async with stack_factory(runner=runner) as stack:
        _, run_id = await _queued_run(stack)
        ctx_a = stack.with_context(executor_id="worker-a")
        ctx_b = stack.with_context(executor_id="worker-b")
        worker_a = LocalExecutor(ctx_a, plugin_entry_points=[])
        await worker_a.process_outbox()
        claim = await worker_a.claim_run()
        assert claim is not None
        with pytest.raises(SimulatedCrash):
            await drive_run(ctx_a, *claim)
        orphaned = list(runner.live)
        assert orphaned, "the dead worker left its sandbox behind"
        async with stack.ctx.database.session() as session:
            row = await session.get(Run, run_id)
            assert row is not None and row.lease_owner == "worker-a" and row.status not in (RunStatus.COMPLETED,)
        # worker A is gone: its leases run out and worker B takes over
        await _expire_leases(stack, run_id)
        runner.revive()
        await stack.drain(LocalExecutor(ctx_b, plugin_entry_points=[]))
        out = await stack.run(run_id)
        assert out["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert out["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        async with stack.ctx.database.session() as session:
            row = await session.get(Run, run_id)
            assert row is not None and row.lease_owner in (None, "worker-b")
        # only the interrupted execution was repeated; every final record exists exactly once
        assert runner.executions == uninterrupted + 1, (runner.executions, uninterrupted)
        records = await _final_records(stack, run_id)
        assert records == {
            "run.terminal": 1,
            "capsules": 1,
            "terminal_events": 1,
            "duplicated_activities": 0,
            "duplicated_oracle_runs": 0,
        }
        assert runner.live == orphaned, "worker B cleaned its own sandbox and left worker A's alone"
        # the dead worker's sandbox is reaped when its TTL runs out
        for runtime_id in orphaned:
            runner.records[runtime_id].expires_at = utcnow() - timedelta(seconds=1)
        reaped = await LocalExecutor(ctx_b, plugin_entry_points=[]).reap()
        assert reaped.sandboxes >= 1 and runner.live == [] and reaped.errors == []
        # the dead worker comes back with its stale claim: fenced off, nothing changes
        executions = runner.executions
        try:
            await drive_run(ctx_a, *claim)
        except Exception as exc:  # fenced off (lost lease / terminal run) - either way it must not act
            assert not isinstance(exc, AssertionError), exc
        assert runner.executions == executions
        assert (await stack.run(run_id))["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        assert await _final_records(stack, run_id) == records


async def _expire_run_lease_only(stack: Any, run_id: str) -> None:
    """Only the run lease ran out: the dead worker's activity lease (longer, Master §7.5) is still alive."""
    past = utcnow() - timedelta(seconds=1)
    async with stack.ctx.database.transaction() as session:
        await session.execute(update(Run).where(Run.id == run_id).values(lease_until=past))


@pytest.mark.req("FT-21", "T-19", "NFR-12", "FP-27")
async def test_a_killed_worker_is_replaced_before_its_activity_lease_expires(stack_factory: Any) -> None:
    """§19.7 lease recovery: the run lease (60 s) expires before the activity lease (120 s) of the
    killed worker. The worker that claims the run must resume it then, not fail it with "activity is
    running on another worker" until its retries are spent (measured on the Compose stack, stage 28)."""
    runner = CrashingRunner()
    runner.crash_at = 4
    async with stack_factory(runner=runner) as stack:
        _, run_id = await _queued_run(stack)
        ctx_a = stack.with_context(executor_id="worker-a")
        ctx_b = stack.with_context(executor_id="worker-b")
        worker_a = LocalExecutor(ctx_a, plugin_entry_points=[])
        await worker_a.process_outbox()
        claim = await worker_a.claim_run()
        assert claim is not None
        with pytest.raises(SimulatedCrash):
            await drive_run(ctx_a, *claim)
        # SIGKILL runs no except/finally block: undo the failure record that the in-process crash
        # still wrote, so the activity looks as a killed worker leaves it (RUNNING, lease alive)
        async with stack.ctx.database.transaction() as session:
            await session.execute(
                update(Activity)
                .where(
                    Activity.run_id == run_id, Activity.worker_id == "worker-a", Activity.state == ActivityState.FAILED
                )
                .values(
                    state=ActivityState.RUNNING,
                    error=None,
                    finished_at=None,
                    lease_until=utcnow() + timedelta(seconds=120),
                )
            )
        async with stack.ctx.database.session() as session:
            held = (
                await session.execute(
                    select(func.count())
                    .select_from(Activity)
                    .where(
                        Activity.run_id == run_id,
                        Activity.worker_id == "worker-a",
                        Activity.state == ActivityState.RUNNING,
                        Activity.lease_until > utcnow(),
                    )
                )
            ).scalar_one()
        assert held >= 1, "the killed worker still holds a live activity lease"
        await _expire_run_lease_only(stack, run_id)
        runner.revive()
        await stack.drain(LocalExecutor(ctx_b, plugin_entry_points=[]))
        out = await stack.run(run_id)
        assert out["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert out["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        assert await _final_records(stack, run_id) == {
            "run.terminal": 1,
            "capsules": 1,
            "terminal_events": 1,
            "duplicated_activities": 0,
            "duplicated_oracle_runs": 0,
        }
        async with stack.ctx.database.session() as session:
            superseded = (
                await session.execute(
                    select(Activity.state, Activity.error).where(
                        Activity.run_id == run_id,
                        Activity.worker_id == "worker-a",
                        Activity.state != ActivityState.SUCCEEDED,
                    )
                )
            ).all()
        assert superseded and all(state == ActivityState.FAILED for state, _ in superseded)
        assert all("run lease" in (error or "") for _, error in superseded), superseded


@pytest.mark.req("FT-21", "NFR-12", "FP-27")
async def test_a_live_activity_lease_still_blocks_a_worker_without_the_run_lease(stack_factory: Any) -> None:
    """The takeover needs the run lease: without it a live activity of another worker is a conflict."""
    async with stack_factory() as stack:
        _, run_id = await _queued_run(stack)
        async with stack.ctx.database.transaction() as session:
            await activities.begin(
                session, run_id=run_id, type="probe", logical_key="probe:1", worker_id="worker-a", lease_seconds=120
            )
        async with stack.ctx.database.transaction() as session:
            await session.execute(
                update(Run)
                .where(Run.id == run_id)
                .values(lease_owner="worker-a", lease_until=utcnow() + timedelta(seconds=60))
            )
        from bugclone_domain.errors import ConflictError

        with pytest.raises(ConflictError) as raised:
            async with stack.ctx.database.transaction() as session:
                await activities.begin(
                    session, run_id=run_id, type="probe", logical_key="probe:1", worker_id="worker-b", lease_seconds=120
                )
        assert raised.value.details.get("retry_after_seconds", 0) > 0
        async with stack.ctx.database.transaction() as session:  # worker B now holds the run lease
            await session.execute(
                update(Run)
                .where(Run.id == run_id)
                .values(lease_owner="worker-b", lease_until=utcnow() + timedelta(seconds=60))
            )
        async with stack.ctx.database.transaction() as session:
            start = await activities.begin(
                session, run_id=run_id, type="probe", logical_key="probe:1", worker_id="worker-b", lease_seconds=120
            )
            assert start.activity.worker_id == "worker-b" and start.activity.attempt == 2


@pytest.mark.req("FT-21", "NFR-12")
async def test_an_api_restart_mid_run_loses_nothing_and_finishes_once(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        case = await stack.case(project, source)
        plan_id, approval_id = await stack.submit_plan(case, approve=False)
        run_id = await stack.start_run(case, plan_id=plan_id)
        await stack.drain()
        assert (await stack.run(run_id))["status"] == RunStatus.WAITING_APPROVAL.value
        # the API process restarts: a new application instance over the same home and database
        token = stack.settings.token_file.read_text(encoding="utf-8").strip()
        restarted = create_app(stack.settings)
        state = restarted.state.bugclone
        await state.ensure_ready()
        try:
            transport = httpx.ASGITransport(app=restarted, client=("127.0.0.1", 50124))
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver", headers={"Authorization": f"Bearer {token}"}
            ) as client:
                run = (await client.get(f"{API}/runs/{run_id}")).json()
                assert run["status"] == RunStatus.WAITING_APPROVAL.value
                approval = (await client.get(f"{API}/approvals/{approval_id}")).json()
                decided = await client.post(
                    f"{API}/approvals/{approval_id}/decide",
                    json={"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]},
                )
                assert decided.status_code == 200, decided.text
                await stack.drain()
                final = (await client.get(f"{API}/runs/{run_id}")).json()
        finally:
            await state.close()
        assert final["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert final["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        records = await _final_records(stack, run_id)
        assert records["run.terminal"] == 1 and records["capsules"] == 1 and records["terminal_events"] == 1
        assert records["duplicated_activities"] == 0 and records["duplicated_oracle_runs"] == 0
        async with stack.ctx.database.session() as session:
            pending = (
                await session.execute(
                    select(func.count())
                    .select_from(OutboxMessage)
                    .where(OutboxMessage.status.in_([outbox.PENDING, outbox.CLAIMED]))
                )
            ).scalar_one()
        assert pending == 0, "every message queued before or after the restart was processed"


@pytest.mark.req("FT-21", "NFR-05", "NFR-13")
async def test_queue_overload_is_bounded_by_slots_and_project_caps_and_drains_cleanly(stack_factory: Any) -> None:
    runner = GatedRunner()
    async with stack_factory(runner=runner) as stack:
        capped, first = await _queued_run(stack)
        async with stack.ctx.database.transaction() as session:
            project = await session.get(Project, capped)
            assert project is not None
            project.policy = {**(project.policy or {}), "max_concurrent_runs": 1}
        runs = [first]
        for _ in range(2):
            runs.append((await _queued_run(stack, capped))[1])
        other, second = await _queued_run(stack)
        runs.append(second)
        for _ in range(2):
            runs.append((await _queued_run(stack, other))[1])
        # 3 queued runs in a project capped at 1, 3 in a project with the default cap of 2
        config = dataclasses.replace(FAST_CONFIG, concurrency=4)
        worker_a = LocalExecutor(stack.with_context(executor_id="worker-a", config=config), plugin_entry_points=[])
        worker_b = LocalExecutor(stack.with_context(executor_id="worker-b", config=config), plugin_entry_points=[])
        started = await worker_a._fill_slots()
        assert started == 3, "1 run of the capped project + 2 of the other, although 4 slots are free"
        assert await worker_b._fill_slots() == 0, "project caps hold across workers (backpressure)"
        async with stack.ctx.database.session() as session:
            leased = (
                await session.execute(
                    select(Run.project_id, func.count())
                    .where(Run.id.in_(runs), Run.lease_until.is_not(None), Run.lease_until >= utcnow())
                    .group_by(Run.project_id)
                )
            ).all()
        assert dict(leased) == {capped: 1, other: 2}
        # bounded outbox claims: a burst of 25 messages is handled 10 at a time
        async with stack.ctx.database.transaction() as session:
            for index in range(25):
                await outbox.add(
                    session,
                    event_type="run.start",
                    aggregate_type="run",
                    aggregate_id=runs[index % len(runs)],
                    dedup_key=f"burst-{index}",
                    payload={"run_id": runs[index % len(runs)]},
                )
        batch = await worker_b.process_outbox()
        assert batch.messages_done == FAST_CONFIG.outbox_batch and batch.messages_dead == 0
        runner.gate.set()
        await asyncio.gather(*list(worker_a._tasks.values()))
        await stack.drain(worker_b)
        await stack.drain(worker_a)
        for run_id in runs:
            out = await stack.run(run_id)
            assert out["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
            assert out["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
            records = await _final_records(stack, run_id)
            assert records["run.terminal"] == 1 and records["capsules"] == 1, records
        assert runner.live == [], "every sandbox was cleaned up"


@pytest.mark.req("FT-21", "NFR-13", "T-22")
async def test_sandboxes_of_a_lost_worker_are_reaped_when_their_ttl_expires(stack_factory: Any) -> None:
    runner = CrashingRunner()
    runner.crash_at = 2
    async with stack_factory(runner=runner) as stack:
        await _queued_run(stack)
        executor = stack.executor()
        await executor.process_outbox()
        claim = await executor.claim_run()
        assert claim is not None
        with pytest.raises(SimulatedCrash):
            await drive_run(stack.ctx, *claim)
        assert len(runner.live) == 1
        # nobody resumes the run in time; its sandbox outlives the TTL
        runner.revive()
        for record in runner.records.values():
            record.expires_at = utcnow() - timedelta(seconds=1)
        report = await stack.executor().reap()
        assert report.sandboxes >= 1 and runner.live == []
        assert report.errors == []


async def _message(stack: Any, event_type: str, payload: dict[str, Any], key: str) -> str:
    async with stack.ctx.database.transaction() as session:
        message = await outbox.add(
            session, event_type=event_type, aggregate_type="test", aggregate_id=key, dedup_key=key, payload=payload
        )
        return str(message.id)


@pytest.mark.req("FT-21", "T-19", "NFR-12")
async def test_run_less_work_keeps_durable_scoped_receipts_and_is_not_repeated(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        case = await stack.case(project, source)
        await stack.post(f"/cases/{case}/analyze", {})
        await stack.drain()
        async with stack.ctx.database.session() as session:
            analysis_id = (await session.execute(select(Analysis.id).where(Analysis.case_id == case))).scalar_one()
            rows = (await session.execute(select(Activity).where(Activity.scope == f"case:{case}"))).scalars().all()
            assert [(r.logical_key, r.state, r.run_id) for r in rows] == [
                (f"case.analyze:{analysis_id}", ActivityState.SUCCEEDED, None)
            ]
            receipts = (
                await session.execute(
                    select(func.count()).select_from(ActivityReceipt).where(ActivityReceipt.scope == f"case:{case}")
                )
            ).scalar_one()
            assert receipts == 1
        assert not (stack.home / "worker-receipts").exists(), "no local receipt store for built-in work"
        # the message is delivered again (another worker, a replayed outbox): the receipt answers it
        await _message(stack, "case.analyze", {"case_id": case, "analysis_id": analysis_id}, "again-1")
        report = await stack.executor().process_outbox()
        assert report.messages_done == 1 and report.messages_dead == 0
        async with stack.ctx.database.session() as session:
            attempts = (
                await session.execute(
                    select(func.count()).select_from(Activity).where(Activity.scope == f"case:{case}")
                )
            ).scalar_one()
        assert attempts == 1, "a completed run-less activity is never executed twice"


@pytest.mark.req("FT-21", "NFR-12")
async def test_a_run_less_activity_held_by_a_live_worker_is_retried_not_dead_lettered(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        calls: list[str] = []

        async def work() -> dict[str, Any]:
            calls.append("ran")
            return {"ok": True}

        other = stack.with_context(executor_id="worker-other")
        async with other.database.transaction() as session:
            await activities.begin(
                session,
                scope="capsule:BCTEST1",
                type="capsule.build",
                logical_key="capsule.build:BCTEST1",
                worker_id="worker-other",
                lease_seconds=60,
            )
        with pytest.raises(ActivityInProgress):
            await stack.ctx.activity(None, "capsule.build:BCTEST1", work, scope="capsule:BCTEST1")
        assert calls == []
        # the other worker is lost: its lease runs out and this worker takes over
        async with stack.ctx.database.transaction() as session:
            await session.execute(
                update(Activity)
                .where(Activity.scope == "capsule:BCTEST1")
                .values(lease_until=utcnow() - timedelta(seconds=1))
            )
        assert await stack.ctx.activity(None, "capsule.build:BCTEST1", work, scope="capsule:BCTEST1") == {"ok": True}
        assert await stack.ctx.activity(None, "capsule.build:BCTEST1", work, scope="capsule:BCTEST1") == {"ok": True}
        assert calls == ["ran"]


@pytest.mark.req("FT-21", "NFR-12")
async def test_a_lost_outbox_claim_stops_the_handler_and_leaves_the_message_to_its_new_owner(
    stack_factory: Any,
) -> None:
    config = dataclasses.replace(FAST_CONFIG, outbox_lease_s=3.0)
    async with stack_factory(config=config) as stack:
        started = asyncio.Event()
        finished: list[str] = []

        async def slow(payload: dict[str, Any]) -> None:
            started.set()
            await asyncio.sleep(30)
            finished.append(str(payload))

        executor = LocalExecutor(stack.ctx, handlers={"bctest.slow": slow}, plugin_entry_points=[])
        message_id = await _message(stack, "bctest.slow", {"n": 1}, "slow-1")
        task = asyncio.create_task(executor.process_outbox())
        await asyncio.wait_for(started.wait(), 5)
        # the lease ran out meanwhile and another worker claimed the message
        async with stack.ctx.database.transaction() as session:
            await session.execute(
                update(OutboxMessage).where(OutboxMessage.id == message_id).values(claim_token="worker-b-claim")
            )
        report = await asyncio.wait_for(task, 10)
        assert finished == [], "the handler was stopped"
        assert report.messages_done == 0 and report.messages_dead == 0 and report.messages_failed == 1
        async with stack.ctx.database.session() as session:
            row = await session.get(OutboxMessage, message_id)
            assert row is not None
            assert row.status == outbox.CLAIMED and row.claim_token == "worker-b-claim", "never settled by worker A"


@pytest.mark.req("FT-21", "NFR-12")
async def test_a_long_handler_renews_its_claim_and_a_permanent_failure_is_dead_lettered(stack_factory: Any) -> None:
    config = dataclasses.replace(FAST_CONFIG, outbox_lease_s=3.0)
    async with stack_factory(config=config) as stack:
        leases: list[Any] = []

        async def long(payload: dict[str, Any]) -> None:
            for _ in range(3):
                await asyncio.sleep(1.2)
                async with stack.ctx.database.session() as session:
                    leases.append((await session.get(OutboxMessage, payload["id"], populate_existing=True)).lease_until)

        async def broken(payload: dict[str, Any]) -> None:
            raise ValidationFailedError("the payload names no known aggregate (token=sk-bctest-0000)")

        executor = LocalExecutor(
            stack.ctx, handlers={"bctest.long": long, "bctest.broken": broken}, plugin_entry_points=[]
        )
        long_id = await _message(stack, "bctest.long", {}, "long-1")
        async with stack.ctx.database.transaction() as session:
            row = await session.get(OutboxMessage, long_id)
            assert row is not None
            row.payload = {"id": long_id}
        broken_id = await _message(stack, "bctest.broken", {}, "broken-1")
        report = await executor.process_outbox()
        assert report.messages_done == 1 and report.messages_dead == 1
        assert len(set(leases)) >= 2, "the claim lease was renewed while the handler ran"
        async with stack.ctx.database.session() as session:
            dead = await session.get(OutboxMessage, broken_id)
            assert dead is not None and dead.status == outbox.DEAD
            assert dead.processed_at is not None and dead.claim_token is None
            assert dead.attempts == 1, "a typed failure is final at once"
            assert "sk-bctest-0000" not in (dead.last_error or "")


async def _crash_worker_a(stack: Any, runner: CrashingRunner, run_id: str) -> LocalExecutor:
    """worker-a registers, provisions a sandbox for the run and dies mid-run (SIGKILL: nothing cleaned)."""
    worker_a = LocalExecutor(stack.with_context(executor_id="worker-a"), plugin_entry_points=[])
    await worker_a.heartbeat()
    await worker_a.process_outbox()
    claim = await worker_a.claim_run()
    assert claim is not None and claim[0] == run_id
    with pytest.raises(SimulatedCrash):
        await drive_run(worker_a.ctx, *claim)
    runner.revive()
    return worker_a


async def _age_heartbeat(stack: Any, worker_id: str, seconds: float) -> None:
    async with stack.ctx.database.transaction() as session:
        await session.execute(
            update(Worker).where(Worker.id == worker_id).values(last_heartbeat_at=utcnow() - timedelta(seconds=seconds))
        )


async def _sandbox_states(stack: Any, executor_id: str) -> list[str]:
    async with stack.ctx.database.session() as session:
        return list(
            (await session.execute(select(Sandbox.cleanup_state).where(Sandbox.executor_id == executor_id))).scalars()
        )


@pytest.mark.req("FT-21", "NFR-13", "FP-27")
async def test_the_survivor_removes_the_sandboxes_of_a_lost_worker_when_it_takes_over_the_run(
    stack_factory: Any,
) -> None:
    """§19.7 lease recovery leaves no orphans: the worker that takes over the run of a killed worker
    (heartbeat lease expired) removes that worker's sandboxes long before their TTL runs out."""
    runner = CrashingRunner()
    runner.crash_at = 2
    async with stack_factory(runner=runner) as stack:
        _, run_id = await _queued_run(stack)
        await _crash_worker_a(stack, runner, run_id)
        orphaned = list(runner.live)
        assert len(orphaned) == 1, "the killed worker left its sandbox behind"
        assert all(rec.expires_at > utcnow() + timedelta(minutes=5) for rec in runner.records.values())
        await _age_heartbeat(stack, "worker-a", 120)
        await _expire_leases(stack, run_id)
        worker_b = LocalExecutor(stack.with_context(executor_id="worker-b"), plugin_entry_points=[])
        await stack.drain(worker_b)
        out = await stack.run(run_id)
        assert out["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert set(orphaned) <= set(runner.cleaned), "the lost worker's sandbox was removed"
        assert runner.live == []
        assert await _sandbox_states(stack, "worker-a") == ["CLEANED"]


@pytest.mark.req("FT-21", "NFR-13", "FP-27")
async def test_the_reaper_adopts_sandboxes_of_a_worker_only_after_its_heartbeat_lease_expired(
    stack_factory: Any,
) -> None:
    """A live worker's sandboxes are never touched (executor-scoped reaping); once its heartbeat is older
    than the unhealthy limit (3 heartbeat intervals) another worker's reaper removes them."""
    runner = CrashingRunner()
    runner.crash_at = 2
    async with stack_factory(runner=runner) as stack:
        _, run_id = await _queued_run(stack)
        await _crash_worker_a(stack, runner, run_id)
        orphaned = list(runner.live)
        assert len(orphaned) == 1
        worker_b = LocalExecutor(stack.with_context(executor_id="worker-b"), plugin_entry_points=[])
        await worker_b.heartbeat()
        # worker-a's heartbeat is still fresh: its sandbox stays
        report = await worker_b.reap()
        assert report.errors == []
        assert runner.live == orphaned
        assert await _sandbox_states(stack, "worker-a") == ["PENDING"]
        # no heartbeat for longer than the unhealthy limit, the TTL is still far away
        limit = worker_b.config.heartbeat_interval_s * 3
        await _age_heartbeat(stack, "worker-a", limit + 5)
        await _expire_run_lease_only(stack, run_id)  # nobody has claimed the run yet
        report = await worker_b.reap()
        assert report.errors == []
        assert runner.live == [], "the lost worker's sandbox was reaped before its TTL"
        assert report.sandboxes >= 1
        assert await _sandbox_states(stack, "worker-a") == ["CLEANED"]
        async with stack.ctx.database.session() as session:
            leases = (
                await session.execute(
                    select(func.count())
                    .select_from(WorkerLease)
                    .where(WorkerLease.worker_id == "worker-a", WorkerLease.released_at.is_(None))
                    .where(WorkerLease.resource_type == "sandbox")
                )
            ).scalar_one()
        assert leases == 0, "the sandbox lease of the lost worker is released"
