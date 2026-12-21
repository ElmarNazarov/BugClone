# SPDX-License-Identifier: Apache-2.0
"""Source registrations (FR-07): immutable revision + optional CAS snapshot; credentials never stored."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Artifact, Project, Source
from bugclone_api.ports import Ports, iter_file
from bugclone_api.services._common import sanitize_text
from bugclone_api.services.artifacts import find_duplicate, require_store, retention_for
from bugclone_api.snapshots import build_git_snapshot, git_available, normalize_subdir
from bugclone_artifacts import long_path
from bugclone_domain.enums import ArtifactRole, ArtifactStatus, DataClassification, SourceKind
from bugclone_domain.errors import BackendUnavailableError, NotFoundError, PolicyDeniedError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import SourceCreate
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_domain.protocols import ScanReceipt

_FULL_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


def redact_repo_uri(uri: str | None) -> str | None:
    """Drop userinfo, query and fragment from a repository URI (credentials never reach the DB)."""
    if not uri:
        return None
    if "://" not in uri:
        # scp-like syntax user@host:path -> host:path
        return sanitize_text(uri.split("@", 1)[-1], max_len=500)
    parts = urlsplit(uri)
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return sanitize_text(urlunsplit((parts.scheme, host, parts.path, "", "")), max_len=500)


async def _store_snapshot_file(
    session: AsyncSession,
    *,
    ports: Ports,
    project: Project,
    path: Path,
    sha256: str,
    size: int,
    created_by: str,
    original_name: str,
) -> Artifact:
    store = require_store(ports)
    classification = DataClassification.PROJECT_RESTRICTED
    existing = await find_duplicate(session, project.id, sha256, classification)
    if existing is not None and existing.status in (ArtifactStatus.VALIDATED, ArtifactStatus.PUBLISHED):
        return existing
    ref = await store.put_quarantined(project.id, iter_file(path), "application/x-tar", size)
    if ref.sha256 != sha256:
        await store.delete(ref)
        raise ValidationFailedError("snapshot content changed while storing")
    ref = await store.publish(
        ref.artifact_id,
        ScanReceipt(
            artifact_id=ref.artifact_id,
            passed=True,
            classification=classification,
            notes=["source snapshot from git objects; secret-like files skipped"],
        ),
    )
    from bugclone_api.services._common import utcnow

    values = {
        "sha256": sha256,
        "media_type": "application/x-tar",
        "bytes": size,
        "storage_key": ref.storage_key,
        "store_artifact_id": ref.artifact_id,
        "classification": classification,
        "status": ArtifactStatus.PUBLISHED,
        "role": ArtifactRole.SOURCE_SNAPSHOT,
        "uploader_id": created_by,
        "original_name": original_name,
        "scan": {
            "findings_count": 0,
            "finding_kinds": [],
            "blocked_external": True,
            "truncated": False,
            "notes": ["source code is never sent externally without EXPORT_PRIVATE_CODE approval"],
            "scanned": False,
        },
        "validation": {"validated": True, "internal": True},
        "reject_reason": None,
        "retention_at": retention_for(ProjectPolicy.model_validate(project.policy), classification, utcnow()),
    }
    if existing is not None:
        for key, value in values.items():
            setattr(existing, key, value)
        artifact = existing
    else:
        artifact = Artifact(id=ref.artifact_id, project_id=project.id, **values)
        session.add(artifact)
    await session.flush()
    return artifact


async def create(
    session: AsyncSession,
    *,
    ports: Ports,
    project: Project,
    created_by: str,
    request: SourceCreate,
    allow_local_paths: bool,
    tmp_dir: Path,
    max_snapshot_bytes: int,
) -> Source:
    subdir = normalize_subdir(request.subdir)
    if request.include_uncommitted:
        raise ValidationFailedError(
            "uncommitted changes are not captured automatically; upload a scanned workspace snapshot "
            "(role source_snapshot) and register it with kind workspace_snapshot"
        )
    source = Source(
        id=new_id(),
        project_id=project.id,
        kind=request.kind,
        repo_uri_redacted=redact_repo_uri(request.repo_uri),
        ref_name=request.ref,
        subdir=subdir,
        adapter_id=request.adapter_id,
        license_note=sanitize_text(request.license_note, max_len=500) if request.license_note else None,
        created_by=created_by,
    )
    if request.kind == SourceKind.WORKSPACE_SNAPSHOT:
        if not request.snapshot_artifact_id:
            raise ValidationFailedError("workspace_snapshot sources require snapshot_artifact_id")
        artifact = await session.get(Artifact, request.snapshot_artifact_id)
        if artifact is None or artifact.project_id != project.id:
            raise NotFoundError("artifact not found")
        if artifact.status not in (ArtifactStatus.VALIDATED, ArtifactStatus.PUBLISHED):
            raise ValidationFailedError(
                "snapshot artifact must be validated before registration", details={"status": artifact.status.value}
            )
        source.snapshot_artifact_id = artifact.id
        source.snapshot_sha256 = artifact.sha256
        source.commit_sha = request.commit if request.commit and _FULL_SHA.match(request.commit) else None
    elif request.repo_path:
        if request.kind != SourceKind.GIT_REVISION:
            raise ValidationFailedError("repo_path is only valid for kind git_revision")
        if not allow_local_paths:
            raise PolicyDeniedError("local repository paths are only accepted from loopback clients in local mode")
        if not git_available():
            raise BackendUnavailableError(
                "git is not installed on the API host", details={"remediation": "install git"}
            )
        repo = Path(request.repo_path)
        if not repo.is_absolute():
            raise ValidationFailedError("repo_path must be an absolute path")
        rev = request.commit or request.ref or "HEAD"
        snapshot_dir = tmp_dir / f"snapshot-{new_id()}"
        try:
            snap = await asyncio.to_thread(
                build_git_snapshot, repo, rev, out_dir=snapshot_dir, max_bytes=max_snapshot_bytes, subdir=subdir
            )
            artifact = await _store_snapshot_file(
                session,
                ports=ports,
                project=project,
                path=snap.tar_path,
                sha256=snap.sha256,
                size=snap.size,
                created_by=created_by,
                original_name=f"{repo.name}-{snap.commit_sha[:12]}.tar",
            )
        finally:
            await asyncio.to_thread(_rmtree, snapshot_dir)
        source.commit_sha = snap.commit_sha
        source.snapshot_artifact_id = artifact.id
        source.snapshot_sha256 = snap.sha256
        source.file_count = snap.file_count
        source.skipped_entries = snap.skipped[:500]
        source.repo_uri_redacted = source.repo_uri_redacted or f"local:{sanitize_text(repo.name, max_len=200)}"
    else:
        if not request.repo_uri or not request.commit or not _FULL_SHA.match(request.commit):
            raise ValidationFailedError(
                "remote sources are registered by reference only and need repo_uri plus a full commit SHA; "
                "fetching private repositories requires the integrations component (FETCH_PRIVATE_REPO approval)"
            )
        source.commit_sha = request.commit
    session.add(source)
    await session.flush()
    return source


def _rmtree(path: Path) -> None:
    import shutil

    shutil.rmtree(long_path(path.absolute(), force=True), ignore_errors=True)
