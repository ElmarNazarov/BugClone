"""Prometheus metrics (NFR-16). Each app instance owns a registry, so tests can build many apps."""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import OutboxMessage, Run
from bugclone_api.services import outbox, workers
from bugclone_domain.enums import RunStatus
from bugclone_domain.state import RUN_TERMINAL

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"


class ApiMetrics:
    def __init__(self) -> None:
        self.registry = CollectorRegistry(auto_describe=True)
        self.requests = Counter(
            "bugclone_http_requests",
            "HTTP requests by method, route template and status",
            ["method", "route", "status"],
            registry=self.registry,
        )
        self.latency = Histogram(
            "bugclone_http_request_duration_seconds",
            "HTTP request latency by method and route template",
            ["method", "route"],
            buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
            registry=self.registry,
        )
        self.runs_by_status = Gauge(
            "bugclone_runs", "Runs by status (non-terminal statuses only)", ["status"], registry=self.registry
        )
        self.outbox_pending = Gauge("bugclone_outbox_pending", "Pending outbox messages", registry=self.registry)
        self.outbox_dead = Gauge("bugclone_outbox_dead", "Dead-lettered outbox messages", registry=self.registry)
        self.workers_healthy = Gauge("bugclone_workers_healthy", "Healthy workers", registry=self.registry)
        self.denials = Counter(
            "bugclone_authz_denials", "Authorization denials by error code", ["code"], registry=self.registry
        )
        self.rate_limited = Counter("bugclone_rate_limited", "Requests rejected by rate limits", registry=self.registry)

    def observe_request(self, method: str, route: str, status: int, seconds: float) -> None:
        self.requests.labels(method, route, str(status)).inc()
        self.latency.labels(method, route).observe(seconds)

    async def refresh(self, session: AsyncSession, *, unhealthy_after_s: int) -> None:
        rows = await session.execute(
            select(Run.status, func.count()).where(Run.status.not_in(list(RUN_TERMINAL))).group_by(Run.status)
        )
        counts = {status: 0 for status in RunStatus if status not in RUN_TERMINAL}
        for status, count in rows.all():
            counts[status] = int(count)
        for status, count in counts.items():
            self.runs_by_status.labels(status.value).set(count)
        self.outbox_pending.set(await outbox.pending_count(session))
        dead = await session.execute(
            select(func.count()).select_from(OutboxMessage).where(OutboxMessage.status == outbox.DEAD)
        )
        self.outbox_dead.set(int(dead.scalar_one()))
        self.workers_healthy.set(await workers.healthy_worker_count(session, unhealthy_after_s=unhealthy_after_s))

    def render(self) -> bytes:
        return generate_latest(self.registry)
