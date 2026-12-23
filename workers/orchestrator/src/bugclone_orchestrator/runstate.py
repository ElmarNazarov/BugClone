# SPDX-License-Identifier: Apache-2.0
"""A claimed run as seen by its driver: lease, cooperative cancellation, budgets, events.

Every database write goes through ``bugclone_api.services.runs`` in its own short transaction, so a
crash at any point leaves a consistent run that another worker can claim once the lease expires
(NFR-12). ``checkpoint()`` is called between steps: it charges elapsed wall-clock time to the
``wall_seconds`` budget, honours cancellation requests and stops when the lease moved elsewhere.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select

from bugclone_api.db.models import Run, RunEvent
from bugclone_api.services import runs
from bugclone_domain.enums import RunEventType, RunStatus, Stage, Verdict
from bugclone_domain.state import RUN_TERMINAL
from bugclone_orchestrator.logs import get_logger
from bugclone_orchestrator.signals import LeaseLost, RunCancelled

log = get_logger("run")


@dataclass(frozen=True)
class RunView:
    """Immutable copy of the run row (ORM objects never outlive their session)."""

    id: str
    project_id: str
    case_id: str
    run_spec_id: str
    kind: Any
    profile: Any
    data_mode: Any
    status: RunStatus
    verdict: Verdict | None
    parent_run_id: str | None
    capsule_id: str | None
    created_by: str
    created_at: datetime
    started_at: datetime | None
    cancel_requested_at: datetime | None
    pending_approval_id: str | None
    claim_token: str | None
    reference_signature: dict[str, Any] | None
    report: dict[str, Any] | None

    @classmethod
    def of(cls, run: Run) -> RunView:
        return cls(
            id=run.id,
            project_id=run.project_id,
            case_id=run.case_id,
            run_spec_id=run.run_spec_id,
            kind=run.kind,
            profile=run.profile,
            data_mode=run.data_mode,
            status=run.status,
            verdict=run.verdict,
            parent_run_id=run.parent_run_id,
            capsule_id=run.capsule_id,
            created_by=run.created_by,
            created_at=run.created_at,
            started_at=run.started_at,
            cancel_requested_at=run.cancel_requested_at,
            pending_approval_id=run.pending_approval_id,
            claim_token=run.claim_token,
            reference_signature=dict(run.reference_signature) if run.reference_signature else None,
            report=dict(run.report) if run.report else None,
        )


class RunHandle:
    def __init__(self, ctx: Any, run_id: str, claim_token: str) -> None:
        self.ctx = ctx
        self.run_id = run_id
        self.claim_token = claim_token
        self.cancel_event = asyncio.Event()
        self.lost = False
        self._charged_at = time.monotonic()
        self._renewal: asyncio.Task[None] | None = None
        self.current_stage: Stage | None = None

    # ------------------------------------------------------------------ lease
    def start_lease_renewal(self, on_renew: Any | None = None) -> None:
        self._renewal = asyncio.create_task(self._renew_loop(on_renew))

    async def stop_lease_renewal(self) -> None:
        task, self._renewal = self._renewal, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def _renew_loop(self, on_renew: Any | None) -> None:
        interval = max(1.0, self.ctx.config.run_lease_s / 3)
        failures = 0
        last_renewed = time.monotonic()
        while True:
            await asyncio.sleep(interval)
            try:
                async with self.ctx.database.transaction() as session:
                    ok = await runs.renew_lease(
                        session, self.run_id, claim_token=self.claim_token, lease_seconds=self.ctx.config.run_lease_s
                    )
                failures = 0
                if ok:
                    last_renewed = time.monotonic()
            except Exception as exc:
                failures += 1
                log.warning("run lease renewal failed", extra={"run_id": self.run_id, "error": type(exc).__name__})
                if failures * interval < self.ctx.config.run_lease_s * 0.8:
                    continue
                ok = False
            if not ok:
                # Whether renewals stalled (this loop was blocked) or another driver claimed a live run.
                log.warning(
                    "run lease refused: another driver owns the run",
                    extra={
                        "run_id": self.run_id,
                        "since_last_renewal_s": round(time.monotonic() - last_renewed, 1),
                        "lease_s": self.ctx.config.run_lease_s,
                    },
                )
                self.lost = True
                self.cancel_event.set()
                return
            if on_renew is not None:
                with contextlib.suppress(Exception):
                    await on_renew()

    async def release(self, *, delay_s: float = 0.0) -> None:
        with contextlib.suppress(Exception):
            async with self.ctx.database.transaction() as session:
                await runs.release_lease(session, self.run_id, claim_token=self.claim_token, delay_seconds=delay_s)

    # ------------------------------------------------------------------ reads
    async def view(self) -> RunView:
        async with self.ctx.database.session() as session:
            return RunView.of(await runs.get_run(session, self.run_id))

    async def retry_count(self) -> int:
        async with self.ctx.database.session() as session:
            count = (
                await session.execute(
                    select(func.count())
                    .select_from(RunEvent)
                    .where(
                        RunEvent.run_id == self.run_id,
                        RunEvent.event_type == RunEventType.STATUS_CHANGED,
                        RunEvent.state == RunStatus.RETRYING,
                    )
                )
            ).scalar_one()
        return int(count)

    # ------------------------------------------------------------------ checkpoints
    async def checkpoint(self) -> None:
        """Stop on lost lease or cancellation; charge wall-clock time to the run budget."""
        if self.lost:
            raise LeaseLost(self.run_id)
        view = await self.view()
        if view.claim_token != self.claim_token:
            self.lost = True
            raise LeaseLost(self.run_id)
        if view.status == RunStatus.CANCELLING or view.cancel_requested_at is not None or self.cancel_event.is_set():
            raise RunCancelled("cancellation requested")
        await self.charge_wall_time()

    async def charge_wall_time(self) -> None:
        now = time.monotonic()
        elapsed = now - self._charged_at
        if elapsed < 1.0:
            return
        self._charged_at = now
        async with self.ctx.database.transaction() as session:
            await runs.reserve_usage(session, self.run_id, runs.USAGE_WALL_SECONDS, float(int(elapsed)))

    async def reserve(self, metric: str, amount: float = 1.0) -> None:
        async with self.ctx.database.transaction() as session:
            await runs.reserve_usage(session, self.run_id, metric, amount)

    # ------------------------------------------------------------------ writes
    async def transition(
        self,
        target: RunStatus,
        *,
        reason: str,
        stage: Stage | None = None,
        verdict: Verdict | None = None,
        waiting_reason: str | None = None,
        pending_approval_id: str | None = None,
    ) -> RunStatus:
        async with self.ctx.database.transaction() as session:
            run = await runs.get_run(session, self.run_id)
            if run.status == target:
                return target
            await runs.transition(
                session,
                self.run_id,
                target,
                reason=reason,
                stage=stage,
                verdict=verdict,
                waiting_reason=waiting_reason,
                pending_approval_id=pending_approval_id,
                actor=self.ctx.executor_id,
            )
        log.info("run status changed", extra={"run_id": self.run_id, "status": target.value, "reason": reason[:200]})
        return target

    async def ensure_status(self, target: RunStatus, *, reason: str) -> None:
        """Move to ``target`` when not already there (resumed workflows replay their transitions)."""
        view = await self.view()
        if view.status != target and view.status not in RUN_TERMINAL:
            await self.transition(target, reason=reason)

    async def stage(self, stage: Stage, detail: str | None = None) -> None:
        self.current_stage = stage
        async with self.ctx.database.transaction() as session:
            await runs.stage_started(session, self.run_id, stage, detail=detail)

    async def progress(self, stage: Stage, done: int, total: int | None = None, message: str | None = None) -> None:
        async with self.ctx.database.transaction() as session:
            await runs.update_progress(session, self.run_id, stage=stage, done=done, total=total, message=message)

    async def event(self, event_type: RunEventType, payload: dict[str, Any], *, stage: Stage | None = None) -> None:
        async with self.ctx.database.transaction() as session:
            run = await runs.get_run(session, self.run_id)
            await runs.append_event(
                session, self.run_id, event_type, stage=stage or self.current_stage, state=run.status, payload=payload
            )
