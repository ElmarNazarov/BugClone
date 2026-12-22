# SPDX-License-Identifier: Apache-2.0
"""Backup + restore + migration rehearsal (FT-22, NFR-19, NFR-21).

The drill builds a home with a project, case, completed run, capsule and synthetic artifacts, backs it up with
``python -m bugclone_api backup`` while the API stays open, writes once more, restores into a fresh home with
``restore``, verifies the capsule manifest/hash and the audit chains and measures RPO and RTO. Set
``BUGCLONE_DRILL_REPORT`` to a file path to keep the measurements as JSON.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import platform
import subprocess
import sys
import tarfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import func, inspect, select, text

from bugclone_api.app import create_app
from bugclone_api.backup import BACKUP_FORMAT, MANIFEST_NAME, create_backup, restore_backup
from bugclone_api.bootstrap import bootstrap
from bugclone_api.db import Base, Database, init_db
from bugclone_api.db.migrate import current_revision, downgrade, head_revision, upgrade
from bugclone_api.db.models import Activity, Artifact, Capsule, Case, Project, Run
from bugclone_api.ports import builtin_redact_text, load_default_ports
from bugclone_api.services import activities, artifacts, audit, capsules
from bugclone_api.services import runs as run_service
from bugclone_api.services._common import utcnow
from bugclone_api.settings import Settings
from bugclone_domain.enums import (
    ArtifactRole,
    CapsuleVariant,
    DataClassification,
    ExportGate,
    PrincipalKind,
    RunStatus,
    SourceKind,
    Verdict,
)
from bugclone_domain.errors import ConflictError, IntegrityError, ValidationFailedError
from bugclone_domain.models.capsule import (
    CapsuleFile,
    CapsuleManifest,
    CapsulePrivacy,
    CapsuleRuntime,
    CapsuleSource,
    CapsuleVerification,
)

from .test_migrations_bootstrap import schema_diff

ARTIFACT_COUNT = 40
ARTIFACT_BYTES = 64 * 1024
CAPSULE_ARCHIVE = b"synthetic capsule archive " * 512


def _settings(home: Path, database_url: str | None = None) -> Settings:
    return Settings(
        home=home,
        database_url=database_url,
        auto_migrate=False,
        rate_limit_per_second=1000.0,
        rate_limit_burst=10_000,
    )


def _cli(*args: str, database_url: str | None = None) -> tuple[int, dict[str, Any] | None, str, float]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("BUGCLONE_")}
    if database_url:
        env["BUGCLONE_DATABASE_URL"] = database_url
    started = time.perf_counter()
    done = subprocess.run(
        [sys.executable, "-m", "bugclone_api", *args], capture_output=True, text=True, env=env, timeout=600
    )
    elapsed = time.perf_counter() - started
    payload = json.loads(done.stdout) if done.returncode == 0 and done.stdout.strip() else None
    return done.returncode, payload, done.stderr, elapsed


async def _seed_home(home: Path, database_url: str | None = None) -> dict[str, Any]:
    settings = _settings(home, database_url)
    await bootstrap(settings)
    token = (home / "token").read_text(encoding="utf-8").strip()
    headers = {"Authorization": f"Bearer {token}"}
    app = create_app(settings, ports=load_default_ports(settings))
    state = app.state.bugclone
    await state.ensure_ready()
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50124))
    client = httpx.AsyncClient(transport=transport, base_url="http://testserver")
    project = (await client.post("/api/v1/projects", json={"name": "Drill"}, headers=headers)).json()
    case = (
        await client.post(f"/api/v1/projects/{project['id']}/cases", json={"title": "Totals drift"}, headers=headers)
    ).json()
    run = (
        await client.post(f"/api/v1/cases/{case['id']}/runs", json={"idempotency_key": "drill"}, headers=headers)
    ).json()
    for n in range(ARTIFACT_COUNT):
        body = (f"synthetic log line {n} " * (ARTIFACT_BYTES // 24)).encode()[:ARTIFACT_BYTES]
        uploaded = await client.post(
            f"/api/v1/projects/{project['id']}/artifacts",
            files={"file": (f"log-{n}.txt", body, "text/plain")},
            data={"role": "log"},
            headers=headers,
        )
        assert uploaded.status_code in (200, 201), uploaded.text
    async with state.db.transaction() as session:
        await run_service.transition(session, run["id"], RunStatus.INGESTING)
        await run_service.transition(session, run["id"], RunStatus.PLANNING)
        await run_service.set_outcome(session, run["id"], verdict=Verdict.NO_REPRODUCTION)
        await run_service.transition(session, run["id"], RunStatus.COMPLETED)
    requested = await client.post(
        f"/api/v1/runs/{run['id']}/capsules", json={"idempotency_key": "cap"}, headers=headers
    )
    assert requested.status_code == 202, requested.text
    capsule_id = requested.json()["id"]
    manifest = CapsuleManifest(
        capsule_id=capsule_id,
        case_id=case["id"],
        run_id=run["id"],
        created_at=utcnow(),
        tool_version="0.9.0",
        capsule_variant=CapsuleVariant.SOURCE_REFERENCE,
        verdict=Verdict.NO_REPRODUCTION,
        source=CapsuleSource(kind=SourceKind.GIT_REVISION, commit="a" * 40),
        runtime=CapsuleRuntime(),
        oracle_sha256="b" * 64,
        verification=CapsuleVerification(),
        privacy=CapsulePrivacy(gate=ExportGate.PASSED),
        files=[CapsuleFile(path="README.md", sha256=hashlib.sha256(b"readme").hexdigest(), bytes=6, role="readme")],
    )
    async with state.db.transaction() as session:
        archive = await artifacts.store_internal(
            session,
            ports=state.ports,
            project_id=project["id"],
            data=CAPSULE_ARCHIVE,
            media_type="application/gzip",
            classification=DataClassification.PROJECT_SANITIZED,
            role=ArtifactRole.CAPSULE,
            created_by=project["owner_id"],
            original_name="capsule.tar.gz",
        )
        await capsules.record_built(
            session,
            capsule_id=capsule_id,
            manifest=manifest,
            artifact_id=archive.id,
            export_gate=ExportGate.PASSED,
            requested_by=archive.uploader_id,
            approval_ttl_seconds=3600,
        )
    last_write = datetime.now(UTC)
    return {
        "app": app,
        "client": client,
        "headers": headers,
        "project_id": project["id"],
        "case_id": case["id"],
        "run_id": run["id"],
        "capsule_id": capsule_id,
        "manifest_hash": manifest.manifest_hash(),
        "archive_sha256": hashlib.sha256(CAPSULE_ARCHIVE).hexdigest(),
        "last_write": last_write,
    }


async def _verify_restored(home: Path, seeded: dict[str, Any], database_url: str | None = None) -> dict[str, Any]:
    settings = _settings(home, database_url)
    boot = await bootstrap(settings)
    app = create_app(settings, ports=load_default_ports(settings))
    state = app.state.bugclone
    await state.ensure_ready()
    token = (home / "token").read_text(encoding="utf-8").strip()
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50125))
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            health = await client.get("/api/v1/healthz")
            assert health.status_code == 200
            capsule_out = await client.get(
                f"/api/v1/capsules/{seeded['capsule_id']}", headers={"Authorization": f"Bearer {token}"}
            )
            assert capsule_out.status_code == 200, capsule_out.text
        async with state.db.session() as session:
            capsule = await session.get(Capsule, seeded["capsule_id"])
            assert capsule is not None and capsule.manifest is not None
            recomputed = CapsuleManifest.model_validate(capsule.manifest).manifest_hash()
            archive = await session.get(Artifact, capsule.capsule_artifact_id)
            assert archive is not None
            data = await state.ports.store.read_bytes(artifacts.to_ref(archive))
            projects = (await session.execute(select(func.count()).select_from(Project))).scalar_one()
            cases = (await session.execute(select(func.count()).select_from(Case))).scalar_one()
            runs = (await session.execute(select(Run.status).where(Run.id == seeded["run_id"]))).scalar_one()
            stored = (
                await session.execute(
                    select(func.count()).select_from(Artifact).where(Artifact.project_id == seeded["project_id"])
                )
            ).scalar_one()
            chain = await audit.verify_chain(session, audit.chain_for(seeded["project_id"]))
            stored_manifest_hash, stored_archive_sha = capsule.manifest_hash, archive.sha256
        return {
            "token_rotated": boot["token_rotated"],
            "manifest_hash_ok": recomputed == stored_manifest_hash == seeded["manifest_hash"],
            "archive_sha256_ok": hashlib.sha256(data).hexdigest() == stored_archive_sha == seeded["archive_sha256"],
            "projects": projects,
            "cases": cases,
            "run_status": runs.value,
            "artifacts": stored,
            "audit_ok": chain.ok,
            "audit_events": chain.checked,
        }
    finally:
        await state.close()


@pytest.mark.req("FT-22", "NFR-19")
@pytest.mark.slow
def test_backup_restore_drill_measures_rpo_and_rto(tmp_path: Path) -> None:
    source_home = tmp_path / "src"
    restored_home = tmp_path / "dst"
    backup_file = tmp_path / "drill.bcbackup.tar"
    loop = asyncio.new_event_loop()
    try:
        seed_started = time.perf_counter()
        seeded = loop.run_until_complete(_seed_home(source_home))
        seed_seconds = time.perf_counter() - seed_started

        code, report, stderr, backup_wall = _cli("backup", "--home", str(source_home), "--out", str(backup_file))
        assert code == 0, stderr
        assert report is not None and report["dialect"] == "sqlite" and report["missing_objects"] == 0
        assert report["cas_files"] >= ARTIFACT_COUNT
        snapshot_started = datetime.fromisoformat(report["snapshot_started_at"])

        async def late_write() -> str:
            client = seeded["client"]
            late = await client.post(
                f"/api/v1/projects/{seeded['project_id']}/cases",
                json={"title": "after backup"},
                headers=seeded["headers"],
            )
            assert late.status_code in (200, 201)
            return str(late.json()["id"])

        late_case = loop.run_until_complete(late_write())
        again, _, again_err, _ = _cli("backup", "--home", str(source_home), "--out", str(backup_file))
        assert again == 2 and "already exists" in again_err

        rto_started = time.perf_counter()
        code, restored, stderr, restore_wall = _cli("restore", "--from", str(backup_file), "--home", str(restored_home))
        assert code == 0, stderr
        assert restored is not None and restored["audit_chains_verified"] is True
        verified = loop.run_until_complete(_verify_restored(restored_home, seeded))
        rto_seconds = time.perf_counter() - rto_started
    finally:
        if "seeded" in locals():
            loop.run_until_complete(seeded["client"].aclose())
            loop.run_until_complete(seeded["app"].state.bugclone.close())
        loop.close()

    assert verified["manifest_hash_ok"] and verified["archive_sha256_ok"]
    assert verified["audit_ok"] and verified["token_rotated"] is True
    assert verified["projects"] == 1 and verified["run_status"] == "COMPLETED"
    assert verified["artifacts"] == 2 * ARTIFACT_COUNT + 1, "raw uploads, their sanitized copies and the capsule"
    assert verified["cases"] == 1, "the case written after the snapshot is not in the backup (RPO boundary)"

    async def late_absent() -> bool:
        db = Database(_settings(restored_home).resolved_database_url())
        try:
            async with db.session() as session:
                return await session.get(Case, late_case) is None
        finally:
            await db.dispose()

    assert asyncio.run(late_absent())
    rpo_seconds = (snapshot_started - seeded["last_write"]).total_seconds()
    assert rpo_seconds >= 0, "every write committed before the snapshot is in the backup"
    measurements = {
        "host": {"os": platform.platform(), "python": platform.python_version(), "machine": platform.machine()},
        "date": datetime.now(UTC).isoformat(),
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
        "seed_seconds": round(seed_seconds, 3),
        "backup": {
            "wall_seconds_cli": round(backup_wall, 3),
            "inner_seconds": report["duration_seconds"],
            "archive_bytes": report["archive_bytes"],
            "files": report["files"],
        },
        "restore": {
            "wall_seconds_cli": round(restore_wall, 3),
            "inner_seconds": restored["duration_seconds"],
            "files": restored["files"],
            "bytes": restored["bytes"],
        },
        "rpo_seconds_last_write_to_snapshot": round(rpo_seconds, 3),
        "rto_seconds_restore_to_verified_service": round(rto_seconds, 3),
        "verified": verified,
    }
    target = os.environ.get("BUGCLONE_DRILL_REPORT")
    if target:
        Path(target).write_text(json.dumps(measurements, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    assert rto_seconds < 2 * 3600, "NFR-19 RTO target (2 h)"


@pytest.mark.req("FT-22", "NFR-19")
def test_restore_refuses_existing_data_and_tampered_archives(tmp_path: Path) -> None:
    home = tmp_path / "h"
    asyncio.run(bootstrap(_settings(home)))
    (home / "cas" / "objects").mkdir(parents=True, exist_ok=True)
    (home / "cas" / "objects" / "a.bin").write_bytes(b"synthetic object")
    (home / "keys").mkdir(exist_ok=True)
    (home / "keys" / "capsule-ed25519.pub").write_bytes(b"synthetic public key")
    archive = tmp_path / "b.tar"
    report = create_backup(_settings(home), archive)
    assert report.files >= 3 and report.schema_revision == head_revision()
    with pytest.raises(ConflictError):
        create_backup(_settings(home), archive)
    with tarfile.open(archive) as tar:
        names = tar.getnames()
        manifest = json.loads(tar.extractfile(MANIFEST_NAME).read())  # type: ignore[union-attr]
    assert manifest["format"] == BACKUP_FORMAT and "token" not in names and "db/bugclone.db" in names
    assert "signing.key" in names and "keys/capsule-ed25519.pub" in names

    occupied = tmp_path / "occupied"
    occupied.mkdir()
    (occupied / "keep.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(ConflictError):
        restore_backup(archive, occupied)
    assert (occupied / "keep.txt").read_text(encoding="utf-8") == "mine", "nothing is overwritten"

    def rewrite(name: str, mutate: Any) -> Path:
        out = tmp_path / name
        with tarfile.open(archive) as src, tarfile.open(out, "w") as dst:
            for member in src.getmembers():
                data = src.extractfile(member).read()  # type: ignore[union-attr]
                member, data = mutate(member, data)
                if member is None:
                    continue
                info = tarfile.TarInfo(member.name)
                info.size = len(data)
                dst.addfile(info, io.BytesIO(data))
            extra = mutate(None, b"")
            if extra[0] is not None:
                info = tarfile.TarInfo(extra[0].name)
                info.size = len(extra[1])
                dst.addfile(info, io.BytesIO(extra[1]))
        return out

    flipped = rewrite(
        "flipped.tar",
        lambda m, d: (m, d[:-1] + bytes([d[-1] ^ 1])) if m is not None and m.name == "cas/objects/a.bin" else (m, d),
    )
    with pytest.raises(IntegrityError):
        restore_backup(flipped, tmp_path / "r1")
    assert not (tmp_path / "r1").exists(), "a failed restore leaves no partial home"
    smuggled = rewrite(
        "smuggled.tar", lambda m, d: (tarfile.TarInfo("cas/../../evil.txt"), b"x") if m is None else (m, d)
    )
    with pytest.raises(IntegrityError):
        restore_backup(smuggled, tmp_path / "r2")
    assert not (tmp_path / "evil.txt").exists()
    missing = rewrite("missing.tar", lambda m, d: (None, d) if m is not None and m.name == "signing.key" else (m, d))
    with pytest.raises(IntegrityError):
        restore_backup(missing, tmp_path / "r3")
    not_backup = tmp_path / "plain.tar"
    with tarfile.open(not_backup, "w") as tar:
        info = tarfile.TarInfo("readme.txt")
        info.size = 2
        tar.addfile(info, io.BytesIO(b"hi"))
    with pytest.raises(ValidationFailedError):
        restore_backup(not_backup, tmp_path / "r4")

    restored = restore_backup(archive, tmp_path / "ok")
    assert restored.audit_chains_verified and restored.schema_revision == head_revision()
    assert (tmp_path / "ok" / "cas" / "objects" / "a.bin").read_bytes() == b"synthetic object"
    assert not (tmp_path / "ok" / "token").exists()


@pytest.mark.req("FT-22", "NFR-19")
def test_backup_can_leave_out_restricted_objects(tmp_path: Path) -> None:
    home = tmp_path / "h"
    asyncio.run(bootstrap(_settings(home)))
    objects = {
        "cas/projects/p1/PROJECT_SANITIZED/ab/abc": b"sanitized synthetic bytes",
        "cas/projects/p1/PROJECT_RESTRICTED/cd/cde": b"restricted synthetic bytes",
        "cas/projects/p1/SECRET_REF/ef/efg": b"secret-ref synthetic bytes",
        "cas/quarantine/0001.bin": b"raw synthetic upload",
        "cas/refs/p1/a1.json": b"{}",
    }
    for name, data in objects.items():
        target = home / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    full = create_backup(_settings(home), tmp_path / "full.tar")
    assert full.include_restricted and full.excluded_objects == 0
    lean = create_backup(_settings(home), tmp_path / "lean.tar", include_restricted=False)
    with tarfile.open(tmp_path / "lean.tar") as tar:
        names = set(tar.getnames())
        manifest = json.loads(tar.extractfile(MANIFEST_NAME).read())  # type: ignore[union-attr]
    assert "cas/projects/p1/PROJECT_SANITIZED/ab/abc" in names and "cas/refs/p1/a1.json" in names
    assert not names & {
        "cas/projects/p1/PROJECT_RESTRICTED/cd/cde",
        "cas/projects/p1/SECRET_REF/ef/efg",
        "cas/quarantine/0001.bin",
    }
    assert manifest["include_restricted"] is False and lean.cas_files == full.cas_files - 3
    restored = restore_backup(tmp_path / "lean.tar", tmp_path / "r")
    assert restored.audit_chains_verified
    assert not (tmp_path / "r" / "cas" / "quarantine").exists()

    code, report, stderr, _ = _cli(
        "backup", "--home", str(home), "--out", str(tmp_path / "cli.tar"), "--exclude-restricted"
    )
    assert code == 0, stderr
    assert report is not None and report["include_restricted"] is False


async def _seed_scoped_activities(db: Database) -> tuple[str, str]:
    from bugclone_api.db.models import Principal

    async with db.transaction() as session:
        principal = Principal(id="p-rehearsal", kind=PrincipalKind.USER, subject="test:rehearsal", display_name="r")
        session.add(principal)
        await session.flush()
        from bugclone_api.services import cases as case_service
        from bugclone_domain.enums import DataMode, RunKind, RunProfile
        from bugclone_domain.models.api import CaseCreate
        from bugclone_domain.models.common import Budgets

        project = Project(
            id="proj-rehearsal",
            slug="rehearsal",
            name="Rehearsal",
            profile=RunProfile.LOCAL_TRUSTED,
            policy={},
            owner_id=principal.id,
            status="ACTIVE",
        )
        session.add(project)
        await session.flush()
        case, _ = await case_service.create(
            session,
            project=project,
            created_by=principal.id,
            request=CaseCreate(title="r"),
            redactor=builtin_redact_text,
        )
        enqueued = await run_service.enqueue(
            session,
            project_id=project.id,
            case_id=case.id,
            created_by=principal.id,
            kind=RunKind.REPRODUCE,
            idempotency_key="rehearsal",
            params={},
            profile=RunProfile.LOCAL_TRUSTED,
            data_mode=DataMode.SYNTHETIC_ONLY,
            budgets=Budgets(),
        )
        run_scoped = await activities.begin(
            session, run_id=enqueued.run.id, type="t", logical_key="run-step", worker_id="w"
        )
        await activities.complete(session, run_scoped.activity.id, receipt={"ok": True})
        case_scoped = await activities.begin(
            session, scope=f"case:{case.id}", type="t", logical_key="case-step", worker_id="w"
        )
        await activities.complete(session, case_scoped.activity.id, receipt={"ok": True})
        return enqueued.run.id, case.id


def _columns(conn: Any, table: str) -> list[str]:
    return [col["name"] for col in inspect(conn).get_columns(table)]


async def rehearse(db: Database) -> None:
    """Upgrade head -> downgrade to the previous revision, to 0003 (before the wave-4 columns) and to 0002
    (before activity scopes) -> upgrade head, with data in place."""
    await init_db(db.engine)
    run_id, _case_id = await _seed_scoped_activities(db)
    head = head_revision()
    await downgrade(db.engine, "-1")
    previous = await current_revision(db.engine)
    assert previous is not None and previous != head
    async with db.engine.connect() as conn:
        assert "rate_limit_buckets" not in await conn.run_sync(lambda c: inspect(c).get_table_names())
    await downgrade(db.engine, "0003")
    async with db.engine.connect() as conn:
        assert "conflicts" not in await conn.run_sync(_columns, "analyses")
        assert "llm_calls" not in await conn.run_sync(_columns, "discovery_campaigns")
        assert "visual_timelines" not in await conn.run_sync(lambda c: inspect(c).get_table_names())
    await downgrade(db.engine, "0002")
    async with db.engine.connect() as conn:
        columns = await conn.run_sync(_columns, "activities")
        rows = (await conn.execute(text("SELECT run_id FROM activities"))).all()
    assert "scope" not in columns
    assert [row[0] for row in rows] == [run_id], "run-less activities cannot exist before 0003"
    await upgrade(db.engine, "head")
    assert await current_revision(db.engine) == head
    async with db.engine.connect() as conn:
        assert await conn.run_sync(schema_diff) == []
        scopes = (await conn.execute(text("SELECT scope FROM activities"))).scalars().all()
    assert scopes == [f"run:{run_id}"], "the upgrade backfills the run scope"
    async with db.session() as session:
        count = (await session.execute(select(func.count()).select_from(Activity))).scalar_one()
    assert count == 1
    assert set(Base.metadata.tables) <= set(await _tables(db)), "every ORM table exists after the rehearsal"


async def _tables(db: Database) -> list[str]:
    async with db.engine.connect() as conn:
        return list(await conn.run_sync(lambda c: inspect(c).get_table_names()))


@pytest.mark.req("FT-22", "NFR-21")
async def test_sqlite_migration_rehearsal_previous_and_head_with_data(tmp_path: Path) -> None:
    db = Database(f"sqlite+aiosqlite:///{(tmp_path / 'rehearsal.db').as_posix()}")
    try:
        await rehearse(db)
    finally:
        await db.dispose()
