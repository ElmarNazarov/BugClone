# SPDX-License-Identifier: Apache-2.0
"""Local durable executor: outbox consumption, dead-lettering, plug-ins, reaper, heartbeats, metrics."""

from __future__ import annotations

from datetime import timedelta
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

import orch_sample_plugin
import pytest
from orch_testkit import FakeRunner, FakeSandbox
from sqlalchemy import select, update

from bugclone_api.db.models import Activity, Approval, Case, OutboxMessage, Run, Sandbox
from bugclone_api.services import outbox, workers
from bugclone_domain.enums import ActivityState, CaseState, RunStatus, SandboxState, Verdict
from bugclone_domain.errors import ConflictError, ValidationFailedError
from bugclone_domain.models.common import utcnow
from bugclone_orchestrator.executor import InstanceLock
from bugclone_orchestrator.handlers import EVENT_TYPES
from bugclone_orchestrator.metrics import WorkerMetrics
from bugclone_orchestrator.plugins import GROUP


async def _message(
    stack: Any, event_type: str, *, max_attempts: int = 10, payload: dict[str, Any] | None = None
) -> str:
    async with stack.ctx.database.transaction() as session:
        message = await outbox.add(
            session,
            event_type=event_type,
            aggregate_type="test",
            aggregate_id=event_type,
            payload=payload or {"value": 1},
            max_attempts=max_attempts,
        )
        return str(message.id)


async def _outbox_row(stack: Any, message_id: str) -> dict[str, Any]:
    async with stack.ctx.database.session() as session:
        row = await session.get(OutboxMessage, message_id)
        assert row is not None
        return {"status": row.status, "attempts": row.attempts, "last_error": row.last_error}


@pytest.mark.req("NFR-12", "T-19")
async def test_unexpected_handler_errors_are_retried_with_backoff_then_dead_lettered(stack_factory: Any) -> None:
    calls: list[int] = []

    async def flaky(payload: dict[str, Any]) -> None:
        calls.append(1)
        raise RuntimeError("upstream unavailable: postgresql://svc:hunter2-secret@db:5432/app")

    async with stack_factory() as stack:
        message_id = await _message(stack, "test.flaky", max_attempts=3)
        executor = stack.executor(handlers={"test.flaky": flaky})
        report = await executor.run_once()
        row = await _outbox_row(stack, message_id)
        assert row["status"] == outbox.DEAD
        assert row["attempts"] == 3 and len(calls) == 3
        assert report.messages_dead == 1 and report.messages_failed == 2
        assert row["last_error"] and "hunter2-secret" not in row["last_error"]


@pytest.mark.req("NFR-12")
async def test_typed_failures_are_dead_lettered_at_once_and_successes_marked_done(stack_factory: Any) -> None:
    async def invalid(payload: dict[str, Any]) -> None:
        raise ValidationFailedError("the payload cannot be processed")

    seen: list[dict[str, Any]] = []

    async def ok(payload: dict[str, Any]) -> None:
        seen.append(payload)

    async with stack_factory() as stack:
        dead = await _message(stack, "test.invalid")
        done = await _message(stack, "test.ok", payload={"value": 7})
        unhandled = await _message(stack, "test.nobody")
        await stack.executor(handlers={"test.invalid": invalid, "test.ok": ok}).run_once()
        assert (await _outbox_row(stack, dead))["status"] == outbox.DEAD
        assert (await _outbox_row(stack, dead))["attempts"] == 1
        assert (await _outbox_row(stack, done))["status"] == outbox.DONE
        assert seen == [{"value": 7}]
        assert (await _outbox_row(stack, unhandled))["status"] == outbox.PENDING, (
            "unknown events wait for their consumer"
        )


@pytest.mark.req("NFR-15")
async def test_plugins_extend_but_never_replace_builtin_handlers(stack_factory: Any) -> None:
    eps = [
        EntryPoint(name="sample", value="orch_sample_plugin:handlers", group=GROUP),
        EntryPoint(name="sample-async", value="orch_sample_plugin:async_handlers", group=GROUP),
        EntryPoint(name="broken", value="orch_sample_plugin:broken", group=GROUP),
        EntryPoint(name="discovery", value="bugclone_absent_discovery.worker:handlers", group=GROUP),
    ]
    orch_sample_plugin.RECEIVED.clear()
    async with stack_factory() as stack:
        executor = stack.executor(plugin_entry_points=eps)
        await executor.start()
        reports = {r.name: r for r in executor.plugin_reports}
        assert reports["sample"].loaded and reports["sample"].events == ["sample.ping"]
        assert set(reports["sample"].skipped_events) == {"run.start", "not-an-event"}
        assert reports["sample-async"].events == ["sample.pong"]
        assert not reports["broken"].loaded and "TypeError" in (reports["broken"].error or "")
        assert not reports["discovery"].loaded and "ModuleNotFoundError" in (reports["discovery"].error or "")
        assert set(EVENT_TYPES) <= set(executor.handlers)

        await _message(stack, "sample.ping", payload={"n": 1})
        await _message(stack, "sample.pong", payload={"n": 2})
        await executor.run_once()
        assert {"executor": "worker-test", "n": 1} in orch_sample_plugin.RECEIVED
        assert {"pong": True, "n": 2} in orch_sample_plugin.RECEIVED


