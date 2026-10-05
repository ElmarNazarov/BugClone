"""Process-wide application state (``app.state.bugclone``), initialised lazily and idempotently.

Lazy initialisation lets the app work both under an ASGI server (lifespan calls :meth:`ensure_ready`)
and under transports that skip lifespan events (``httpx.ASGITransport`` in tests).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

from bugclone_api.db import Database, init_db, is_up_to_date
from bugclone_api.metrics import ApiMetrics
from bugclone_api.ports import Ports
from bugclone_api.ratelimit import TokenBucketLimiter
from bugclone_api.settings import Settings
from bugclone_api.signing import load_or_create_key
from bugclone_domain.errors import BackendUnavailableError

logger = logging.getLogger("bugclone_api")

AUTH_FAILURE_RATE_PER_SECOND = 0.5


@dataclass
class AppState:
    settings: Settings
    db: Database
    ports: Ports
    metrics: ApiMetrics = field(default_factory=ApiMetrics)
    limiter: TokenBucketLimiter | None = None
    auth_failures: TokenBucketLimiter | None = None
    signing_key: bytes | None = None
    migrations_ok: bool = False
    ready: bool = False
    init_error: str | None = None
    _lock: asyncio.Lock | None = None

    def __post_init__(self) -> None:
        self.limiter = TokenBucketLimiter(
            rate_per_second=self.settings.rate_limit_per_second, burst=self.settings.rate_limit_burst
        )
        self.auth_failures = TokenBucketLimiter(
            rate_per_second=AUTH_FAILURE_RATE_PER_SECOND, burst=self.settings.auth_failure_burst
        )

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
