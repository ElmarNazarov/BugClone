# SPDX-License-Identifier: Apache-2.0
"""Source snapshots on the worker: ``{BUGCLONE_HOME}/snapshots/<sha256>/`` (guide §4, FR-07, TH-02).

The API stores a deterministic tar of the approved revision in the artifact store. The worker
verifies its SHA-256 and extracts **regular files only** into a jail: links, devices, absolute or
traversing names, drive letters, backslashes, Windows device names and over-long or over-large
archives are refused or skipped. Nothing from the snapshot is executed here; builds happen only in
the sandbox runner (offline unless dependency egress was approved).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import tarfile
import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from bugclone_domain.errors import IntegrityError, ValidationFailedError
from bugclone_domain.ids import new_id

MAX_FILES = 50_000
MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
MAX_NAME_LENGTH = 1024
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_WINDOWS_DEVICES = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
_FORBIDDEN_CHARS = set('<>:"|?*\\') | {chr(c) for c in range(32)}


@dataclass(frozen=True)
class SnapshotCheckout:
    """A materialized source: ``root`` is the snapshot, ``app_dir`` its ``subdir`` (the app root)."""

    root: Path
    app_dir: Path
    snapshot_sha256: str | None
    commit: str | None
    subdir: str | None
    files: int = 0


def safe_member_parts(name: str) -> list[str] | None:
    """Validated path parts of a tar member, or ``None`` when the name must be skipped."""
    if not name or len(name) > MAX_NAME_LENGTH or "\\" in name or name.startswith("/"):
        return None
    parts = [p for p in PurePosixPath(name).parts if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    if re.match(r"^[A-Za-z]:", parts[0]):
        return None
    for part in parts:
        if any(ch in _FORBIDDEN_CHARS for ch in part) or part.endswith((" ", ".")):
            return None
        if part.split(".", 1)[0].lower() in _WINDOWS_DEVICES:
            return None
    return parts


def extract_regular_files(
    tar_path: Path, dest: Path, *, max_files: int = MAX_FILES, max_total_bytes: int = MAX_TOTAL_BYTES
) -> tuple[int, list[str]]:
    """Extract regular files of ``tar_path`` below ``dest`` (created). Returns ``(count, skipped)``."""
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    count = 0
    total = 0
    skipped: list[str] = []
    seen: set[str] = set()
    with tarfile.open(tar_path, mode="r:*") as tar:
        for member in tar:
            if not member.isfile():
                if not member.isdir():
                    skipped.append(f"non-regular:{member.name[:200]}")
                continue
            parts = safe_member_parts(member.name)
            if parts is None:
                skipped.append(f"unsafe-name:{member.name[:200]}")
                continue
            folded = "/".join(parts).casefold()
            if folded in seen:
                skipped.append(f"duplicate:{member.name[:200]}")
                continue
            seen.add(folded)
            count += 1
            total += member.size
            if count > max_files or total > max_total_bytes:
                raise ValidationFailedError(
                    "source snapshot exceeds the extraction limits",
                    details={"max_files": max_files, "max_total_bytes": max_total_bytes},
                )
            target = root.joinpath(*parts)
            resolved = target.resolve()
            if root != resolved and root not in resolved.parents:
                skipped.append(f"outside:{member.name[:200]}")
                continue
            handle = tar.extractfile(member)
            if handle is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with handle, open(target, "wb") as out:
                shutil.copyfileobj(handle, out, 1024 * 1024)
            mode = 0o755 if member.mode & 0o111 else 0o644
            os.chmod(target, mode)
    return count, skipped


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def snapshots_root(home: Path) -> Path:
    return home / "snapshots"


def snapshot_dir(home: Path, sha256: str) -> Path:
    if not _SHA256.match(sha256):
        raise ValidationFailedError("snapshot digest must be 64 lowercase hex characters")
    return snapshots_root(home) / sha256


def _marker(home: Path, sha256: str) -> Path:
    return snapshots_root(home) / f"{sha256}.ready.json"


def cached_snapshot(home: Path, sha256: str) -> Path | None:
    """The extracted snapshot directory when a previous extraction completed, else ``None``."""
    directory = snapshot_dir(home, sha256)
    return directory if directory.is_dir() and _marker(home, sha256).is_file() else None


_INSTALL_LOCKS: dict[str, threading.Lock] = {}
_INSTALL_LOCKS_GUARD = threading.Lock()


def _install_lock(sha256: str) -> threading.Lock:
    with _INSTALL_LOCKS_GUARD:
        return _INSTALL_LOCKS.setdefault(sha256, threading.Lock())


def install_snapshot_tar(home: Path, tar_path: Path, expected_sha256: str) -> tuple[Path, int]:
    """Verify ``tar_path`` against ``expected_sha256`` and extract it into the snapshot cache.

    Concurrent installs of one digest (several runs of a case starting together) are serialized; a
    completed snapshot directory is never replaced while another run may be reading it. Only a
    directory without its ready marker (an interrupted extraction) is removed and extracted again."""
    if file_sha256(tar_path) != expected_sha256:
        raise IntegrityError("source snapshot does not match its recorded digest")
    with _install_lock(expected_sha256):
        existing = cached_snapshot(home, expected_sha256)
        if existing is not None:
            return existing, 0
        target = snapshot_dir(home, expected_sha256)
        staging = snapshots_root(home) / f".staging-{new_id()}"
        try:
            count, skipped = extract_regular_files(tar_path, staging)
            try:
                os.replace(staging, target)
            except OSError:
                # another process finished the same snapshot meanwhile, or a stale partial directory
                existing = cached_snapshot(home, expected_sha256)
                if existing is not None:
                    return existing, 0
                shutil.rmtree(target, ignore_errors=True)
                os.replace(staging, target)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
        _marker(home, expected_sha256).write_text(
            json.dumps({"sha256": expected_sha256, "files": count, "skipped": skipped[:200]}), encoding="utf-8"
        )
        return target, count


def resolve_app_dir(root: Path, subdir: str | None) -> Path:
    if not subdir:
        return root
    parts = safe_member_parts(subdir.strip("/"))
    if parts is None:
        raise ValidationFailedError("source subdir is not a safe relative path")
    app_dir = root.joinpath(*parts)
    if not app_dir.is_dir():
        raise ValidationFailedError("source subdir does not exist in the snapshot")
    return app_dir


async def materialize_source(ctx: Any, source: Any) -> SnapshotCheckout:
    """Extract the snapshot of a registered ``Source`` row (cached by digest)."""
    from bugclone_api.db.models import Artifact
    from bugclone_api.services.artifacts import to_ref

    sha = source.snapshot_sha256
    if not source.snapshot_artifact_id or not sha:
        raise ValidationFailedError(
            "the source is registered by reference only; a snapshot is required to build the application",
            details={
                "source_id": source.id,
                "remediation": "register the source from a local repository path or a workspace snapshot",
            },
        )
    cached = cached_snapshot(ctx.home, sha)
    if cached is None:
        async with ctx.database.session() as session:
            artifact = await session.get(Artifact, source.snapshot_artifact_id)
            if artifact is None:
                raise ValidationFailedError("source snapshot artifact is missing", details={"source_id": source.id})
            ref = to_ref(artifact)
        tmp_dir = ctx.home / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tar_path = tmp_dir / f"snapshot-{new_id()}.tar"
        try:
            await ctx.artifacts.copy_to_path(ref, tar_path)
            cached, _ = await asyncio.to_thread(install_snapshot_tar, ctx.home, tar_path, sha)
        finally:
            tar_path.unlink(missing_ok=True)
    app_dir = resolve_app_dir(cached, source.subdir)
    return SnapshotCheckout(
        root=cached, app_dir=app_dir, snapshot_sha256=sha, commit=source.commit_sha, subdir=source.subdir
    )
