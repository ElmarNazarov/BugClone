# SPDX-License-Identifier: Apache-2.0
"""PostgreSQL backup/restore drill with RPO and RTO (docker; FT-22, NFR-19).

The same drill as ``test_backup_restore_drill_measures_rpo_and_rto`` (synthetic reference dataset: one
project, case, completed run and capsule, 40 uploads of 64 KiB with their sanitized copies), on the
PostgreSQL profile: the home's metadata lives in a throwaway ``postgres:16-alpine`` server and ``backup``
takes a ``pg_dump`` snapshot while the API stays open.

The drill can run in two halves so that the restore happens in a separate, clean installation (another
machine, its own PostgreSQL server, an empty home):

* ``BUGCLONE_DRILL_PHASE=backup`` seeds, backs up, writes once more after the snapshot and leaves the archive
  and ``seeded.json`` (identifiers and hashes only, no secrets) in ``BUGCLONE_DRILL_DIR``;
* ``BUGCLONE_DRILL_PHASE=restore`` reads ``BUGCLONE_DRILL_DIR``, restores into an empty database of its own
  server and an empty home, verifies the service and measures RTO.

Without ``BUGCLONE_DRILL_PHASE`` both halves run in one process (restore into a fresh database and home on
the same server). ``BUGCLONE_DRILL_REPORT`` keeps the measurements of the phase as JSON.
"""

from __future__ import annotations

import asyncio
import json
import os
import platform
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from bugclone_api.db import Database
from bugclone_api.db.models import Case

from .test_backup_restore import ARTIFACT_BYTES, ARTIFACT_COUNT, _cli, _seed_home, _verify_restored
from .test_postgres import _create_database, postgres_server  # noqa: F401  (module-scoped container fixture)

pytestmark = [pytest.mark.docker, pytest.mark.integration, pytest.mark.slow]

ARCHIVE_NAME = "drill-pg.bcbackup.tar"
SEEDED_NAME = "seeded.json"
RTO_TARGET_SECONDS = 2 * 3600
RPO_TARGET_SECONDS = 24 * 3600


