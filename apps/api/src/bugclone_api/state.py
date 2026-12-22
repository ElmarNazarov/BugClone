# SPDX-License-Identifier: Apache-2.0
"""Process-wide application state (``app.state.bugclone``), initialised lazily and idempotently.

Lazy initialisation lets the app work both under an ASGI server (lifespan calls :meth:`ensure_ready`)
and under transports that skip lifespan events (``httpx.ASGITransport`` in tests).

Nothing here touches the filesystem, the database or sibling packages at construction time: importing
``bugclone_api.main`` (``uvicorn bugclone_api.main:app``) must have no side effects. The sibling ports
(artifact store, upload validator, privacy scanner) are built on first use or in :meth:`AppState.ensure_ready`.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from bugclone_api.db import Database, init_db, is_up_to_date
from bugclone_api.metrics import ApiMetrics
from bugclone_api.ports import Ports, load_default_ports
from bugclone_api.ratelimit import DatabaseRequestLimits, MemoryRequestLimits, RequestLimits
from bugclone_api.settings import Settings
from bugclone_api.signing import load_or_create_key
from bugclone_domain.errors import BackendUnavailableError

logger = logging.getLogger("bugclone_api")

AUTH_FAILURE_RATE_PER_SECOND = 0.5


def build_limits(settings: Settings, db: Database) -> RequestLimits:
    """The rate-limit backend of ``settings``; several API worker processes need the shared one."""
    rate, burst = settings.rate_limit_per_second, settings.rate_limit_burst
    auth_rate, auth_burst = AUTH_FAILURE_RATE_PER_SECOND, settings.auth_failure_burst
    if settings.rate_limit_backend == "database":
        return DatabaseRequestLimits(
            db.engine, rate_per_second=rate, burst=burst, auth_rate_per_second=auth_rate, auth_burst=auth_burst
        )
    if settings.api_workers > 1:
        raise ValueError(
            "BUGCLONE_API_WORKERS > 1 needs BUGCLONE_RATE_LIMIT_BACKEND=database: in-process rate limits "
            "would give every worker process its own budget"
        )
    return MemoryRequestLimits(rate_per_second=rate, burst=burst, auth_rate_per_second=auth_rate, auth_burst=auth_burst)


@dataclass
class AppState:
    settings: Settings
    db: Database
    injected_ports: Ports | None = None
    ports_factory: Callable[[Settings], Ports] = load_default_ports
    metrics: ApiMetrics = field(default_factory=ApiMetrics)
    limits: RequestLimits = field(init=False, repr=False)
    signing_key: bytes | None = None
    migrations_ok: bool = False
    ready: bool = False
    init_error: str | None = None
    #: Optional ``httpx.AsyncBaseTransport`` for outbound integration calls (tests use ``httpx.MockTransport``).
    integration_transport: Any = None
    #: Optional ``() -> Iterable[EntryPoint]`` replacing the ``bugclone.adapters`` scan (tests).
    adapter_entry_points: Any = None
    _lock: asyncio.Lock | None = None
    _ports: Ports | None = field(default=None, init=False, repr=False)
    _ports_lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        self._ports = self.injected_ports
        self.limits = build_limits(self.settings, self.db)

    @property
    def ports(self) -> Ports:
        """Sibling-package ports, built once on first use (never at import or construction time)."""
        if self._ports is None:
            with self._ports_lock:
                if self._ports is None:
                    self._ports = self.ports_factory(self.settings)
        return self._ports

    @property
    def ports_built(self) -> bool:
        return self._ports is not None

    async def ensure_ready(self) -> None:
        if self.ready:
            return
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if self.ready:
                return
            settings = self.settings
            try:
                await asyncio.to_thread(settings.home.mkdir, parents=True, exist_ok=True)
                await asyncio.to_thread(settings.tmp_dir.mkdir, parents=True, exist_ok=True)
                if self._ports is None:
                    await asyncio.to_thread(lambda: self.ports)
                self.signing_key = await asyncio.to_thread(load_or_create_key, settings.resolved_signing_key_file())
                if settings.auto_migrate:
                    await init_db(self.db.engine)
                self.migrations_ok = await is_up_to_date(self.db.engine)
            except BackendUnavailableError as exc:
                self.init_error = exc.message
                raise
            except Exception as exc:
                self.init_error = f"initialisation failed: {type(exc).__name__}"
                logger.error("bugclone-api initialisation failed: %s", type(exc).__name__)
                raise BackendUnavailableError(
                    "API is not ready: metadata database unavailable",
                    details={"remediation": "check BUGCLONE_DATABASE_URL and run 'bugclone-api bootstrap'"},
                ) from exc
            self.init_error = None if self.migrations_ok else "database schema is not at the latest migration"
            self.ready = True

    async def close(self) -> None:
        await self.db.dispose()
