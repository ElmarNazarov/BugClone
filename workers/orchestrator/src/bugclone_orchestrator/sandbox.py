# SPDX-License-Identifier: Apache-2.0
"""Sandbox lifecycle of one run: provision once, reuse after a restart, always clean up (NFR-13).

* Each provisioned sandbox is recorded in ``sandboxes`` (runtime handle, executor, expiry) and, when
  the worker is registered, leased in ``worker_leases`` (resource ``sandbox``).
* Provisioning is an activity keyed by the sandbox generation of the run (``provision:<n>``): a
  resumed worker first reuses a READY sandbox of the run, cleans up stale ones and orphans left by a
  crash between ``docker compose up`` and the database insert, then provisions generation ``n+1``.
* ``cleanup_all`` is idempotent and bounded by ``cleanup_timeout_s``; failures are recorded on the
  row and counted (``bugclone_cleanup_failures_total``); the reaper retries expired sandboxes.
* Reaping is executor-scoped: a sandbox of another executor is touched only once that executor is
  *lost*, i.e. its worker heartbeat (the worker lease) is older than the unhealthy limit
  (:func:`lost_executors`, the same rule as ``GET /workers``). The worker that takes over the run of a
  lost executor removes that executor's sandboxes of the run at once; the reaper removes the rest.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update

from bugclone_api.db.models import Sandbox, Worker, WorkerLease
from bugclone_domain.enums import SandboxState
from bugclone_domain.errors import BugCloneError, NotFoundError
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import ApprovedLaunchManifest, LeaseToken, RuntimeRef
from bugclone_orchestrator.logs import get_logger

log = get_logger("sandbox")

CLEANUP_PENDING = "PENDING"
CLEANUP_DONE = "CLEANED"
CLEANUP_FAILED = "FAILED"
CLEANUP_FOREIGN = "FOREIGN"
LEASE_RESOURCE = "sandbox"
REUSE_MARGIN_S = 120


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class SandboxHandle:
    runtime_id: str
    status: SandboxState
    expires_at: datetime
    manifest_id: str


async def _worker_registered(session: Any, worker_id: str) -> bool:
    return (await session.get(Worker, worker_id)) is not None


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


async def lost_executors(
    session: Any, executor_ids: set[str], *, unhealthy_after_s: float, now: datetime | None = None
) -> set[str]:
    """The executors of ``executor_ids`` whose worker heartbeat lease has expired: no heartbeat for
    longer than ``max(unhealthy_after_s, 3 * heartbeat_interval_s)`` (``services.workers`` rule).

    An executor without a worker row is not reported: nothing proves that it is gone, so its
    sandboxes are left to their own TTL."""
    if not executor_ids:
        return set()
    moment = now or _now()
    rows = await session.execute(
        select(Worker.id, Worker.last_heartbeat_at, Worker.heartbeat_interval_s).where(
            Worker.id.in_(sorted(executor_ids))
        )
    )
    lost: set[str] = set()
    for worker_id, last_heartbeat, interval in rows.all():
        limit = max(float(unhealthy_after_s), float(interval or 0) * 3)
        if (moment - _aware(last_heartbeat)).total_seconds() > limit:
            lost.add(str(worker_id))
    return lost


class SandboxManager:
    def __init__(self, ctx: Any, run_id: str, runner: Any) -> None:
        self.ctx = ctx
        self.run_id = run_id
        self.runner = runner
        self.held: dict[str, SandboxHandle] = {}

    # ------------------------------------------------------------------ acquire
    async def acquire(self, approved: ApprovedLaunchManifest, *, snapshot_dir: Path | None) -> RuntimeRef:
        manifest_id = approved.manifest.manifest_id
        reused = await self._reuse(manifest_id)
        if reused is not None:
            return reused
        await self._clean_orphans()
        async with self.ctx.database.session() as session:
            generation = int(
                (
                    await session.execute(
                        select(func.count()).select_from(Sandbox).where(Sandbox.run_id == self.run_id)
                    )
                ).scalar_one()
            )
        key = f"provision:{generation + 1}"

        async def provision() -> RuntimeRef:
            ttl = approved.manifest.runtime.ttl_seconds
            lease = LeaseToken(
                lease_id=new_id(), holder=self.ctx.executor_id, expires_at=_now() + timedelta(seconds=ttl)
            )
            ref: RuntimeRef = await self.runner.provision(approved, lease, snapshot_dir=snapshot_dir)
            await self._record(ref)
            return ref

        ref = await self.ctx.activity(self.run_id, key, provision, result_type=RuntimeRef)
        self.held[ref.runtime_id] = SandboxHandle(ref.runtime_id, ref.status, ref.expires_at, manifest_id)
        self.ctx.metrics.set_active_sandboxes(len(self.held))
        return ref

    async def _reuse(self, manifest_id: str) -> RuntimeRef | None:
        async with self.ctx.database.session() as session:
            rows = (
                (
                    await session.execute(
                        select(Sandbox).where(Sandbox.run_id == self.run_id, Sandbox.cleanup_state == CLEANUP_PENDING)
                    )
                )
                .scalars()
                .all()
            )
            pending = [(r.id, r.runtime_handle, r.executor_id) for r in rows]
            foreign = {executor for _, _, executor in pending if executor != self.ctx.executor_id}
            lost = await lost_executors(session, foreign, unhealthy_after_s=self._unhealthy_after_s())
        for row_id, runtime_id, executor in pending:
            if executor != self.ctx.executor_id:
                if executor in lost:
                    # This worker took the run over from a lost executor: nobody else will clean up.
                    log.info(
                        "removing a lost executor's sandbox", extra={"run_id": self.run_id, "runtime_id": runtime_id}
                    )
                    await self.cleanup(runtime_id, reason="lost_executor")
                    continue
                # A live executor's sandbox: its own reaper owns it (executor-scoped reaping).
                await self._mark(row_id, CLEANUP_FOREIGN, [f"owned by executor {executor[:60]}"])
                continue
            try:
                ref: RuntimeRef = self.runner.runtime_ref(runtime_id)
                record_manifest = self._manifest_id_of(runtime_id)
            except (NotFoundError, BugCloneError, OSError, ValueError):
                await self._mark(row_id, CLEANUP_DONE, ["sandbox state no longer present"])
                continue
            fresh = ref.expires_at > _now() + timedelta(seconds=REUSE_MARGIN_S)
            if ref.status == SandboxState.READY and fresh and record_manifest == manifest_id:
                self.held[runtime_id] = SandboxHandle(runtime_id, ref.status, ref.expires_at, manifest_id)
                await self.renew_all()
                self.ctx.metrics.set_active_sandboxes(len(self.held))
                log.info("reusing sandbox after resume", extra={"run_id": self.run_id, "runtime_id": runtime_id})
                return ref
            await self.cleanup(runtime_id, reason="stale_on_resume")
        return None

    def _unhealthy_after_s(self) -> float:
        return float(self.ctx.config.heartbeat_interval_s) * 3

    def _manifest_id_of(self, runtime_id: str) -> str | None:
        record = getattr(self.runner, "_record", None)
        if record is None:
            return None
        return str(record(runtime_id).manifest.manifest_id)

    async def _clean_orphans(self) -> None:
        """Sandboxes of this run created by this executor but never recorded (crash window)."""
        try:
            from bugclone_runner.sandbox_state import list_records
        except ImportError:  # pragma: no cover - runner always installed in the workspace
            return
        home = getattr(self.runner, "home", None)
        if home is None:
            return
        records = await asyncio.to_thread(list_records, Path(home))
        async with self.ctx.database.session() as session:
            known = set(
                (await session.execute(select(Sandbox.runtime_handle).where(Sandbox.run_id == self.run_id)))
                .scalars()
                .all()
            )
        for record in records:
            if record.run_id != self.run_id or record.executor_id != self.ctx.executor_id:
                continue
            if record.runtime_id in known or record.status in (SandboxState.CLEANED,):
                continue
            log.info("cleaning orphan sandbox", extra={"run_id": self.run_id, "runtime_id": record.runtime_id})
            with contextlib.suppress(Exception):
                await self._runner_cleanup(record.runtime_id, "orphan_after_crash")

    async def _record(self, ref: RuntimeRef) -> None:
        async with self.ctx.database.transaction() as session:
            session.add(
                Sandbox(
                    id=new_id(),
                    run_id=self.run_id,
                    executor_id=self.ctx.executor_id,
                    runtime_handle=ref.runtime_id,
                    network_handle=ref.network_name,
                    state=ref.status,
                    cleanup_state=CLEANUP_PENDING,
                    cleanup_errors=[],
                    expires_at=ref.expires_at,
                )
            )
            if await _worker_registered(session, self.ctx.executor_id):
                session.add(
                    WorkerLease(
                        id=new_id(),
                        worker_id=self.ctx.executor_id,
                        resource_type=LEASE_RESOURCE,
                        resource_id=ref.runtime_id,
                        lease_until=ref.expires_at,
                    )
                )

    async def _mark(self, row_id: str, cleanup_state: str, errors: list[str]) -> None:
        async with self.ctx.database.transaction() as session:
            row = await session.get(Sandbox, row_id)
            if row is None:
                return
            row.cleanup_state = cleanup_state
            row.cleanup_errors = [e[:300] for e in errors][:20]
            if cleanup_state == CLEANUP_DONE:
                row.state = SandboxState.CLEANED
            elif cleanup_state == CLEANUP_FAILED:
                row.state = SandboxState.CLEANUP_FAILED
            await session.execute(
                update(WorkerLease)
                .where(
                    WorkerLease.resource_type == LEASE_RESOURCE,
                    WorkerLease.resource_id == row.runtime_handle,
                    WorkerLease.released_at.is_(None),
                )
                .values(released_at=_now())
            )

    # ------------------------------------------------------------------ leases
    async def renew_all(self) -> None:
        """Renew the runner lease of held sandboxes (same lease id, later expiry) and mirror the
        sandbox expiry into ``sandboxes``/``worker_leases``. The runner keeps the sandbox TTL fixed
        at provisioning (``runtime.ttl_seconds``), so a run never outlives it (see README)."""
        for runtime_id, handle in list(self.held.items()):
            try:
                ttl = self._ttl(runtime_id)
                lease = LeaseToken(
                    lease_id=self._lease_id(runtime_id) or new_id(),
                    holder=self.ctx.executor_id,
                    expires_at=_now() + timedelta(seconds=ttl),
                )
                ref: RuntimeRef = await self.runner.renew_lease(runtime_id, lease)
            except Exception as exc:
                log.warning(
                    "sandbox lease renewal failed", extra={"runtime_id": runtime_id, "error": type(exc).__name__}
                )
                continue
            self.held[runtime_id] = SandboxHandle(runtime_id, ref.status, ref.expires_at, handle.manifest_id)
            async with self.ctx.database.transaction() as session:
                await session.execute(
                    update(Sandbox)
                    .where(Sandbox.run_id == self.run_id, Sandbox.runtime_handle == runtime_id)
                    .values(expires_at=ref.expires_at)
                )
                await session.execute(
                    update(WorkerLease)
                    .where(
                        WorkerLease.resource_type == LEASE_RESOURCE,
                        WorkerLease.resource_id == runtime_id,
                        WorkerLease.released_at.is_(None),
                    )
                    .values(lease_until=ref.expires_at)
                )

    def _lease_id(self, runtime_id: str) -> str | None:
        record = getattr(self.runner, "_record", None)
        if record is None:
            return None
        with contextlib.suppress(Exception):
            lease = record(runtime_id).lease
            return None if lease is None else str(lease.lease_id)
        return None

    def _ttl(self, runtime_id: str) -> int:
        record = getattr(self.runner, "_record", None)
        if record is not None:
            with contextlib.suppress(Exception):
                return int(record(runtime_id).manifest.runtime.ttl_seconds)
        return 1800

    # ------------------------------------------------------------------ cleanup
    async def _runner_cleanup(self, runtime_id: str, reason: str) -> Any:
        return await asyncio.wait_for(
            asyncio.shield(self.runner.cleanup(runtime_id, reason)), timeout=self.ctx.config.cleanup_timeout_s
        )

    async def cleanup(self, runtime_id: str, *, reason: str) -> bool:
        errors: list[str] = []
        cleaned = False
        try:
            receipt = await self._runner_cleanup(runtime_id, reason)
            cleaned = bool(getattr(receipt, "cleaned", False))
            errors = [str(e) for e in getattr(receipt, "errors", [])]
        except TimeoutError:
            errors = [f"cleanup exceeded {self.ctx.config.cleanup_timeout_s:.0f}s"]
        except NotFoundError:
            cleaned = True
        except Exception as exc:
            errors = [type(exc).__name__]
        self.held.pop(runtime_id, None)
        self.ctx.metrics.set_active_sandboxes(len(self.held))
        if not cleaned:
            self.ctx.metrics.cleanup_failed()
            log.warning("sandbox cleanup failed", extra={"run_id": self.run_id, "runtime_id": runtime_id})
        async with self.ctx.database.session() as session:
            rows = (
                await session.execute(
                    select(Sandbox.id).where(Sandbox.run_id == self.run_id, Sandbox.runtime_handle == runtime_id)
                )
            ).scalars()
            ids = list(rows)
        for row_id in ids:
            await self._mark(row_id, CLEANUP_DONE if cleaned else CLEANUP_FAILED, errors)
        return cleaned

    async def cleanup_all(self, *, reason: str) -> list[str]:
        """Clean every sandbox of the run (held or recorded); returns runtime ids that failed."""
        async with self.ctx.database.session() as session:
            recorded = list(
                (
                    await session.execute(
                        select(Sandbox.runtime_handle).where(
                            Sandbox.run_id == self.run_id,
                            Sandbox.cleanup_state.in_([CLEANUP_PENDING, CLEANUP_FAILED]),
                            Sandbox.executor_id == self.ctx.executor_id,
                        )
                    )
                ).scalars()
            )
        failed: list[str] = []
        for runtime_id in sorted(set(recorded) | set(self.held)):
            if not await self.cleanup(runtime_id, reason=reason):
                failed.append(runtime_id)
        await self._clean_orphans()
        return failed
