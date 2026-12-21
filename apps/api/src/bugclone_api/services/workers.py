# SPDX-License-Identifier: Apache-2.0
"""Worker registry, heartbeats and pool health (FR-43, NFR-04)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Worker, WorkerLease, WorkerPool
from bugclone_api.services._common import sanitize_text, utcnow
from bugclone_api.services.runs import queue_depth
from bugclone_domain.errors import NotFoundError, ValidationFailedError
from bugclone_domain.models.api import WorkerOut, WorkerPoolOut

WORKER_STATES = ("healthy", "degraded", "unhealthy", "draining")


async def ensure_pool(session: AsyncSession, pool_id: str, *, kind: str = "local", capacity: int = 2) -> WorkerPool:
    pool = await session.get(WorkerPool, pool_id)
    if pool is None:
        pool = WorkerPool(id=pool_id[:100], kind=kind[:32], capacity=capacity, labels={})
        session.add(pool)
        await session.flush()
    return pool


async def heartbeat(
    session: AsyncSession,
    *,
    worker_id: str,
    pool_id: str,
    kind: str,
    capabilities: list[str],
    state: str = "healthy",
    reason: str | None = None,
    active_sandboxes: int = 0,
    heartbeat_interval_s: int = 15,
) -> Worker:
    """Register on first heartbeat, update afterwards (called by workers, never by routes)."""
    if state not in WORKER_STATES:
        raise ValidationFailedError(f"invalid worker state {state!r}")
    await ensure_pool(session, pool_id, kind=kind)
    now = utcnow()
    worker = await session.get(Worker, worker_id, populate_existing=True)
    if worker is None:
        worker = Worker(
            id=worker_id[:200],
            pool_id=pool_id,
            kind=kind[:32],
            capabilities=sorted(set(capabilities))[:100],
            state=state,
            reason=sanitize_text(reason) if reason else None,
            active_sandboxes=active_sandboxes,
            heartbeat_interval_s=heartbeat_interval_s,
            last_heartbeat_at=now,
        )
        session.add(worker)
    else:
        worker.pool_id = pool_id
        worker.kind = kind[:32]
        worker.capabilities = sorted(set(capabilities))[:100]
        worker.state = state
        worker.reason = sanitize_text(reason) if reason else None
        worker.active_sandboxes = active_sandboxes
        worker.heartbeat_interval_s = heartbeat_interval_s
        worker.last_heartbeat_at = now
    await session.flush()
    return worker


def _effective_state(worker: Worker, now: datetime, unhealthy_after_s: int) -> tuple[str, str | None, float]:
    age = max(0.0, (now - worker.last_heartbeat_at).total_seconds())
    limit = max(unhealthy_after_s, worker.heartbeat_interval_s * 3)
    if age > limit:
        return "unhealthy", f"no heartbeat for {int(age)}s", age
    return worker.state, worker.reason, age


async def _active_leases(session: AsyncSession, now: datetime) -> dict[str, int]:
    rows = await session.execute(
        select(WorkerLease.worker_id, func.count())
        .where(WorkerLease.released_at.is_(None), WorkerLease.lease_until > now)
        .group_by(WorkerLease.worker_id)
    )
    return {worker_id: int(count) for worker_id, count in rows.all()}


async def list_workers(session: AsyncSession, *, unhealthy_after_s: int, pool_id: str | None = None) -> list[WorkerOut]:
    now = utcnow()
    stmt = select(Worker).order_by(Worker.pool_id, Worker.id)
    if pool_id is not None:
        stmt = stmt.where(Worker.pool_id == pool_id)
    leases = await _active_leases(session, now)
    out: list[WorkerOut] = []
    for worker in (await session.execute(stmt)).scalars():
        state, reason, age = _effective_state(worker, now, unhealthy_after_s)
        out.append(
            WorkerOut(
                id=worker.id,
                pool=worker.pool_id,
                kind=worker.kind,
                capabilities=list(worker.capabilities),
                state=state,  # type: ignore[arg-type]
                heartbeat_age_seconds=round(age, 3),
                active_sandboxes=worker.active_sandboxes,
                active_leases=leases.get(worker.id, 0),
                reason=reason,
            )
        )
    return out


async def list_pools(session: AsyncSession, *, unhealthy_after_s: int) -> list[WorkerPoolOut]:
    pools = (await session.execute(select(WorkerPool).order_by(WorkerPool.id))).scalars().all()
    workers = await list_workers(session, unhealthy_after_s=unhealthy_after_s)
    depth = await queue_depth(session)
    return [
        WorkerPoolOut(
            pool_id=pool.id,
            workers=[w for w in workers if w.pool == pool.id],
            queue_depth=depth,
            capacity=pool.capacity,
        )
        for pool in pools
    ]


async def pool_health(session: AsyncSession, pool_id: str, *, unhealthy_after_s: int) -> WorkerPoolOut:
    pool = await session.get(WorkerPool, pool_id)
    if pool is None:
        raise NotFoundError("worker pool not found")
    return WorkerPoolOut(
        pool_id=pool.id,
        workers=await list_workers(session, unhealthy_after_s=unhealthy_after_s, pool_id=pool.id),
        queue_depth=await queue_depth(session),
        capacity=pool.capacity,
    )


async def healthy_worker_count(session: AsyncSession, *, unhealthy_after_s: int) -> int:
    return sum(1 for w in await list_workers(session, unhealthy_after_s=unhealthy_after_s) if w.state == "healthy")
