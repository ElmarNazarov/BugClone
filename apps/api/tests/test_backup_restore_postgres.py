# SPDX-License-Identifier: Apache-2.0
"""PostgreSQL backup/restore and migration rehearsal (docker; FT-22, NFR-19, NFR-21).

Uses throwaway ``bctest-api-pg-*`` containers (see ``test_postgres``); ``pg_dump``/``pg_restore`` run from the
pinned client image when they are not installed on the host. Skipped cleanly without Docker.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select

from bugclone_api.backup import create_backup, restore_backup
from bugclone_api.bootstrap import bootstrap
from bugclone_api.db import Database
from bugclone_api.db.migrate import head_revision
from bugclone_api.db.models import Activity, AuditEvent, Principal
from bugclone_api.services import audit
from bugclone_api.settings import Settings
from bugclone_domain.errors import ConflictError

from .test_backup_restore import rehearse
from .test_postgres import _create_database, postgres_server  # noqa: F401  (module-scoped container fixture)

pytestmark = [pytest.mark.docker, pytest.mark.integration, pytest.mark.slow]


async def _counts(url: str) -> dict[str, int]:
    db = Database(url)
    try:
        async with db.session() as session:
            return {
                model.__tablename__: int((await session.execute(select(func.count()).select_from(model))).scalar_one())
                for model in (Activity, AuditEvent, Principal)
            }
    finally:
        await db.dispose()


@pytest.mark.req("FT-22", "NFR-19", "NFR-21")
async def test_postgres_rehearsal_backup_and_restore(postgres_server: dict[str, Any], tmp_path: Path) -> None:  # noqa: F811
    source_url = await _create_database(postgres_server)
    db = Database(source_url)
    try:
        await rehearse(db)
        async with db.transaction() as session:
            await audit.record(session, operation="backup.drill", metadata={"dataset": "synthetic"})
    finally:
        await db.dispose()
    settings = Settings(home=tmp_path / "pg-home", database_url=source_url, auto_migrate=False)
    await bootstrap(settings)
    archive = tmp_path / "pg.bcbackup.tar"
    report = await asyncio.to_thread(create_backup, settings, archive)
    assert report.dialect == "postgresql" and report.schema_revision == head_revision()

    target_url = await _create_database(postgres_server)
    restored = await asyncio.to_thread(restore_backup, archive, tmp_path / "restored", database_url=target_url)
    assert restored.schema_revision == head_revision()
    assert restored.audit_chains_verified and restored.audit_events >= 1
    assert await _counts(target_url) == await _counts(source_url)

    with pytest.raises(ConflictError):
        await asyncio.to_thread(restore_backup, archive, tmp_path / "again", database_url=source_url)
    assert not (tmp_path / "again").exists()
