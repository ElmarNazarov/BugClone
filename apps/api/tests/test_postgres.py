# SPDX-License-Identifier: Apache-2.0
"""PostgreSQL variant (docker): Alembic upgrade head, schema parity, SKIP LOCKED claims and audit triggers.

Starts a throwaway ``postgres:16-alpine`` container named ``bctest-api-pg-*`` on an ephemeral loopback port
and always removes it. Skipped cleanly when Docker is unavailable.
"""

from __future__ import annotations

import asyncio
import secrets
import shutil
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from bugclone_api.app import create_app
from bugclone_api.db import Database, init_db
from bugclone_api.db.migrate import current_revision, downgrade, head_revision
from bugclone_api.services import analysis as analysis_service
from bugclone_api.services import audit
from bugclone_api.services import runs as run_service
from bugclone_api.services import tokens as token_service
from bugclone_api.state import AppState
from bugclone_domain.enums import CaseState
from bugclone_domain.models.evidence import AnalysisResult

from .conftest import Env, User, make_ports, make_settings
from .test_migrations_bootstrap import schema_diff
from .test_version_conflict_race import _plan, _running_analysis

pytestmark = [pytest.mark.docker, pytest.mark.integration]

IMAGE = "postgres:16-alpine"


def _docker(*args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout, check=False)


def _docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        return _docker("info", "--format", "{{.ServerVersion}}", timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@pytest.fixture(scope="module")
def postgres_server() -> Iterator[dict[str, Any]]:
    if not _docker_available():
        pytest.skip("Docker is not available on this host")
    name = f"bctest-api-pg-{secrets.token_hex(4)}"
    password = secrets.token_hex(16)
    started = _docker(
        "run",
        "-d",
        "--rm",
        "--name",
        name,
        "-e",
        f"POSTGRES_PASSWORD={password}",
        "-p",
        "127.0.0.1::5432",
        IMAGE,
        timeout=300,
    )
    if started.returncode != 0:
        pytest.skip(f"could not start {IMAGE}: {started.stderr.strip()[:200]}")
    try:
        port_line = _docker("port", name, "5432/tcp").stdout.strip().splitlines()[0]
        port = int(port_line.rsplit(":", 1)[1])
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            ready = _docker("exec", name, "pg_isready", "-U", "postgres", "-h", "127.0.0.1", timeout=20)
            if ready.returncode == 0:
                break
            time.sleep(0.5)
        else:
            pytest.fail("postgres container did not become ready")
        yield {"name": name, "password": password, "port": port}
    finally:
        _docker("rm", "-f", name, timeout=60)


async def _create_database(server: dict[str, Any]) -> str:
    import asyncpg

    db_name = f"bctest_{secrets.token_hex(4)}"
    deadline = time.monotonic() + 60
    while True:
        try:
            conn = await asyncpg.connect(
                host="127.0.0.1", port=server["port"], user="postgres", password=server["password"], database="postgres"
            )
            break
        except (OSError, asyncpg.PostgresError):
            if time.monotonic() > deadline:
                raise
            await asyncio.sleep(0.5)
    try:
        await conn.execute(f'CREATE DATABASE "{db_name}"')
    finally:
        await conn.close()
    return f"postgresql+asyncpg://postgres:{server['password']}@127.0.0.1:{server['port']}/{db_name}"


@pytest.fixture
async def pg_url(postgres_server: dict[str, Any]) -> str:
    return await _create_database(postgres_server)


@pytest.fixture
async def pg_env(tmp_path, pg_url: str) -> AsyncIterator[Env]:
    settings = make_settings(tmp_path / "home", tmp_path / "unused.db", database_url=pg_url, auto_migrate=True)
    ports = make_ports()
    app = create_app(settings, ports=ports)
    state: AppState = app.state.bugclone
    await state.ensure_ready()
    async with state.db.transaction() as session:
        principal, issued, _ = await token_service.ensure_bootstrap_token(session, existing_plaintext=None, ttl_days=1)
        assert issued is not None
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50124))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield Env(
            app=app,
            settings=settings,
            state=state,
            client=client,
            owner=User(principal.id, issued.plaintext),
            ports=ports,
        )
    await state.close()


@pytest.mark.req("NFR-21")
async def test_postgres_upgrade_head_matches_metadata_and_round_trips(pg_url: str) -> None:
    db = Database(pg_url)
    try:
        assert await init_db(db.engine) == head_revision()
        async with db.engine.connect() as conn:
            assert await conn.run_sync(schema_diff) == []
        await downgrade(db.engine, "base")
        assert await current_revision(db.engine) is None
        await init_db(db.engine)
        assert await current_revision(db.engine) == head_revision()
    finally:
        await db.dispose()


