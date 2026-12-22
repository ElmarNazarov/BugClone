# SPDX-License-Identifier: Apache-2.0
"""Local durable executor: outbox consumer, run loop, heartbeats and reaper (guide §5, NFR-12..14).

* **Outbox**: messages are claimed with a claim token (``services.outbox.claim``), handled by the
  built-in or plug-in handler of their event type, then ``mark_done``. Unexpected exceptions go to
  ``mark_failed`` (exponential backoff, ``DEAD`` after the message's ``max_attempts``); typed
  ``BugCloneError`` failures are dead-lettered at once (``outbox.dead_letter``: retrying cannot fix
  them). ``outbox.renew_claim`` is the heartbeat of a long handler; when the claim is lost the
  handler is stopped and the message is left to its new owner (never settled twice).
* **Runs**: ``services.runs.claim_next`` (per-project concurrency cap) feeds up to ``concurrency``
  concurrent :class:`~bugclone_orchestrator.workflow.driver.RunDriver` tasks. The run row is the
  queue; ``run.start`` only wakes the loop. A crashed worker's run is re-claimed when its lease
  expires and resumes from activity receipts (T-19).
* **Heartbeats**: ``services.workers.heartbeat`` registers the worker and publishes health; queue
  depth, active sandboxes and heartbeat ages are exported as metrics.
* **Schedules**: due discovery campaign schedules fire every ``schedule_interval_s``.
* **Reaper**: expired sandboxes of this executor (``DockerRunner.reap_expired`` and recorded rows
  of finished runs), recorded sandboxes of lost executors (worker heartbeat lease expired, see
  ``sandbox.lost_executors``), stale activity leases, expired worker leases, runs waiting on an approval that
  expired or was rejected, and WAITING_INPUT runs whose case received new input.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import os
import signal
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update

from bugclone_api.db.models import Approval, Case, CaseArtifact, Run, RunEvent, Sandbox, WorkerLease
from bugclone_api.services import activities, approvals, outbox, runs, workers
from bugclone_domain.enums import ApprovalStatus, RunStatus
from bugclone_domain.errors import (
    BackendUnavailableError,
    BugCloneError,
    ConflictError,
    InvalidStateTransition,
    NotFoundError,
)
from bugclone_domain.state import RUN_TERMINAL
from bugclone_orchestrator.context import WorkerContext, error_text
from bugclone_orchestrator.discovery_link import fire_due_schedules
from bugclone_orchestrator.handlers import EVENT_TYPES, Handler, builtin_handlers
from bugclone_orchestrator.logs import get_logger
from bugclone_orchestrator.plugins import PluginReport, load_plugins
from bugclone_orchestrator.sandbox import (
    CLEANUP_FAILED,
    CLEANUP_FOREIGN,
    CLEANUP_PENDING,
    SandboxManager,
    lost_executors,
)
from bugclone_orchestrator.workflow.driver import SUPPORTED_KINDS, drive_run

log = get_logger("executor")
WORKER_KIND = "local"
CLAIM_LOST = "CLAIM_LOST"  # handler outcome when another worker took the message over


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


@dataclass
class ReapReport:
    sandboxes: int = 0
    activities: int = 0
    worker_leases: int = 0
    approvals: int = 0
    resumed_inputs: int = 0
    campaigns_scheduled: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "sandboxes": self.sandboxes,
            "activities": self.activities,
            "worker_leases": self.worker_leases,
            "approvals": self.approvals,
            "resumed_inputs": self.resumed_inputs,
            "campaigns_scheduled": self.campaigns_scheduled,
            "errors": self.errors,
        }


@dataclass
class PassReport:
    messages_done: int = 0
    messages_failed: int = 0
    messages_dead: int = 0
    runs: list[dict[str, Any]] = field(default_factory=list)
    reap: ReapReport | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "messages_done": self.messages_done,
            "messages_failed": self.messages_failed,
            "messages_dead": self.messages_dead,
            "runs": self.runs,
            "reap": self.reap.as_dict() if self.reap else None,
        }


class LocalExecutor:
    """The default (local) backend. One instance per worker process."""

    def __init__(
        self,
        ctx: WorkerContext,
        *,
        handlers: Mapping[str, Handler] | None = None,
        plugin_entry_points: Iterable[EntryPoint] | None = None,
        drive_runs: bool = True,
    ) -> None:
        self.ctx = ctx
        self.drive_runs = drive_runs
        self.config = ctx.config
        self._extra_handlers = dict(handlers or {})
        self._plugin_eps = plugin_entry_points
        self.handlers: dict[str, Handler] = {}
        self.plugin_reports: list[PluginReport] = []
        self._wake = asyncio.Event()
        self._stop = asyncio.Event()
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._started = False

    # ------------------------------------------------------------------ setup
    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    async def start(self) -> None:
        if self._started:
            return
        builtins = {**builtin_handlers(self.ctx, wake=self.wake), **self._extra_handlers}
        self.handlers, self.plugin_reports = await load_plugins(self.ctx, builtins, eps=self._plugin_eps)
        await self.heartbeat()
        self._started = True
        log.info(
            "worker started",
            extra={
                "worker_id": self.ctx.executor_id,
                "events": sorted(self.handlers),
                "plugins": [r.name for r in self.plugin_reports if r.loaded],
            },
        )

    @property
    def capabilities(self) -> list[str]:
        kinds = [f"run:{k.value.lower()}" for k in sorted(SUPPORTED_KINDS, key=lambda k: k.value)]
        return sorted({*kinds, *(f"event:{e}" for e in self.handlers or EVENT_TYPES)})

    # ------------------------------------------------------------------ heartbeat + metrics
    async def heartbeat(self, *, state: str = "healthy", reason: str | None = None) -> None:
        async with self.ctx.database.transaction() as session:
            await workers.heartbeat(
                session,
                worker_id=self.ctx.executor_id,
                pool_id=self.config.pool_id,
                kind=WORKER_KIND,
                capabilities=self.capabilities,
                state=state,
                reason=reason,
                active_sandboxes=await self._active_sandbox_count(session),
                heartbeat_interval_s=int(self.config.heartbeat_interval_s),
            )
        await self._publish_metrics()

    async def _active_sandbox_count(self, session: Any) -> int:
        return int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Sandbox)
                    .where(Sandbox.executor_id == self.ctx.executor_id, Sandbox.cleanup_state == CLEANUP_PENDING)
                )
            ).scalar_one()
        )

    async def _publish_metrics(self) -> None:
        async with self.ctx.database.session() as session:
            self.ctx.metrics.set_queue_depth(await runs.queue_depth(session))
            self.ctx.metrics.set_active_sandboxes(await self._active_sandbox_count(session))
            listed = await workers.list_workers(
                session, unhealthy_after_s=int(self.config.heartbeat_interval_s * 3), pool_id=self.config.pool_id
            )
        for worker in listed:
            self.ctx.metrics.set_heartbeat_age(worker.id, worker.heartbeat_age_seconds)

    # ------------------------------------------------------------------ outbox
    async def _keep_claim(
        self, message_id: str, claim_token: str, work: asyncio.Task[Any], lost: asyncio.Event
    ) -> None:
        """Heartbeat of a long handler: renew the outbox claim (``outbox.renew_claim``) every third of
        its lease. A lost claim (the lease ran out and another worker re-claimed the message, or it
        was completed) stops the handler: this worker must not finish or settle that message."""
        interval = max(1.0, self.config.outbox_lease_s / 3)
        while not work.done():
            await asyncio.sleep(interval)
            try:
                async with self.ctx.database.transaction() as session:
                    alive = await outbox.renew_claim(
                        session, message_id, claim_token, lease_seconds=self.config.outbox_lease_s
                    )
            except NotFoundError:
                alive = False
            except Exception as exc:  # a missed renewal is retried; the lease is three intervals long
                log.warning(
                    "outbox claim renewal failed", extra={"message_id": message_id, "error": type(exc).__name__}
                )
                continue
            if not alive:
                lost.set()
                work.cancel()
                return

    async def _dead_letter(self, message_id: str, claim_token: str, error: str) -> None:
        """Permanent failure: ``outbox.dead_letter`` (a lost claim leaves the message to its new owner)."""
        async with self.ctx.database.transaction() as session:
            if not await outbox.dead_letter(session, message_id, claim_token, error):
                log.info("outbox claim lost before dead-lettering", extra={"message_id": message_id})

    async def process_outbox(self, *, limit: int | None = None) -> PassReport:
        """Claim and handle one batch of messages. Returns counts of the batch.

        Starts the executor first: without its handlers every claimed message would be dead-lettered."""
        await self.start()
        report = PassReport()
        async with self.ctx.database.transaction() as session:
            claimed = await outbox.claim(
                session,
                worker_id=self.ctx.executor_id,
                limit=limit or self.config.outbox_batch,
                lease_seconds=self.config.outbox_lease_s,
                event_types=sorted(self.handlers),
            )
            batch = [(m.id, m.event_type, dict(m.payload or {}), m.claim_token, m.attempts) for m in claimed]
        for message_id, event_type, payload, token, attempts in batch:
            assert token is not None
            status = await self._handle_message(message_id, event_type, payload, token, attempts)
            if status == outbox.DONE:
                report.messages_done += 1
            elif status == outbox.DEAD:
                report.messages_dead += 1
            else:
                report.messages_failed += 1
        return report

    async def _handle_message(
        self, message_id: str, event_type: str, payload: dict[str, Any], token: str, attempts: int
    ) -> str:
        handler = self.handlers.get(event_type)
        if handler is None:
            log.warning("message has no handler", extra={"message_id": message_id, "event_type": event_type})
            await self._dead_letter(message_id, token, f"BugCloneError: no handler for event type {event_type}")
            return str(outbox.DEAD)
        lost = asyncio.Event()
        work: asyncio.Task[None] = asyncio.create_task(handler(payload))
        keeper = asyncio.create_task(self._keep_claim(message_id, token, work, lost))
        try:
            await work
        except BugCloneError as exc:
            log.warning(
                "message failed permanently",
                extra={"message_id": message_id, "event_type": event_type, "error": type(exc).__name__},
            )
            await self._dead_letter(message_id, token, error_text(exc))
            return str(outbox.DEAD)
        except asyncio.CancelledError:
            if not lost.is_set():
                raise
            log.warning(
                "outbox claim lost; the handler was stopped", extra={"message_id": message_id, "event_type": event_type}
            )
            return CLAIM_LOST
        except Exception as exc:
            delay = self.config.retry_delay(attempts)
            async with self.ctx.database.transaction() as session:
                status = await outbox.mark_failed(
                    session, message_id, error=error_text(exc), claim_token=token, retry_in_seconds=delay
                )
            log.info(
                "message will be retried" if status != outbox.DEAD else "message dead-lettered",
                extra={"message_id": message_id, "event_type": event_type, "error": type(exc).__name__},
            )
            return str(status)
        finally:
            if not work.done():
                work.cancel()
            keeper.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await keeper
        async with self.ctx.database.transaction() as session:
            if not await outbox.mark_done(session, message_id, claim_token=token):
                log.warning("outbox claim lost before completion", extra={"message_id": message_id})
                return CLAIM_LOST
        return str(outbox.DONE)

    # ------------------------------------------------------------------ runs
    async def claim_run(self, *, run_id: str | None = None) -> tuple[str, str] | None:
        async with self.ctx.database.transaction() as session:
            run = await runs.claim_next(
                session,
                worker_id=self.ctx.executor_id,
                lease_seconds=self.config.run_lease_s,
                kinds=sorted(SUPPORTED_KINDS, key=lambda k: k.value),
                run_id=run_id,
            )
            if run is None or run.claim_token is None:
                return None
            return run.id, run.claim_token

    async def drive_claimed(self, run_id: str, token: str) -> RunStatus | None:
        try:
            return await drive_run(self.ctx, run_id, token)
        except Exception:
            log.exception("run driver crashed", extra={"run_id": run_id})
            return None

    async def _fill_slots(self) -> int:
        started = 0
        while self.drive_runs and len(self._tasks) < self.config.concurrency and not self._stop.is_set():
            claim = await self.claim_run()
            if claim is None:
                break
            run_id, token = claim
            task = asyncio.create_task(self.drive_claimed(run_id, token), name=f"run-{run_id}")
            self._tasks[run_id] = task
            task.add_done_callback(functools.partial(self._run_done_callback, run_id))
            started += 1
        return started

    def _run_done_callback(self, run_id: str, _task: asyncio.Task[Any]) -> None:
        self._run_done(run_id)

    def _run_done(self, run_id: str) -> None:
        self._tasks.pop(run_id, None)
        self._wake.set()

    # ------------------------------------------------------------------ reaper
    async def reap(self) -> ReapReport:
        report = ReapReport()
        for step in (
            self._reap_sandboxes,
            self._reap_activities,
            self._reap_worker_leases,
            self._reap_approvals,
            self._resume_inputs,
        ):
            try:
                await step(report)
            except Exception as exc:
                report.errors.append(f"{step.__name__}: {type(exc).__name__}")
                log.warning("reaper step failed", extra={"step": step.__name__, "error": type(exc).__name__})
        return report

    async def _reap_sandboxes(self, report: ReapReport) -> None:
        try:
            runner = self.ctx.runner()
        except BackendUnavailableError:
            return
        try:
            receipts = await runner.reap_expired(now=_now())
        except BugCloneError as exc:
            report.errors.append(f"reap_expired: {exc.code.value if exc.code else type(exc).__name__}")
            receipts = []
        expired_ids = {r.runtime_id for r in receipts}
        for receipt in receipts:
            if not receipt.cleaned:
                self.ctx.metrics.cleanup_failed()
        report.sandboxes += len(receipts)
        now = _now()
        async with self.ctx.database.session() as session:
            rows = (
                await session.execute(
                    select(Sandbox.run_id, Sandbox.runtime_handle, Sandbox.expires_at, Run.status)
                    .join(Run, Run.id == Sandbox.run_id)
                    .where(
                        Sandbox.executor_id == self.ctx.executor_id,
                        Sandbox.cleanup_state.in_([CLEANUP_PENDING, CLEANUP_FAILED]),
                    )
                )
            ).all()
        by_run: dict[str, list[str]] = {}
        for run_id, runtime_id, expires_at, status in rows:
            if run_id in self._tasks:
                continue  # owned by a live driver of this process
            stale = status in RUN_TERMINAL or (_aware(expires_at) or now) <= now or runtime_id in expired_ids
            paused_or_idle = status in (RunStatus.WAITING_APPROVAL, RunStatus.WAITING_INPUT, RunStatus.RETRYING)
            if stale or paused_or_idle:
                by_run.setdefault(run_id, []).append(runtime_id)
        for run_id, runtime_ids in by_run.items():
            manager = SandboxManager(self.ctx, run_id, runner)
            for runtime_id in runtime_ids:
                await manager.cleanup(runtime_id, reason="reaper")
                report.sandboxes += 1
        await self._reap_lost_executors(runner, report)

    async def _reap_lost_executors(self, runner: Any, report: ReapReport) -> None:
        """Recorded sandboxes of other executors whose worker heartbeat lease expired (a killed worker
        cleans nothing up). A sandbox whose run is still leased by its executor is left alone."""
        now = _now()
        async with self.ctx.database.session() as session:
            rows = (
                await session.execute(
                    select(
                        Sandbox.run_id, Sandbox.runtime_handle, Sandbox.executor_id, Run.lease_owner, Run.lease_until
                    )
                    .join(Run, Run.id == Sandbox.run_id)
                    .where(
                        Sandbox.executor_id != self.ctx.executor_id,
                        Sandbox.cleanup_state.in_([CLEANUP_PENDING, CLEANUP_FAILED, CLEANUP_FOREIGN]),
                    )
                )
            ).all()
            lost = await lost_executors(
                session,
                {str(executor) for _, _, executor, _, _ in rows},
                unhealthy_after_s=float(self.config.heartbeat_interval_s) * 3,
                now=now,
            )
        by_run: dict[str, list[str]] = {}
        for run_id, runtime_id, executor, lease_owner, lease_until in rows:
            if executor not in lost:
                continue
            if lease_owner == executor and lease_until is not None and (_aware(lease_until) or now) > now:
                continue
            by_run.setdefault(run_id, []).append(runtime_id)
        for run_id, runtime_ids in by_run.items():
            manager = SandboxManager(self.ctx, run_id, runner)
            for runtime_id in runtime_ids:
                await manager.cleanup(runtime_id, reason="lost_executor")
                report.sandboxes += 1

    async def _reap_activities(self, report: ReapReport) -> None:
        async with self.ctx.database.transaction() as session:
            stale = await activities.expired(session, limit=200)
            for activity in stale:
                if activity.run_id in self._tasks and activity.worker_id == self.ctx.executor_id:
                    continue
                await activities.fail(session, activity.id, error="activity lease expired (worker lost)")
                report.activities += 1

    async def _reap_worker_leases(self, report: ReapReport) -> None:
        async with self.ctx.database.transaction() as session:
            result = await session.execute(
                update(WorkerLease)
                .where(WorkerLease.released_at.is_(None), WorkerLease.lease_until < _now())
                .values(released_at=_now())
                .execution_options(synchronize_session=False)
            )
            report.worker_leases += int(getattr(result, "rowcount", 0) or 0)

    async def _reap_approvals(self, report: ReapReport) -> None:
        """Runs waiting on an approval that expired or was rejected end in POLICY_DENIED."""
        async with self.ctx.database.session() as session:
            rows = (
                await session.execute(
                    select(Run.id, Approval)
                    .join(Approval, Approval.id == Run.pending_approval_id)
                    .where(Run.status == RunStatus.WAITING_APPROVAL)
                )
            ).all()
            decisions = [(run_id, approvals.effective_status(approval)) for run_id, approval in rows]
        for run_id, status in decisions:
            if status == ApprovalStatus.APPROVED:
                target, reason = RunStatus.PLANNING, "approval granted"
            elif status in (ApprovalStatus.EXPIRED, ApprovalStatus.REJECTED):
                target, reason = RunStatus.POLICY_DENIED, f"approval {status.value.lower()}"
            else:
                continue
            try:
                async with self.ctx.database.transaction() as session:
                    run = await runs.get_run(session, run_id, lock=True)
                    if run.status != RunStatus.WAITING_APPROVAL:
                        continue
                    await runs.transition(session, run_id, target, reason=reason, actor=self.ctx.executor_id)
                report.approvals += 1
            except (InvalidStateTransition, ConflictError) as exc:
                report.errors.append(f"approval:{run_id}:{type(exc).__name__}")
        if report.approvals:
            self.wake()

    async def _resume_inputs(self, report: ReapReport) -> None:
        """WAITING_INPUT runs resume once the case or its evidence changed after the pause."""
        async with self.ctx.database.session() as session:
            waiting = (
                await session.execute(select(Run.id, Run.case_id).where(Run.status == RunStatus.WAITING_INPUT))
            ).all()
            candidates: list[str] = []
            for run_id, case_id in waiting:
                paused_at = (
                    await session.execute(
                        select(func.max(RunEvent.occurred_at)).where(
                            RunEvent.run_id == run_id, RunEvent.state == RunStatus.WAITING_INPUT
                        )
                    )
                ).scalar_one_or_none()
                case_updated = (
                    await session.execute(select(Case.updated_at).where(Case.id == case_id))
                ).scalar_one_or_none()
                newest_link = (
                    await session.execute(
                        select(func.max(CaseArtifact.created_at)).where(CaseArtifact.case_id == case_id)
                    )
                ).scalar_one_or_none()
                pause = _aware(paused_at)
                changed = [_aware(t) for t in (case_updated, newest_link) if t is not None]
                if pause is not None and any(t is not None and t > pause for t in changed):
                    candidates.append(run_id)
        for run_id in candidates:
            try:
                async with self.ctx.database.transaction() as session:
                    run = await runs.get_run(session, run_id, lock=True)
                    if run.status != RunStatus.WAITING_INPUT:
                        continue
                    await runs.transition(
                        session, run_id, RunStatus.INGESTING, reason="new case input", actor=self.ctx.executor_id
                    )
                report.resumed_inputs += 1
            except (InvalidStateTransition, ConflictError) as exc:
                report.errors.append(f"input:{run_id}:{type(exc).__name__}")
        if report.resumed_inputs:
            self.wake()

    # ------------------------------------------------------------------ loops
    async def run_once(self, *, max_passes: int = 50) -> PassReport:
        """Drain: reap, then alternate outbox batches and runs until nothing is claimable.

        Runs are driven one at a time (``--once`` is for tests, cron and CI)."""
        await self.start()
        total = PassReport(reap=await self.reap())
        assert total.reap is not None
        total.reap.campaigns_scheduled = await self.tick_schedules()
        for _ in range(max_passes):
            batch = await self.process_outbox()
            total.messages_done += batch.messages_done
            total.messages_failed += batch.messages_failed
            total.messages_dead += batch.messages_dead
            claim = await self.claim_run() if self.drive_runs else None
            if claim is not None:
                status = await self.drive_claimed(*claim)
                total.runs.append({"run_id": claim[0], "status": status.value if status else None})
            if claim is None and batch.messages_done + batch.messages_failed + batch.messages_dead == 0:
                break
        await self.heartbeat()
        return total

    async def _heartbeat_loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.heartbeat()
            except Exception as exc:
                log.warning("heartbeat failed", extra={"error": type(exc).__name__})
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=self.config.heartbeat_interval_s)

    async def tick_schedules(self) -> int:
        """Fire due discovery schedules (each creates a pre-approved campaign whose start event the
        discovery plug-in consumes). Errors are logged; the next tick tries again."""
        try:
            created = await fire_due_schedules(self.ctx)
        except Exception as exc:
            log.warning("discovery schedule tick failed", extra={"error": type(exc).__name__})
            return 0
        if created:
            self.wake()
        return len(created)

    async def _schedule_loop(self) -> None:
        while not self._stop.is_set():
            await self.tick_schedules()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=max(1.0, self.config.schedule_interval_s))

    async def _reaper_loop(self) -> None:
        while not self._stop.is_set():
            report = await self.reap()
            if any((report.sandboxes, report.activities, report.approvals, report.resumed_inputs)):
                log.info("reaper pass", extra=report.as_dict())
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=self.config.reaper_interval_s)

    async def run_forever(self) -> None:
        await self.start()
        if self.config.metrics_port:
            self.ctx.metrics.serve(self.config.metrics_port, self.config.metrics_host)
        background = [
            asyncio.create_task(self._heartbeat_loop(), name="heartbeat"),
            asyncio.create_task(self._reaper_loop(), name="reaper"),
            asyncio.create_task(self._schedule_loop(), name="schedules"),
        ]
        try:
            while not self._stop.is_set():
                self._wake.clear()
                busy = False
                try:
                    batch = await self.process_outbox()
                    busy = (batch.messages_done + batch.messages_failed + batch.messages_dead) > 0
                    busy = (await self._fill_slots()) > 0 or busy
                except Exception as exc:
                    log.warning("executor loop error", extra={"error": type(exc).__name__})
                if busy:
                    continue
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), timeout=self.config.poll_interval_s)
        finally:
            for task in background:
                task.cancel()
            await self._drain_runs()
            with contextlib.suppress(Exception):
                await self.heartbeat(state="draining", reason="worker stopping")

    async def _drain_runs(self) -> None:
        """On shutdown, stop run tasks; their drivers clean up sandboxes and keep the run claimable."""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def install_signal_handlers(self) -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError, RuntimeError, ValueError):
                loop.add_signal_handler(sig, self.stop)


class InstanceLock:
    """One worker process per executor id and home: sandboxes, activity leases and the reaper are
    scoped to the executor id, so two processes sharing one would trample each other."""

    def __init__(self, home: Path, executor_id: str) -> None:
        safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in executor_id)[:120]
        self.path = home / "locks" / f"worker-{safe}.lock"
        self._fd: int | None = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            raise ConflictError(
                "another worker with this executor id is already running",
                details={"remediation": "stop it or set BUGCLONE_WORKER_ID to a different id"},
            ) from exc
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode("ascii"))
        self._fd = fd

    def release(self) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        with contextlib.suppress(OSError):
            if sys.platform == "win32":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    def __enter__(self) -> InstanceLock:
        self.acquire()
        return self

    def __exit__(self, *_: object) -> None:
        self.release()


async def run_worker(ctx: WorkerContext, *, once: bool = False) -> PassReport | None:
    with InstanceLock(ctx.home, ctx.executor_id):
        executor = LocalExecutor(ctx)
        if once:
            return await executor.run_once()
        executor.install_signal_handlers()
        await executor.run_forever()
        return None


__all__ = ["InstanceLock", "LocalExecutor", "PassReport", "ReapReport", "run_worker"]
