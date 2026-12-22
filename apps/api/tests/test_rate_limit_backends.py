# SPDX-License-Identifier: Apache-2.0
"""Rate-limit backends (TH-15, NFR-25, FP-27): one rule, in-process or shared by every API process.

``BUGCLONE_API_WORKERS`` > 1 (the Compose reference stack runs two uvicorn workers for the Master §19.7
read-latency target) needs ``BUGCLONE_RATE_LIMIT_BACKEND=database``: two API apps on one PostgreSQL
database stand in for two worker processes and must draw from the same buckets.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from bugclone_api.app import create_app
from bugclone_api.db import Database
from bugclone_api.ratelimit import DatabaseRequestLimits, MemoryRequestLimits, bucket_key
from bugclone_api.services import tokens as token_service
from bugclone_api.settings import Settings
from bugclone_api.state import AppState, build_limits

from .conftest import make_ports, make_settings
from .test_postgres import _create_database, postgres_server  # noqa: F401  (module-scoped container fixture)


@pytest.mark.req("TH-15", "FP-27")
def test_several_api_workers_need_the_shared_backend(tmp_path) -> None:
    settings = make_settings(tmp_path / "home", tmp_path / "x.db", api_workers=2)
    with pytest.raises(ValueError, match="BUGCLONE_RATE_LIMIT_BACKEND=database"):
        create_app(settings, ports=make_ports())
    shared = make_settings(tmp_path / "home", tmp_path / "x.db", api_workers=2, rate_limit_backend="database")
    with pytest.raises(ValueError, match="needs PostgreSQL"):
        create_app(shared, ports=make_ports())
    single = create_app(make_settings(tmp_path / "home", tmp_path / "x.db"), ports=make_ports())
    assert isinstance(single.state.bugclone.limits, MemoryRequestLimits)
    assert Settings(home=tmp_path).api_workers == 1 and Settings(home=tmp_path).rate_limit_backend == "memory"


@pytest.mark.req("TH-15", "NFR-25")
async def test_memory_backend_keeps_the_order_of_checks() -> None:
    limits = MemoryRequestLimits(rate_per_second=0.01, burst=2, auth_rate_per_second=0.01, auth_burst=1)
    assert await limits.admit("10.0.0.1", "p1") == (0.0, 0.0)
    assert await limits.admit("10.0.0.1", "p1") == (0.0, 0.0)
    host_wait, wait = await limits.admit("10.0.0.1", "p1")
    assert host_wait == 0.0 and wait > 0, "the principal's bucket is empty"
    assert await limits.auth_failed("10.0.0.2") == 0.0
    assert await limits.auth_failed("10.0.0.2") > 0, "the failure bucket was already empty"
    assert await limits.auth_blocked_for("10.0.0.2") > 0
    host_wait, wait = await limits.admit("10.0.0.2", "p2")
    assert host_wait > 0 and wait == 0.0
    assert await limits.admit("10.0.0.3", "p2") == (0.0, 0.0), "p2 was not charged while its client was blocked"


def _pg_settings(tmp_path, url: str, name: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": url,
        "auto_migrate": True,
        "api_workers": 2,
        "rate_limit_backend": "database",
        "rate_limit_per_second": 0.01,
        "rate_limit_burst": 3,
        "auth_failure_burst": 2,
    }
    values.update(overrides)
    return make_settings(tmp_path / name, tmp_path / f"{name}.db", **values)


@pytest.fixture
async def two_processes(tmp_path, postgres_server: dict[str, Any]) -> AsyncIterator[tuple[Any, Any, str, str]]:  # noqa: F811
    """Two API apps (two worker processes) on one PostgreSQL database, an owner token and the URL."""
    url = await _create_database(postgres_server)
    apps = [create_app(_pg_settings(tmp_path, url, name), ports=make_ports()) for name in ("a", "b")]
    states: list[AppState] = [app.state.bugclone for app in apps]
    for state in states:
        await state.ensure_ready()
    async with states[0].db.transaction() as session:
        _, issued, _ = await token_service.ensure_bootstrap_token(session, existing_plaintext=None, ttl_days=1)
        assert issued is not None
    clients = [
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 50200 + i)), base_url="http://t")
        for i, app in enumerate(apps)
    ]
    try:
        yield clients[0], clients[1], issued.plaintext, url
    finally:
        for client in clients:
            await client.aclose()
        for state in states:
            await state.close()


@pytest.mark.docker
@pytest.mark.integration
@pytest.mark.req("TH-15", "NFR-25", "FP-27")
async def test_api_processes_share_one_request_budget_per_principal(two_processes: tuple[Any, Any, str, str]) -> None:
    a, b, owner, _ = two_processes
    headers = {"Authorization": f"Bearer {owner}"}
    statuses = [(await client.get("/api/v1/me", headers=headers)).status_code for client in (a, b, a)]
    assert statuses == [200, 200, 200], "burst 3, drawn from both processes"
    for client in (b, a):
        limited = await client.get("/api/v1/me", headers=headers)
        assert limited.status_code == 429, "each process sees the shared, empty bucket"
        assert limited.json()["error"]["code"] == "QUOTA_EXCEEDED"
        assert int(limited.headers["retry-after"]) >= 1


@pytest.mark.docker
@pytest.mark.integration
@pytest.mark.req("TH-15", "NFR-25", "FP-27")
async def test_api_processes_share_the_failed_authentication_budget(two_processes: tuple[Any, Any, str, str]) -> None:
    a, b, owner, _ = two_processes
    bad = {"Authorization": "Bearer bct_" + "y" * 43}
    assert (await a.get("/api/v1/me", headers=bad)).status_code == 401
    assert (await b.get("/api/v1/me", headers=bad)).status_code == 401
    throttled = await a.get("/api/v1/me", headers=bad)
    assert throttled.status_code == 429 and throttled.json()["error"]["code"] == "QUOTA_EXCEEDED"
    # a valid token from the throttled client is refused too, and its principal is not charged
    blocked = await b.get("/api/v1/me", headers={"Authorization": f"Bearer {owner}"})
    assert blocked.status_code == 429
    assert "failed authentication" in blocked.json()["error"]["message"]


@pytest.mark.docker
@pytest.mark.integration
@pytest.mark.req("TH-15", "NFR-25")
async def test_shared_buckets_store_digests_and_refill_by_the_database_clock(
    two_processes: tuple[Any, Any, str, str],
) -> None:
    _, _, _, url = two_processes
    db = Database(url)
    try:
        limits = DatabaseRequestLimits(db.engine, rate_per_second=0.01, burst=1, auth_rate_per_second=0.5, auth_burst=1)
        assert await limits.admit("192.0.2.7", "principal-1") == (0.0, 0.0)
        host_wait, wait = await limits.admit("192.0.2.7", "principal-1")
        assert host_wait == 0.0 and 99 < wait <= 100, "rate 0.01/s: the next token is about 100 s away"
        fast = DatabaseRequestLimits(db.engine, rate_per_second=50.0, burst=1, auth_rate_per_second=0.5, auth_burst=1)
        assert await fast.admit("192.0.2.9", "principal-2") == (0.0, 0.0)
        await asyncio.sleep(0.1)
        assert await fast.admit("192.0.2.9", "principal-2") == (0.0, 0.0), "refilled after 0.1 s at 50/s"
        assert await limits.auth_failed("192.0.2.8") == 0.0
        assert 0 < await limits.auth_blocked_for("192.0.2.8") <= 2.0
        async with db.engine.connect() as conn:
            keys = set((await conn.execute(text("SELECT key FROM rate_limit_buckets"))).scalars())
            persistence = (
                await conn.execute(
                    text("SELECT relpersistence::text FROM pg_class WHERE relname = 'rate_limit_buckets'")
                )
            ).scalar_one()
        assert {bucket_key("request", "principal-1"), bucket_key("auth", "192.0.2.8")} <= keys
        assert not any("192.0.2" in key or "principal" in key for key in keys), "no raw address or id is stored"
        assert persistence == "u", "UNLOGGED: transient buckets skip the WAL"
        assert isinstance(build_limits(_pg_settings_for(url), db), DatabaseRequestLimits)
    finally:
        await db.dispose()


def _pg_settings_for(url: str) -> Settings:
    return Settings(database_url=url, rate_limit_backend="database", api_workers=2)