@pytest.mark.req("FR-17", "NFR-13", "T-21")
async def test_reaper_denies_runs_whose_approval_expired_and_fails_stale_activities(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        case = await stack.case(project, source)
        plan_id, approval_id = await stack.submit_plan(case, approve=False)
        run_id = await stack.start_run(case, plan_id=plan_id)
        await stack.drain()
        assert (await stack.run(run_id))["status"] == RunStatus.WAITING_APPROVAL.value
        async with stack.ctx.database.transaction() as session:
            await session.execute(
                update(Approval).where(Approval.id == approval_id).values(expires_at=utcnow() - timedelta(minutes=1))
            )
            session.add(
                Activity(
                    run_id=run_id,
                    type="eval",
                    logical_key="eval:stale",
                    attempt=1,
                    state=ActivityState.RUNNING,
                    worker_id="worker-gone",
                    lease_until=utcnow() - timedelta(minutes=5),
                )
            )
        reap = await stack.executor().reap()
        assert reap.approvals == 1 and reap.activities == 1, reap.as_dict()
        assert (await stack.run(run_id))["status"] == RunStatus.POLICY_DENIED.value
        async with stack.ctx.database.session() as session:
            stale = (await session.execute(select(Activity).where(Activity.logical_key == "eval:stale"))).scalar_one()
            assert stale.state == ActivityState.FAILED


@pytest.mark.req("NFR-13", "T-17")
async def test_failed_cleanup_is_retried_and_expired_sandboxes_are_reaped(stack_factory: Any) -> None:
    class FlakyCleanupRunner(FakeRunner):
        failures: int = 1

        async def cleanup(self, runtime_id: str, reason: str) -> Any:
            if self.failures > 0:
                self.failures -= 1
                raise RuntimeError("docker daemon did not answer")
            return await super().cleanup(runtime_id, reason)

    runner = FlakyCleanupRunner()
    async with stack_factory(runner=runner) as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        case = await stack.case(project, source)
        plan_id, _ = await stack.submit_plan(case)
        run_id = await stack.start_run(case, plan_id=plan_id)
        executor = await stack.drain()
        assert (await stack.run(run_id))["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        async with stack.ctx.database.session() as session:
            states = (await session.execute(select(Sandbox.cleanup_state).where(Sandbox.run_id == run_id))).scalars()
            assert set(states) == {"CLEANED"}
        assert not runner.live
        assert b"bugclone_cleanup_failures_total 1.0" in stack.ctx.metrics.render()

        # a sandbox leaked by a crashed process: the runner's TTL reaper removes it
        leaked = FakeSandbox(
            manifest=None,  # type: ignore[arg-type]
            lease=None,  # type: ignore[arg-type]
            status=SandboxState.READY,
            fixed=False,
            expires_at=utcnow() - timedelta(seconds=1),
        )
        runner.records["rtleaked"] = leaked
        reap = await executor.reap()
        assert reap.sandboxes >= 1 and leaked.status == SandboxState.CLEANED


@pytest.mark.req("NFR-12", "NFR-16")
async def test_heartbeats_register_the_worker_and_metrics_use_the_documented_names(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        await stack.executor().run_once()
        async with stack.ctx.database.session() as session:
            listed = await workers.list_workers(session, unhealthy_after_s=60)
        mine = [w for w in listed if w.id == "worker-test"]
        assert mine and mine[0].state == "healthy"
        text = stack.ctx.metrics.render().decode("utf-8")
        assert 'bugclone_worker_heartbeat_age_seconds{worker_id="worker-test"}' in text
        assert "bugclone_queue_depth 0.0" in text

    metrics = WorkerMetrics()
    metrics.run_finished(outcome="VERIFIED_REPRODUCTION", profile="balanced", duration_s=3.0)
    metrics.oracle_run("MATCHED_FAILURE")
    metrics.cleanup_failed()
    metrics.sandbox_denied("egress")
    metrics.tokens("input", 10)
    metrics.set_active_sandboxes(2)
    text = metrics.render().decode("utf-8")
    for name in (
        'bugclone_runs_total{outcome="VERIFIED_REPRODUCTION",profile="balanced"} 1.0',
        "bugclone_run_duration_seconds_count 1.0",
        'bugclone_oracle_runs_total{outcome="MATCHED_FAILURE"} 1.0',
        "bugclone_queue_depth",
        "bugclone_active_sandboxes 2.0",
        "bugclone_cleanup_failures_total 1.0",
        'bugclone_sandbox_denials_total{rule="egress"} 1.0',
        'bugclone_model_tokens_total{direction="input"} 10.0',
        "bugclone_worker_heartbeat_age_seconds",
    ):
        assert name in text, name


@pytest.mark.req("NFR-12")
def test_one_worker_process_per_executor_id(tmp_path: Path) -> None:
    first = InstanceLock(tmp_path, "worker-a")
    first.acquire()
    try:
        with pytest.raises(ConflictError) as raised:
            InstanceLock(tmp_path, "worker-a").acquire()
        assert raised.value.details.get("remediation")
        other = InstanceLock(tmp_path, "worker-b")
        other.acquire()
        other.release()
    finally:
        first.release()
    again = InstanceLock(tmp_path, "worker-a")
    again.acquire()
    again.release()


@pytest.mark.req("FR-41", "T-20")
async def test_case_deletion_is_processed_by_the_worker(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        case = await stack.case(project, source)
        plan_id, _ = await stack.submit_plan(case)
        run_id = await stack.start_run(case, plan_id=plan_id)
        await stack.drain()
        response = await stack.client.delete(f"/api/v1/cases/{case}")
        assert response.status_code == 202, response.text
        approval = response.json()
        if approval.get("status") == "PENDING":
            await stack.approve(approval["id"])
        await stack.drain()
        async with stack.ctx.database.session() as session:
            row = await session.get(Case, case)
            assert row is not None and row.state == CaseState.DELETED
            run = await session.get(Run, run_id)
            assert run is not None and run.status in (RunStatus.COMPLETED, RunStatus.CANCELLED)