@pytest.mark.req("FR-39", "NFR-05", "T-28")
@pytest.mark.reliability
async def test_postgres_api_flow_and_skip_locked_claims(pg_env: Env) -> None:
    project = await pg_env.create_project("PG")
    async with pg_env.tx() as session:
        from bugclone_api.db.models import Project

        row = await session.get(Project, project["id"])
        assert row is not None
        row.policy = {**row.policy, "max_concurrent_runs": 10}
    case = await pg_env.create_case(project["id"])
    run_ids = {(await pg_env.create_run(case["id"], key=f"pg-{i}"))["id"] for i in range(4)}
    duplicate = await pg_env.create_run(case["id"], key="pg-0")
    assert duplicate["id"] in run_ids

    async def claim(worker: str) -> str | None:
        async with pg_env.tx() as session:
            run = await run_service.claim_next(session, worker_id=worker)
            return run.id if run else None

    claimed = [r for r in await asyncio.gather(*[claim(f"w{i}") for i in range(8)]) if r]
    assert sorted(claimed) == sorted(run_ids)

    events = await pg_env.client.get(f"/api/v1/runs/{claimed[0]}/events", headers=pg_env.owner.headers)
    assert events.status_code == 200 and events.json()["items"][0]["seq"] == 1


@pytest.mark.req("FR-43", "TH-11")
@pytest.mark.security
async def test_postgres_audit_chain_is_append_only(pg_env: Env) -> None:
    project = await pg_env.create_project("Audit PG")
    await pg_env.create_case(project["id"])
    async with pg_env.session() as session:
        verification = await audit.verify_chain(session, project["id"])
    assert verification.ok and verification.checked == 2
    with pytest.raises(DBAPIError):
        async with pg_env.state.db.engine.begin() as conn:
            await conn.execute(text("UPDATE audit_events SET outcome = 'denied'"))
    with pytest.raises(DBAPIError):
        async with pg_env.state.db.engine.begin() as conn:
            await conn.execute(text("DELETE FROM audit_events"))


async def _wait_for_lock_waiters(env: Env, count: int) -> None:
    """Until ``count`` sessions of this database wait for a row lock (bounded; no fixed sleep decides)."""
    query = text(
        "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND datname = current_database()"
    )
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        async with env.state.db.engine.connect() as conn:
            if (await conn.execute(query)).scalar_one() >= count:
                return
        await asyncio.sleep(0.05)
    pytest.fail(f"expected {count} requests waiting for the worker's row locks")


@pytest.mark.req("FR-19", "FR-39")
@pytest.mark.reliability
async def test_postgres_plan_and_run_wait_for_the_analysis_result_instead_of_conflicting(pg_env: Env) -> None:
    """The whole-stack race on PostgreSQL: the worker's result transaction holds the analysis and case rows
    while the user submits a plan and starts a run; both requests wait and then succeed (before: 409)."""
    case, analysis_id = await _running_analysis(pg_env)
    headers = pg_env.owner.headers
    async with pg_env.tx() as worker:
        await analysis_service.record_result(
            worker, analysis_id=analysis_id, result=AnalysisResult(case_id=case["id"], verdict_hint="NEEDS_INPUT")
        )
        submit = asyncio.create_task(
            pg_env.client.post(f"/api/v1/cases/{case['id']}/plans", json={"plan": _plan(case["id"])}, headers=headers)
        )
        start = asyncio.create_task(
            pg_env.client.post(f"/api/v1/cases/{case['id']}/runs", json={"idempotency_key": "pg-race"}, headers=headers)
        )
        await _wait_for_lock_waiters(pg_env, 2)
    submitted, started = await submit, await start
    assert submitted.status_code == 201, submitted.text
    assert started.status_code == 202, started.text
    async with pg_env.session() as session:
        from bugclone_api.db.models import Analysis, Case

        row = await session.get(Analysis, analysis_id)
        stored = await session.get(Case, case["id"])
        plan = await analysis_service.latest_plan(session, case["id"])
        assert row is not None and stored is not None and plan is not None
        assert row.status == analysis_service.DONE and row.plan_id == plan.id
        assert (stored.state, stored.latest_run_id) == (CaseState.IN_PROGRESS, started.json()["id"])