def _host() -> dict[str, Any]:
    return {
        "os": platform.platform(),
        "python": platform.python_version(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "runner": os.environ.get("RUNNER_NAME"),
        "github_job": os.environ.get("GITHUB_JOB"),
    }


def _write_report(phase: str, data: dict[str, Any]) -> None:
    target = os.environ.get("BUGCLONE_DRILL_REPORT")
    if target:
        payload = {"phase": phase, "date": datetime.now(UTC).isoformat(), "host": _host(), **data}
        Path(target).write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _backup_phase(source_url: str, work: Path, handoff: Path) -> dict[str, Any]:
    source_home = work / "src"
    archive = handoff / ARCHIVE_NAME
    loop = asyncio.new_event_loop()
    try:
        seed_started = time.perf_counter()
        seeded = loop.run_until_complete(_seed_home(source_home, source_url))
        seed_seconds = time.perf_counter() - seed_started

        code, report, stderr, backup_wall = _cli(
            "backup", "--home", str(source_home), "--out", str(archive), database_url=source_url
        )
        assert code == 0, stderr
        assert report is not None and report["dialect"] == "postgresql" and report["missing_objects"] == 0
        assert report["cas_files"] >= ARTIFACT_COUNT

        async def late_write() -> str:
            late = await seeded["client"].post(
                f"/api/v1/projects/{seeded['project_id']}/cases",
                json={"title": "after backup"},
                headers=seeded["headers"],
            )
            assert late.status_code in (200, 201), late.text
            return str(late.json()["id"])

        late_case = loop.run_until_complete(late_write())
        again, _, again_err, _ = _cli(
            "backup", "--home", str(source_home), "--out", str(archive), database_url=source_url
        )
        assert again == 2 and "already exists" in again_err
    finally:
        if "seeded" in locals():
            loop.run_until_complete(seeded["client"].aclose())
            loop.run_until_complete(seeded["app"].state.bugclone.close())
        loop.close()
    handed = {
        "project_id": seeded["project_id"],
        "case_id": seeded["case_id"],
        "run_id": seeded["run_id"],
        "capsule_id": seeded["capsule_id"],
        "manifest_hash": seeded["manifest_hash"],
        "archive_sha256": seeded["archive_sha256"],
        "last_write": seeded["last_write"].isoformat(),
        "late_case": late_case,
        "snapshot_started_at": report["snapshot_started_at"],
        "seed_seconds": round(seed_seconds, 3),
        "backup": {
            "wall_seconds_cli": round(backup_wall, 3),
            "inner_seconds": report["duration_seconds"],
            "archive_bytes": report["archive_bytes"],
            "files": report["files"],
            "dialect": report["dialect"],
            "schema_revision": report["schema_revision"],
        },
        "backup_host": _host(),
    }
    (handoff / SEEDED_NAME).write_text(json.dumps(handed, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return handed


def _restore_phase(target_url: str, work: Path, handoff: Path) -> dict[str, Any]:
    seeded = json.loads((handoff / SEEDED_NAME).read_text(encoding="utf-8"))
    archive = handoff / ARCHIVE_NAME
    restored_home = work / "dst"
    assert not restored_home.exists()

    rto_started = time.perf_counter()
    code, restored, stderr, restore_wall = _cli(
        "restore", "--from", str(archive), "--home", str(restored_home), "--database-url", target_url
    )
    assert code == 0, stderr
    assert restored is not None and restored["audit_chains_verified"] is True
    verified = asyncio.run(_verify_restored(restored_home, seeded, target_url))
    rto_seconds = time.perf_counter() - rto_started

    async def late_absent() -> bool:
        db = Database(target_url)
        try:
            async with db.session() as session:
                return await session.get(Case, seeded["late_case"]) is None
        finally:
            await db.dispose()

    late_is_absent = asyncio.run(late_absent())
    rpo_seconds = (
        datetime.fromisoformat(seeded["snapshot_started_at"]) - datetime.fromisoformat(seeded["last_write"])
    ).total_seconds()
    measurements = {
        "dataset": {
            "projects": 1,
            "cases": 1,
            "runs": 1,
            "capsules": 1,
            "artifacts": verified["artifacts"],
            "uploads": ARTIFACT_COUNT,
            "artifact_bytes_each": ARTIFACT_BYTES,
            "audit_events": verified["audit_events"],
        },
        "seed_seconds": seeded["seed_seconds"],
        "backup": seeded["backup"],
        "backup_host": seeded["backup_host"],
        "restore": {
            "wall_seconds_cli": round(restore_wall, 3),
            "inner_seconds": restored["duration_seconds"],
            "files": restored["files"],
            "bytes": restored["bytes"],
            "schema_revision": restored["schema_revision"],
        },
        "rpo_seconds_last_write_to_snapshot": round(rpo_seconds, 3),
        "rto_seconds_restore_to_verified_service": round(rto_seconds, 3),
        "targets": {"rpo_seconds": RPO_TARGET_SECONDS, "rto_seconds": RTO_TARGET_SECONDS},
        "late_write_absent": late_is_absent,
        "verified": verified,
    }
    assert verified["manifest_hash_ok"] and verified["archive_sha256_ok"]
    assert verified["audit_ok"] and verified["token_rotated"] is True
    assert verified["projects"] == 1 and verified["run_status"] == "COMPLETED"
    assert verified["artifacts"] == 2 * ARTIFACT_COUNT + 1, "raw uploads, their sanitized copies and the capsule"
    assert verified["cases"] == 1, "the case written after the snapshot is not in the backup (RPO boundary)"
    assert late_is_absent
    assert rpo_seconds >= 0, "every write committed before the snapshot is in the backup"
    return measurements


@pytest.mark.req("FT-22", "NFR-19")
def test_postgres_drill_restores_in_a_clean_installation_and_measures_rpo_rto(
    postgres_server: dict[str, Any],  # noqa: F811
    tmp_path: Path,
) -> None:
    phase = os.environ.get("BUGCLONE_DRILL_PHASE", "both")
    assert phase in {"both", "backup", "restore"}, f"unknown BUGCLONE_DRILL_PHASE {phase!r}"
    handoff = Path(os.environ.get("BUGCLONE_DRILL_DIR") or tmp_path / "handoff")
    handoff.mkdir(parents=True, exist_ok=True)
    if phase == "restore" and not (handoff / SEEDED_NAME).is_file():
        pytest.skip(f"restore phase needs {SEEDED_NAME} and {ARCHIVE_NAME} from the backup phase in {handoff}")

    if phase in {"both", "backup"}:
        source_url = asyncio.run(_create_database(postgres_server))
        handed = _backup_phase(source_url, tmp_path, handoff)
        if phase == "backup":
            _write_report("backup", handed)
            return
    target_url = asyncio.run(_create_database(postgres_server))
    measurements = _restore_phase(target_url, tmp_path, handoff)
    _write_report(phase, measurements)
    assert measurements["rto_seconds_restore_to_verified_service"] < RTO_TARGET_SECONDS, "NFR-19 RTO target (2 h)"
