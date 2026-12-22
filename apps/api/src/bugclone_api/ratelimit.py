# SPDX-License-Identifier: Apache-2.0
"""Token buckets: per-principal request rate and per-client authentication failures (TH-15, NFR-25).

Two backends share one rule (refill ``rate`` tokens per second up to ``burst``; a request takes one token;
an empty bucket answers 429 with the seconds until the next token):

* ``memory`` (default): in-process buckets (:class:`TokenBucketLimiter`). The API process is the unit of
  enforcement, which is right for one process.
* ``database``: the buckets live in the metadata database (PostgreSQL table ``rate_limit_buckets``,
  ``UNLOGGED``), updated by one atomic statement per request with the database clock, so every API
  process and every replica draws from the same buckets. Required when the API runs several worker
  processes (``BUGCLONE_API_WORKERS`` > 1) or replicas. Keys are stored as SHA-256 digests, never as
  client addresses or principal ids.

Order of checks (both backends give the same answers): a client whose failure bucket is empty gets 429
"too many failed authentication attempts"; a failed authentication takes a token from the client's
failure bucket (401, or 429 when it was already empty); an authenticated request takes a token from
its principal's bucket (429 "rate limit exceeded" when empty). The memory backend checks the failure
bucket before authenticating; the database backend folds that check into the statement after
authentication (one round trip per request), which changes the cost of a throttled attempt, not its
answer.
"""

from __future__ import annotations

import hashlib
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import Float, String, bindparam, text
from sqlalchemy.ext.asyncio import AsyncEngine

from bugclone_domain.errors import BackendUnavailableError


@dataclass
class _Bucket:
    tokens: float
    updated: float


class TokenBucketLimiter:
    def __init__(self, *, rate_per_second: float, burst: int, max_keys: int = 50_000) -> None:
        self.rate = rate_per_second
        self.burst = float(burst)
        self.max_keys = max_keys
        self._buckets: OrderedDict[str, _Bucket] = OrderedDict()

    def _bucket(self, key: str, now: float) -> _Bucket:
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = _Bucket(tokens=self.burst, updated=now)
            self._buckets[key] = bucket
            if len(self._buckets) > self.max_keys:
                self._buckets.popitem(last=False)
        else:
            self._buckets.move_to_end(key)
            bucket.tokens = min(self.burst, bucket.tokens + (now - bucket.updated) * self.rate)
            bucket.updated = now
        return bucket

    def consume(self, key: str, cost: float = 1.0) -> float:
        """Take ``cost`` tokens. Returns 0 when allowed, else the seconds until enough tokens exist."""
        now = time.monotonic()
        bucket = self._bucket(key, now)
        if bucket.tokens >= cost:
            bucket.tokens -= cost
            return 0.0
        return (cost - bucket.tokens) / self.rate

    def blocked_for(self, key: str) -> float:
        """Seconds until one token is available, without consuming."""
        now = time.monotonic()
        bucket = self._bucket(key, now)
        return 0.0 if bucket.tokens >= 1.0 else (1.0 - bucket.tokens) / self.rate


class RequestLimits(Protocol):
    """The request and authentication-failure buckets of the API (see the module docstring)."""

    #: True when :meth:`auth_blocked_for` is cheap enough to ask before every authentication.
    precheck_before_auth: bool

    async def auth_blocked_for(self, host: str) -> float:
        """Seconds until the client's failure bucket has a token (0 = not throttled)."""

    async def auth_failed(self, host: str) -> float:
        """Record a failed authentication. Returns 0, or the wait when the bucket was already empty."""

    async def admit(self, host: str, principal_id: str) -> tuple[float, float]:
        """After a successful authentication: (failure-bucket wait, request-bucket wait). The request
        bucket is charged only when the failure bucket is not empty."""


class MemoryRequestLimits:
    precheck_before_auth = True

    def __init__(self, *, rate_per_second: float, burst: int, auth_rate_per_second: float, auth_burst: int) -> None:
        self.requests = TokenBucketLimiter(rate_per_second=rate_per_second, burst=burst)
        self.auth_failures = TokenBucketLimiter(rate_per_second=auth_rate_per_second, burst=auth_burst)

    async def auth_blocked_for(self, host: str) -> float:
        return self.auth_failures.blocked_for(host)

    async def auth_failed(self, host: str) -> float:
        return self.auth_failures.consume(host)

    async def admit(self, host: str, principal_id: str) -> tuple[float, float]:
        blocked = self.auth_failures.blocked_for(host)
        if blocked > 0:
            return blocked, 0.0
        return 0.0, self.requests.consume(principal_id)


def bucket_key(kind: str, value: str) -> str:
    """Stored key of a bucket: a digest, so client addresses and ids never reach the table."""
    return hashlib.sha256(f"{kind}\x00{value}".encode()).hexdigest()


