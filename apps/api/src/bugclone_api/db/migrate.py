# SPDX-License-Identifier: Apache-2.0
"""Programmatic Alembic access (bootstrap, API startup, tests, workers).

Alembic's environment lives in the repository ``migrations/`` folder (wheels ship a copy as
``bugclone_api/_migrations``). The upgrade runs on a connection handed to ``env.py`` via
``config.attributes["connection"]`` so it works from inside a running event loop.

SQLite cannot alter constraints in place: batch migrations recreate the table, and dropping a parent table
that child rows still reference fails while foreign keys are enforced. Following SQLite's documented
procedure, enforcement is switched off for the migration connection *before* the transaction starts, the
migration commits, ``PRAGMA foreign_key_check`` must come back empty, and enforcement is switched back on
before the connection returns to the pool.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from bugclone_domain.errors import BackendUnavailableError, IntegrityError

MIGRATIONS_ENV = "BUGCLONE_MIGRATIONS_DIR"


def migrations_dir() -> Path:
    """Locate the Alembic script directory."""
    override = os.environ.get(MIGRATIONS_ENV)
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override))
    here = Path(__file__).resolve()
    candidates.append(here.parent.parent / "_migrations")  # bundled in the wheel
    candidates.extend(parent / "migrations" for parent in here.parents)  # repository checkout
    for candidate in candidates:
        if (candidate / "env.py").is_file() and (candidate / "versions").is_dir():
            return candidate
    raise BackendUnavailableError(
        "Alembic migrations directory not found",
        details={"remediation": f"set {MIGRATIONS_ENV} to the repository 'migrations' folder"},
    )


def alembic_config(url: str | None = None) -> Config:
    cfg = Config()
    script_location = migrations_dir()
    cfg.set_main_option("script_location", str(script_location))
    if url:
        # ConfigParser interpolation: escape '%' (URL-encoded passwords).
        cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


def head_revision() -> str | None:
    return ScriptDirectory.from_config(alembic_config()).get_current_head()


def _upgrade(connection: Connection, revision: str) -> None:
    cfg = alembic_config()
    cfg.attributes["connection"] = connection
    command.upgrade(cfg, revision)


def _downgrade(connection: Connection, revision: str) -> None:
    cfg = alembic_config()
    cfg.attributes["connection"] = connection
    command.downgrade(cfg, revision)


def _current(connection: Connection) -> str | None:
    return MigrationContext.configure(connection).get_current_revision()


async def _migrate(engine: AsyncEngine, step: Any, revision: str) -> None:
    async with engine.connect() as conn:
        sqlite = conn.dialect.name == "sqlite"
        if sqlite:
            await conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            await conn.run_sync(step, revision)
            await conn.commit()
            if sqlite:
                await _foreign_key_check(conn)
        finally:
            if sqlite:
                await conn.rollback()
                await conn.exec_driver_sql("PRAGMA foreign_keys=ON")
                await conn.commit()


async def _foreign_key_check(conn: AsyncConnection) -> None:
    violations = (await conn.exec_driver_sql("PRAGMA foreign_key_check")).fetchall()
    await conn.commit()
    if violations:
        tables = sorted({str(row[0]) for row in violations})
        raise IntegrityError(
            "the migration left rows that violate foreign keys", details={"tables": tables, "rows": len(violations)}
        )


async def upgrade(engine: AsyncEngine, revision: str = "head") -> None:
    await _migrate(engine, _upgrade, revision)


async def downgrade(engine: AsyncEngine, revision: str) -> None:
    await _migrate(engine, _downgrade, revision)


async def current_revision(engine: AsyncEngine) -> str | None:
    async with engine.connect() as conn:
        return await conn.run_sync(_current)


async def init_db(engine: AsyncEngine) -> str | None:
    """Bring the schema to the head revision (idempotent). Returns the resulting revision."""
    await upgrade(engine, "head")
    return await current_revision(engine)


async def is_up_to_date(engine: AsyncEngine) -> bool:
    return await current_revision(engine) == head_revision()
