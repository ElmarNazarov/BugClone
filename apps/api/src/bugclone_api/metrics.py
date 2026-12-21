# SPDX-License-Identifier: Apache-2.0
"""Prometheus metrics (NFR-16). Each app instance owns a registry, so tests can build many apps.

Names follow GAP-03 / DEC-013 (``docs/operator-guide.md``). The API serves the deployment-wide facts it
reads from the metadata database under the same names the worker uses (``bugclone_queue_depth``,
``bugclone_worker_heartbeat_age_seconds{worker_id}``), so dashboards and alerts work whichever job is
scraped; ``max``/``max by (worker_id)`` in the alert rules de-duplicates the two sources. API-only metrics
keep their own names; the run gauge is ``bugclone_runs_in_progress{status}`` so it never shares the
``bugclone_runs`` family with the worker's ``bugclone_runs_total{outcome,profile}`` counter. Counters are
exposed with the ``_total`` suffix. Case, run and project ids are never labels.
"""

from __future__ import annotations

import asyncio
import hmac
from pathlib import Path

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import OutboxMessage, Run
from bugclone_api.services import outbox, runs, workers
from bugclone_domain.enums import RunStatus
from bugclone_domain.state import RUN_TERMINAL

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
#: Shortest accepted scrape token (``BUGCLONE_METRICS_TOKEN`` / ``BUGCLONE_METRICS_TOKEN_FILE``).
MIN_SCRAPE_TOKEN_CHARS = 32
MAX_SCRAPE_TOKEN_BYTES = 4096


def _read_token_file(path: Path) -> bytes | None:
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_SCRAPE_TOKEN_BYTES + 1)
    except OSError:
        return None
    token = data.strip()
    if len(data) > MAX_SCRAPE_TOKEN_BYTES or len(token) < MIN_SCRAPE_TOKEN_CHARS:
        return None
    return token


async def scrape_token(inline: str | None, file: Path | None) -> bytes | None:
    """The configured scrape token (the file is re-read on each scrape, so rotation needs no restart).
    An unreadable or too short file disables token scraping rather than accepting a weak token."""
    if inline:
        return inline.encode("utf-8")
    if file is not None:
        return await asyncio.to_thread(_read_token_file, file)
    return None


def scrape_token_matches(authorization: str | None, expected: bytes | None) -> bool:
    """Constant-time comparison of ``Authorization: Bearer <token>`` with the scrape token."""
    if expected is None or not authorization:
        return False
    scheme, _, presented = authorization.partition(" ")
    if scheme.lower() != "bearer" or not presented:
        return False
    return hmac.compare_digest(presented.strip().encode("utf-8"), expected)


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
            "bugclone_runs_in_progress",
            "Runs by status (non-terminal statuses only)",
            ["status"],
            registry=self.registry,
        )
        self.queue_depth = Gauge("bugclone_queue_depth", "Queued runs (metadata database)", registry=self.registry)
        self.heartbeat_age = Gauge(
            "bugclone_worker_heartbeat_age_seconds",
            "Seconds since each registered worker's last heartbeat (metadata database)",
            ["worker_id"],
            registry=self.registry,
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
        self.queue_depth.set(await runs.queue_depth(session))
        listed = await workers.list_workers(session, unhealthy_after_s=unhealthy_after_s)
        self.heartbeat_age.clear()  # deregistered workers disappear instead of keeping a stale age
        for worker in listed:
            self.heartbeat_age.labels(worker.id).set(worker.heartbeat_age_seconds)

    def render(self) -> bytes:
        return generate_latest(self.registry)