# Constant SQL: only fixed column names are spliced in; every value is a bound parameter.
_NOW = "extract(epoch from clock_timestamp())"
_REFILL = "LEAST(:burst, b.tokens + GREATEST(0, excluded.updated - b.updated) * :rate)"
_UPSERT = f"""
INSERT INTO rate_limit_buckets AS b (key, tokens, updated, allowed)
SELECT :key, :burst - :cost, c.now, true FROM clock c{{where}}
ON CONFLICT (key) DO UPDATE SET
  tokens = CASE WHEN {_REFILL} >= :cost THEN {_REFILL} - :cost ELSE {_REFILL} END,
  updated = excluded.updated,
  allowed = {_REFILL} >= :cost
RETURNING b.tokens, b.allowed
"""  # noqa: S608
_CONSUME_SQL = (
    f"WITH clock AS (SELECT {_NOW} AS now), "  # noqa: S608
    f"ins AS ({_UPSERT.format(where=' WHERE true')}) SELECT tokens, allowed FROM ins"
)
_ADMIT_SQL = f"""
WITH clock AS (SELECT {_NOW} AS now),
host AS (
  SELECT LEAST(:hburst, h.tokens + GREATEST(0, c.now - h.updated) * :hrate) AS t
  FROM rate_limit_buckets h, clock c WHERE h.key = :hkey
),
ok AS (SELECT COALESCE((SELECT t FROM host), :hburst) >= 1 AS v),
ins AS ({_UPSERT.format(where=", ok WHERE ok.v")})
SELECT (SELECT t FROM host) AS host_tokens, (SELECT tokens FROM ins) AS tokens, (SELECT allowed FROM ins) AS allowed
"""  # noqa: S608
_PEEK_SQL = (
    f"SELECT LEAST(:burst, b.tokens + GREATEST(0, {_NOW} - b.updated) * :rate) "  # noqa: S608
    "FROM rate_limit_buckets b WHERE b.key = :key"
)
_PRUNE_SQL = f"DELETE FROM rate_limit_buckets WHERE updated < {_NOW} - :idle"  # noqa: S608

_FLOATS = ("burst", "rate", "cost", "hburst", "hrate", "idle")


def _statement(sql: str) -> Any:
    names = [n for n in _FLOATS if f":{n}" in sql]
    params = [bindparam(n, type_=Float) for n in names]
    params += [bindparam(n, type_=String) for n in ("key", "hkey") if f":{n}" in sql]
    # asyncpg needs typed parameters inside LEAST/GREATEST expressions
    for name in names:
        sql = sql.replace(f":{name}", f"CAST(:{name} AS double precision)")
    return text(sql).bindparams(*params)


CONSUME = _statement(_CONSUME_SQL)
ADMIT = _statement(_ADMIT_SQL)
PEEK = _statement(_PEEK_SQL)
PRUNE = _statement(_PRUNE_SQL)
PRUNE_EVERY_SECONDS = 60.0


def _wait(tokens: float, cost: float, rate: float) -> float:
    return 0.0 if tokens >= cost else (cost - tokens) / rate


class DatabaseRequestLimits:
    """Buckets in the PostgreSQL metadata database, shared by every API process and replica."""

    precheck_before_auth = False

    def __init__(
        self,
        engine: AsyncEngine,
        *,
        rate_per_second: float,
        burst: int,
        auth_rate_per_second: float,
        auth_burst: int,
    ) -> None:
        if engine.dialect.name != "postgresql":
            raise ValueError("the database rate-limit backend needs PostgreSQL (BUGCLONE_DATABASE_URL)")
        self.engine = engine.execution_options(isolation_level="AUTOCOMMIT")
        self.rate, self.burst = float(rate_per_second), float(burst)
        self.auth_rate, self.auth_burst = float(auth_rate_per_second), float(auth_burst)
        #: a bucket idle this long is full again, so its row can go
        self.idle_seconds = max(self.burst / self.rate, self.auth_burst / self.auth_rate) + 60.0
        self._pruned_at = 0.0

    async def _execute(self, statement: Any, params: dict[str, Any]) -> Any:
        try:
            async with self.engine.connect() as conn:
                row = (await conn.execute(statement, params)).one_or_none()
                now = time.monotonic()
                if now - self._pruned_at > PRUNE_EVERY_SECONDS:
                    self._pruned_at = now
                    await conn.execute(PRUNE, {"idle": self.idle_seconds})
                return row
        except Exception as exc:
            raise BackendUnavailableError("rate limiter unavailable: metadata database unreachable") from exc

    async def auth_blocked_for(self, host: str) -> float:
        row = await self._execute(
            PEEK, {"key": bucket_key("auth", host), "burst": self.auth_burst, "rate": self.auth_rate}
        )
        return 0.0 if row is None else _wait(float(row[0]), 1.0, self.auth_rate)

    async def auth_failed(self, host: str) -> float:
        row = await self._execute(
            CONSUME,
            {"key": bucket_key("auth", host), "burst": self.auth_burst, "rate": self.auth_rate, "cost": 1.0},
        )
        tokens, allowed = float(row[0]), bool(row[1])
        return 0.0 if allowed else _wait(tokens, 1.0, self.auth_rate)

    async def admit(self, host: str, principal_id: str) -> tuple[float, float]:
        row = await self._execute(
            ADMIT,
            {
                "hkey": bucket_key("auth", host),
                "hburst": self.auth_burst,
                "hrate": self.auth_rate,
                "key": bucket_key("request", principal_id),
                "burst": self.burst,
                "rate": self.rate,
                "cost": 1.0,
            },
        )
        host_tokens, tokens, allowed = row
        if host_tokens is not None and float(host_tokens) < 1.0:
            return _wait(float(host_tokens), 1.0, self.auth_rate), 0.0
        return 0.0, (0.0 if allowed else _wait(float(tokens), 1.0, self.rate))
