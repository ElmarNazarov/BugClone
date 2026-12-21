# SPDX-License-Identifier: Apache-2.0
"""Temporal worker process: activities wrap the local run driver; the outbox still feeds jobs.

``run.start`` starts the ``BugCloneRun`` workflow (workflow id = ``runs.workflow_id``, so a
redelivered message is a no-op), ``approval.decided`` and ``run.cancel`` additionally signal it.
All other event types use the built-in handlers. The local run loop is disabled in this mode so a
run is only ever driven by its Temporal workflow.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
from typing import Any

from bugclone_api.db.models import Run
from bugclone_domain.enums import RunStatus
from bugclone_domain.errors import BackendUnavailableError, NotFoundError
from bugclone_orchestrator.context import WorkerContext
from bugclone_orchestrator.executor import InstanceLock, LocalExecutor
from bugclone_orchestrator.handlers import builtin_handlers
from bugclone_orchestrator.logs import get_logger
from bugclone_orchestrator.temporal import DRIVE_ACTIVITY, RESUME_SIGNAL, TASK_QUEUE, temporal_status

log = get_logger("temporal")
# Imported outside the workflow sandbox (the workflow itself only uses temporalio APIs).
PASSTHROUGH = ("bugclone_orchestrator", "bugclone_api", "bugclone_domain", "pydantic", "sqlalchemy", "yaml")


def _require_temporal() -> None:
    status = temporal_status()
    if not status.available:
        raise BackendUnavailableError(status.message, details={"remediation": status.remediation})


class RunActivities:
    def __init__(self, ctx: WorkerContext, executor: LocalExecutor) -> None:
        self.ctx = ctx
        self.executor = executor

    async def drive(self, run_id: str) -> dict[str, Any]:
        from temporalio import activity

        async def beat() -> None:
            while True:
                await asyncio.sleep(30)
                activity.heartbeat()

        claim = await self.executor.claim_run(run_id=run_id)
        if claim is None:
            return await self._status(run_id)
        keeper = asyncio.create_task(beat())
        try:
            await self.executor.drive_claimed(*claim)
        finally:
            keeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await keeper
        return await self._status(run_id)

    async def _status(self, run_id: str) -> dict[str, Any]:
        async with self.ctx.database.session() as session:
            run = await session.get(Run, run_id)
            if run is None:
                raise NotFoundError("run not found")
            delay = 5.0
            if run.available_at is not None:
                available = run.available_at if run.available_at.tzinfo else run.available_at.replace(tzinfo=UTC)
                delay = max(1.0, (available - datetime.now(UTC)).total_seconds())
            if run.lease_until is not None and run.status not in (RunStatus.WAITING_APPROVAL, RunStatus.WAITING_INPUT):
                lease = run.lease_until if run.lease_until.tzinfo else run.lease_until.replace(tzinfo=UTC)
                delay = max(delay, (lease - datetime.now(UTC)).total_seconds())
            return {"status": run.status.value, "delay_s": round(delay, 3)}


class TemporalDispatch:
    def __init__(self, ctx: WorkerContext, client: Any, *, task_queue: str) -> None:
        self.ctx = ctx
        self.client = client
        self.task_queue = task_queue
        self._local = builtin_handlers(ctx)

    async def _workflow_id(self, run_id: str) -> str:
        async with self.ctx.database.session() as session:
            run = await session.get(Run, run_id)
            if run is None:
                raise NotFoundError("run not found")
            return str(run.workflow_id)

    async def run_start(self, payload: dict[str, Any]) -> None:
        from temporalio.common import WorkflowIDReusePolicy
        from temporalio.exceptions import WorkflowAlreadyStartedError

        from bugclone_orchestrator.temporal.workflows import BugCloneRunWorkflow

        run_id = str(payload["run_id"])
        workflow_id = str(payload.get("workflow_id") or await self._workflow_id(run_id))
        with contextlib.suppress(WorkflowAlreadyStartedError):
            await self.client.start_workflow(
                BugCloneRunWorkflow.run,
                run_id,
                id=workflow_id,
                task_queue=self.task_queue,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )

    async def _signal(self, run_id: str | None) -> None:
        if not run_id:
            return
        from temporalio.service import RPCError

        handle = self.client.get_workflow_handle(await self._workflow_id(run_id))
        with contextlib.suppress(RPCError):
            await handle.signal(RESUME_SIGNAL)

    async def approval_decided(self, payload: dict[str, Any]) -> None:
        await self._local["approval.decided"](payload)
        await self._signal(payload.get("run_id"))

    async def run_cancel(self, payload: dict[str, Any]) -> None:
        await self._local["run.cancel"](payload)
        await self._signal(payload.get("run_id"))

    def mapping(self) -> dict[str, Any]:
        return {"run.start": self.run_start, "approval.decided": self.approval_decided, "run.cancel": self.run_cancel}


async def run_temporal_worker(
    ctx: WorkerContext, *, address: str, namespace: str, task_queue: str = TASK_QUEUE
) -> None:
    _require_temporal()
    from temporalio.client import Client
    from temporalio.worker import Worker
    from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner, SandboxRestrictions

    from bugclone_orchestrator.temporal.workflows import BugCloneRunWorkflow

    client = await Client.connect(address, namespace=namespace)
    dispatch = TemporalDispatch(ctx, client, task_queue=task_queue)
    executor = LocalExecutor(ctx, handlers=dispatch.mapping(), drive_runs=False)
    activities = RunActivities(ctx, executor)

    from temporalio import activity

    drive = activity.defn(name=DRIVE_ACTIVITY)(activities.drive)
    with InstanceLock(ctx.home, ctx.executor_id):
        worker = Worker(
            client,
            task_queue=task_queue,
            workflows=[BugCloneRunWorkflow],
            activities=[drive],
            workflow_runner=SandboxedWorkflowRunner(
                restrictions=SandboxRestrictions.default.with_passthrough_modules(*PASSTHROUGH)
            ),
            max_concurrent_activities=max(1, ctx.config.concurrency),
        )
        executor.install_signal_handlers()
        log.info("temporal worker started", extra={"task_queue": task_queue, "namespace": namespace})
        async with worker:
            await executor.run_forever()


__all__ = ["RunActivities", "TemporalDispatch", "run_temporal_worker"]
