# SPDX-License-Identifier: Apache-2.0
"""Capsule export gating (FR-36, TH-11, T-16), project/case deletion (FR-43) and source snapshots (FR-07)."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tarfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import select, update

from bugclone_api.db.models import Capsule, Case, OutboxMessage, Project, Run
from bugclone_api.services import artifacts, capsules, deletion
from bugclone_api.services import runs as run_service
from bugclone_api.services._common import utcnow
from bugclone_domain.enums import (
    ArtifactRole,
    CapsuleVariant,
    DataClassification,
    ExportGate,
    RunStatus,
    SourceKind,
    Verdict,
)
from bugclone_domain.models.capsule import (
    CapsuleFile,
    CapsuleManifest,
    CapsulePrivacy,
    CapsuleRuntime,
    CapsuleSource,
    CapsuleVerification,
)

ARCHIVE = b"capsule archive bytes"


async def _completed_run(env) -> tuple[dict, dict, str]:
    project = await env.create_project("Capsules")
    case = await env.create_case(project["id"])
    run = await env.create_run(case["id"])
    async with env.tx() as session:
        await run_service.transition(session, run["id"], RunStatus.INGESTING)
        await run_service.transition(session, run["id"], RunStatus.PLANNING)
        await run_service.set_outcome(session, run["id"], verdict=Verdict.NO_REPRODUCTION)
        await run_service.transition(session, run["id"], RunStatus.COMPLETED)
    return project, case, run["id"]


async def _build_capsule(env, project: dict, capsule_id: str, run_id: str, case_id: str, gate=ExportGate.PASSED):
    manifest = CapsuleManifest(
        capsule_id=capsule_id,
        case_id=case_id,
        run_id=run_id,
        created_at=utcnow(),
        tool_version="0.9.0",
        capsule_variant=CapsuleVariant.SOURCE_REFERENCE,
        verdict=Verdict.NO_REPRODUCTION,
        source=CapsuleSource(kind=SourceKind.GIT_REVISION, commit="a" * 40),
        runtime=CapsuleRuntime(),
        oracle_sha256="b" * 64,
        verification=CapsuleVerification(),
        privacy=CapsulePrivacy(gate=gate),
        files=[CapsuleFile(path="README.md", sha256=hashlib.sha256(b"readme").hexdigest(), bytes=6, role="readme")],
    )
    async with env.tx() as session:
        archive = await artifacts.store_internal(
            session,
            ports=env.ports,
            project_id=project["id"],
            data=ARCHIVE,
            media_type="application/gzip",
            classification=DataClassification.PROJECT_SANITIZED,
            role=ArtifactRole.CAPSULE,
            created_by=env.owner.id,
            original_name="capsule.tar.gz",
        )
        capsule = await capsules.record_built(
            session,
            capsule_id=capsule_id,
            manifest=manifest,
            artifact_id=archive.id,
            export_gate=gate,
            requested_by=env.owner.id,
            approval_ttl_seconds=3600,
        )
        return capsule.pending_approval_id, archive.id


@pytest.mark.req("FR-36", "TH-11", "T-21")
@pytest.mark.security
async def test_capsule_export_requires_single_use_approval(env, code) -> None:
    project, case, run_id = await _completed_run(env)
    requested = await env.client.post(
        f"/api/v1/runs/{run_id}/capsules", json={"idempotency_key": "cap-1"}, headers=env.owner.headers
    )
    assert requested.status_code == 202, requested.text
    capsule = requested.json()
    assert capsule["verification_state"] == "PENDING"
    forbidden = await env.client.post(
        f"/api/v1/runs/{run_id}/capsules",
        json={"idempotency_key": "cap-2", "include_source": True},
        headers=env.owner.headers,
    )
    assert forbidden.status_code == 403
    assert code(forbidden) == "POLICY_DENIED"

    approval_id, artifact_id = await _build_capsule(env, project, capsule["id"], run_id, case["id"])
    assert approval_id
    manifest = await env.client.get(f"/api/v1/capsules/{capsule['id']}/manifest", headers=env.owner.headers)
    assert manifest.status_code == 200
    assert manifest.json()["manifest"]["files"][0]["path"] == "README.md"

    needs_approval = await env.client.post(f"/api/v1/artifacts/{artifact_id}/download-link", headers=env.owner.headers)
    assert needs_approval.status_code == 403
    assert code(needs_approval) == "APPROVAL_REQUIRED"
    assert needs_approval.json()["error"]["details"]["approval_id"] == approval_id

    approval = (await env.client.get(f"/api/v1/approvals/{approval_id}", headers=env.owner.headers)).json()
    decided = await env.client.post(
        f"/api/v1/approvals/{approval_id}/decide",
        json={"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]},
        headers=env.owner.headers,
    )
    assert decided.json()["status"] == "APPROVED"

    link = await env.client.post(f"/api/v1/artifacts/{artifact_id}/download-link", headers=env.owner.headers)
    assert link.status_code == 200
    url = urlparse(link.json()["url"])
    download = await env.client.get(url.path, params=parse_qs(url.query))
    assert download.status_code == 200 and download.content == ARCHIVE
    reused = await env.client.get(url.path, params=parse_qs(url.query))
    assert reused.status_code == 409
    after = (await env.client.get(f"/api/v1/approvals/{approval_id}", headers=env.owner.headers)).json()
    assert after["status"] == "CONSUMED"


@pytest.mark.req("FR-36", "T-16", "T-29")
@pytest.mark.security
async def test_manifest_change_after_approval_blocks_export(env, code) -> None:
    project, case, run_id = await _completed_run(env)
    capsule = (
        await env.client.post(
            f"/api/v1/runs/{run_id}/capsules", json={"idempotency_key": "cap"}, headers=env.owner.headers
        )
    ).json()
    approval_id, artifact_id = await _build_capsule(env, project, capsule["id"], run_id, case["id"])
    approval = (await env.client.get(f"/api/v1/approvals/{approval_id}", headers=env.owner.headers)).json()
    await env.client.post(
        f"/api/v1/approvals/{approval_id}/decide",
        json={"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]},
        headers=env.owner.headers,
    )
    link = (await env.client.post(f"/api/v1/artifacts/{artifact_id}/download-link", headers=env.owner.headers)).json()
    async with env.tx() as session:
        await session.execute(
            update(Capsule).where(Capsule.id == capsule["id"]).values(manifest_hash="sha256:" + "f" * 64)
        )
    url = urlparse(link["url"])
    tampered = await env.client.get(url.path, params=parse_qs(url.query))
    assert tampered.status_code == 403
    assert code(tampered) == "APPROVAL_SCOPE_MISMATCH"


@pytest.mark.req("FR-36", "FR-05", "T-10")
@pytest.mark.security
async def test_blocked_privacy_gate_never_exports(env, code) -> None:
    project, case, run_id = await _completed_run(env)
    capsule = (
        await env.client.post(
            f"/api/v1/runs/{run_id}/capsules", json={"idempotency_key": "blocked"}, headers=env.owner.headers
        )
    ).json()
    approval_id, artifact_id = await _build_capsule(
        env, project, capsule["id"], run_id, case["id"], gate=ExportGate.BLOCKED
    )
    assert approval_id is None
    response = await env.client.post(f"/api/v1/artifacts/{artifact_id}/download-link", headers=env.owner.headers)
    assert response.status_code == 403
    assert code(response) == "POLICY_DENIED"
    state = (await env.client.get(f"/api/v1/capsules/{capsule['id']}", headers=env.owner.headers)).json()
    assert state["verification_state"] == "BLOCKED"


@pytest.mark.req("FR-37", "FR-39")
async def test_capsule_replay_and_verify_fix_enqueue_runs(env) -> None:
    project, case, run_id = await _completed_run(env)
    capsule = (
        await env.client.post(
            f"/api/v1/runs/{run_id}/capsules", json={"idempotency_key": "replay"}, headers=env.owner.headers
        )
    ).json()
    unbuilt = await env.client.post(
        f"/api/v1/capsules/{capsule['id']}/replays", json={"idempotency_key": "r0"}, headers=env.owner.headers
    )
    assert unbuilt.status_code == 409
    await _build_capsule(env, project, capsule["id"], run_id, case["id"])
    missing_source = await env.client.post(
        f"/api/v1/capsules/{capsule['id']}/replays", json={"idempotency_key": "r1"}, headers=env.owner.headers
    )
    assert missing_source.status_code == 422
    source = await env.client.post(
        f"/api/v1/projects/{project['id']}/sources",
        json={"kind": "git_revision", "repo_uri": "https://git.example.test/shop.git", "commit": "c" * 40},
        headers=env.owner.headers,
    )
    assert source.status_code == 201, source.text
    replay = await env.client.post(
        f"/api/v1/capsules/{capsule['id']}/replays",
        json={"idempotency_key": "r2", "source_id": source.json()["id"]},
        headers=env.owner.headers,
    )
    assert replay.status_code == 202, replay.text
    assert replay.json()["kind"] == "replay"
    fix = await env.client.post(
        f"/api/v1/capsules/{capsule['id']}/verify-fix",
        json={"idempotency_key": "f1", "source_id": source.json()["id"]},
        headers=env.owner.headers,
    )
    assert fix.status_code == 202, fix.text
    assert fix.json()["kind"] == "verify_fix"


@pytest.mark.req("FR-43", "FR-44", "T-25")
async def test_project_deletion_flow_cancels_runs_and_removes_content(env) -> None:
    from .conftest import PNG_BYTES

    project = await env.create_project("Doomed")
    case = await env.create_case(project["id"])
    run = await env.create_run(case["id"])
    uploaded = await env.client.post(
        f"/api/v1/projects/{project['id']}/artifacts",
        files={"file": ("s.png", PNG_BYTES, "image/png")},
        data={"role": "screenshot"},
        headers=env.owner.headers,
    )
    assert uploaded.status_code == 201
    requested = await env.client.delete(f"/api/v1/projects/{project['id']}", headers=env.owner.headers)
    assert requested.status_code == 202
    approval = requested.json()
    assert approval["approval_type"] == "DELETE_PROJECT"
    decided = await env.client.post(
        f"/api/v1/approvals/{approval['id']}/decide",
        json={"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]},
        headers=env.owner.headers,
    )
    assert decided.status_code == 200
    blocked_write = await env.client.post(
        f"/api/v1/projects/{project['id']}/cases", json={"title": "late"}, headers=env.owner.headers
    )
    assert blocked_write.status_code == 409
    async with env.tx() as session:
        result = await deletion.process_project_deletion(
            session, project_id=project["id"], ports=env.ports, actor=env.owner.id
        )
    assert result.done is True
    assert result.cancelled_runs == [run["id"]]
    assert result.deleted_artifacts == 1
    async with env.session() as session:
        status = (await session.execute(select(Project.status).where(Project.id == project["id"]))).scalar_one()
        run_status = (await session.execute(select(Run.status).where(Run.id == run["id"]))).scalar_one()
        case_state = (await session.execute(select(Case.state).where(Case.id == case["id"]))).scalar_one()
        jobs = (
            (await session.execute(select(OutboxMessage.event_type).where(OutboxMessage.aggregate_id == project["id"])))
            .scalars()
            .all()
        )
    assert status.value == "DELETED"
    assert run_status == RunStatus.CANCELLED
    assert case_state.value == "DELETED"
    assert "project.delete" in jobs
    assert all(ref.project_id != project["id"] for ref, _ in env.store.objects.values())
    gone = await env.client.post(f"/api/v1/artifacts/{uploaded.json()['id']}/download-link", headers=env.owner.headers)
    assert gone.status_code == 404
    listing = await env.client.get("/api/v1/projects", headers=env.owner.headers)
    assert project["id"] not in [p["id"] for p in listing.json()["items"]]


def _git(repo: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test"})
    env.update({"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"})
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env, timeout=60
    ).stdout.strip()


@pytest.mark.req("FR-07", "TH-05")
@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed on this host")
async def test_local_git_revision_snapshot_excludes_secrets(env, tmp_path: Path) -> None:
    repo = tmp_path / "shop"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (repo / ".env").write_text("DB_PASSWORD=hunter2\n", encoding="utf-8")
    (repo / "uncommitted.txt").write_text("not in the commit\n", encoding="utf-8")
    _git(repo, "add", "app.py", ".env")
    _git(repo, "commit", "-q", "-m", "init")
    commit = _git(repo, "rev-parse", "HEAD")
    project = await env.create_project("Git")
    response = await env.client.post(
        f"/api/v1/projects/{project['id']}/sources",
        json={"kind": "git_revision", "repo_path": str(repo), "ref": "HEAD"},
        headers=env.owner.headers,
    )
    assert response.status_code == 201, response.text
    source = response.json()
    assert source["commit_sha"] == commit
    snapshot = next(data for ref, data in env.store.objects.values() if ref.media_type == "application/x-tar")
    archive = tmp_path / "snap.tar"
    archive.write_bytes(snapshot)
    with tarfile.open(archive) as tar:
        names = tar.getnames()
    assert any(name.endswith("app.py") for name in names)
    assert not any(name.endswith(".env") for name in names)
    assert not any(name.endswith("uncommitted.txt") for name in names)

    relative = await env.client.post(
        f"/api/v1/projects/{project['id']}/sources",
        json={"kind": "git_revision", "repo_path": "relative/path"},
        headers=env.owner.headers,
    )
    assert relative.status_code == 422
    dirty = await env.client.post(
        f"/api/v1/projects/{project['id']}/sources",
        json={"kind": "git_revision", "repo_path": str(repo), "include_uncommitted": True},
        headers=env.owner.headers,
    )
    assert dirty.status_code == 422
    hosted = await env.client.post(
        f"/api/v1/projects/{project['id']}/sources",
        json={"kind": "github", "repo_uri": "https://github.com/o/r", "commit": "d" * 40},
        headers=env.owner.headers,
    )
    assert hosted.status_code == 422
