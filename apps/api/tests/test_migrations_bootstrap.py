# SPDX-License-Identifier: Apache-2.0
"""Alembic schema parity, downgrade/upgrade round trip, bootstrap idempotency and CLI (NFR-21, FR-47, FR-48)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, select
from sqlalchemy.engine import Connection

from bugclone_api.bootstrap import HOME_DIRS, bootstrap
from bugclone_api.db import Base, Database, init_db
from bugclone_api.db.migrate import current_revision, downgrade, head_revision, is_up_to_date
from bugclone_api.db.models import ServiceToken
from bugclone_api.services.tokens import digest_token
from bugclone_api.settings import Settings


def schema_diff(connection: Connection) -> list[Any]:
    context = MigrationContext.configure(connection, opts={"compare_type": True})
    return compare_metadata(context, Base.metadata)


@pytest.mark.req("NFR-21")
async def test_sqlite_migration_matches_orm_metadata(tmp_path: Path) -> None:
    db = Database(f"sqlite+aiosqlite:///{(tmp_path / 'm.db').as_posix()}")
    try:
        revision = await init_db(db.engine)
        assert revision == head_revision()
        assert await is_up_to_date(db.engine)
        async with db.engine.connect() as conn:
            diff = await conn.run_sync(schema_diff)
        assert diff == []
        async with db.engine.connect() as conn:
            tables = set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
        assert set(Base.metadata.tables) <= tables
    finally:
        await db.dispose()


@pytest.mark.req("NFR-21")
async def test_migration_downgrade_and_upgrade_round_trip(tmp_path: Path) -> None:
    db = Database(f"sqlite+aiosqlite:///{(tmp_path / 'r.db').as_posix()}")
    try:
        await init_db(db.engine)
        await downgrade(db.engine, "base")
        assert await current_revision(db.engine) is None
        async with db.engine.connect() as conn:
            remaining = set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
        assert remaining <= {"alembic_version"}
        await init_db(db.engine)
        assert await is_up_to_date(db.engine)
    finally:
        await db.dispose()


@pytest.mark.req("FR-47", "NFR-25")
@pytest.mark.security
async def test_bootstrap_is_idempotent_and_stores_only_the_token_hash(tmp_path: Path) -> None:
    home = tmp_path / "home"
    settings = Settings(home=home)
    first = await bootstrap(settings)
    assert first["token_rotated"] is True
    assert first["schema_revision"] == head_revision()
    for name in HOME_DIRS:
        assert (home / name).is_dir()
    token = (home / "token").read_text(encoding="utf-8").strip()
    assert token.startswith("bct_")
    assert (home / "signing.key").stat().st_size >= 32
    if os.name == "posix":
        assert (home / "token").stat().st_mode & 0o077 == 0
    second = await bootstrap(settings)
    assert second["token_rotated"] is False
    assert second["token_id"] == first["token_id"]
    assert (home / "token").read_text(encoding="utf-8").strip() == token
    assert token not in json.dumps(second)

    db = Database(settings.resolved_database_url())
    try:
        async with db.session() as session:
            digests = (await session.execute(select(ServiceToken.token_digest))).scalars().all()
    finally:
        await db.dispose()
    assert digests == [digest_token(token)]
    assert token.encode() not in (home / "bugclone.db").read_bytes()

    (home / "token").write_text("bct_tampered\n", encoding="utf-8")
    rotated = await bootstrap(settings)
    assert rotated["token_rotated"] is True and rotated["token_id"] != first["token_id"]


@pytest.mark.req("FR-48", "FR-47")
def test_bootstrap_cli_prints_json(tmp_path: Path) -> None:
    home = tmp_path / "cli-home"
    env = {k: v for k, v in os.environ.items() if not k.startswith("BUGCLONE_")}
    completed = subprocess.run(
        [sys.executable, "-m", "bugclone_api", "bootstrap", "--home", str(home)],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["home"] == str(home)
    assert payload["token_rotated"] is True
    token = (home / "token").read_text(encoding="utf-8").strip()
    assert token not in completed.stdout and token not in completed.stderr


@pytest.mark.req("FR-48")
def test_cli_help_lists_commands() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "bugclone_api", "--help"], capture_output=True, text=True, timeout=60, check=False
    )
    assert completed.returncode == 0
    assert "serve" in completed.stdout and "bootstrap" in completed.stdout
