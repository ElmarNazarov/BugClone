# SPDX-License-Identifier: Apache-2.0
"""Filesystem content-addressed store (guide §6 ``FilesystemCAS``, Master §6.1, FR-04, TH-07).

Layout under ``root`` (``{BUGCLONE_HOME}/cas`` by default)::

    tmp/<random>.part                                   streaming uploads in progress
    quarantine/<artifact_id>.bin + .json                quarantined bytes + metadata (raw, restricted)
    projects/<pid>/<classification>/<sha[:2]>/<sha>     published blobs (dedup per project+classification)
    projects/<pid>/<classification>/<sha[:2]>/<sha>.refs/<artifact_id>   reference markers
    refs/<pid>/<artifact_id>.json                       artifact -> blob mapping (ArtifactRef)

Writes are atomic (temp file + ``os.replace``), digests are computed while streaming, and every path
component is a validated id/digest/enum, so traversal is impossible. ``os.replace`` is retried on
Windows sharing violations. On Windows, paths that would exceed ``MAX_PATH`` are used in their
extended-length form (``\\\\?\\``), so a long ``BUGCLONE_HOME`` works without the LongPathsEnabled policy; a
path the host still refuses raises ``StoragePathTooLongError`` (503) instead of a raw ``OSError``.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import json
import os
import secrets
import shutil
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO, TypeVar

from bugclone_artifacts.access import check_read_access
from bugclone_artifacts.errors import ArtifactNotFoundError, StoragePathTooLongError
from bugclone_artifacts.ids import (
    blob_key,
    quarantine_key,
    safe_classification,
    safe_id,
    safe_media_type,
    safe_sha256,
)
from bugclone_artifacts.streams import CHUNK_SIZE, UploadSource, spool_to_file
from bugclone_domain.enums import ArtifactStatus, DataClassification
from bugclone_domain.errors import ConflictError, IntegrityError, PolicyDeniedError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.protocols import ArtifactRef, Principal, ScanReceipt

T = TypeVar("T")

_REPLACE_ATTEMPTS = 20
#: Paths at least this long use the extended-length form on Windows (MAX_PATH is 260 including the NUL;
#: the margin covers temp suffixes such as ``.part`` added to a directory below the limit).
WINDOWS_LONG_PATH_THRESHOLD = 240
_EXTENDED_PREFIX = "\\\\?\\"
_ERROR_FILENAME_EXCED_RANGE = 206
_ERROR_PATH_NOT_FOUND = 3


def long_path(path: Path, *, force: bool = False) -> Path:
    """Extended-length (``\\\\?\\``) form of an absolute Windows path near or above ``MAX_PATH``.

    Identity on other platforms, for relative paths, for paths that already carry the prefix and for short
    paths (unless ``force``). UNC paths become ``\\\\?\\UNC\\server\\share\\...``.
    """
    if os.name != "nt":
        return path
    text = str(path)
    if text.startswith(_EXTENDED_PREFIX) or not path.is_absolute():
        return path
    if not force and len(text) < WINDOWS_LONG_PATH_THRESHOLD:
        return path
    if text.startswith("\\\\"):
        return Path(_EXTENDED_PREFIX + "UNC\\" + text[2:])
    return Path(_EXTENDED_PREFIX + text)


def is_path_too_long_error(exc: OSError) -> bool:
    """True for the host's "path too long" failures (ENAMETOOLONG, Windows 206, or Windows 3 on a long path)."""
    if exc.errno == errno.ENAMETOOLONG:
        return True
    winerror = getattr(exc, "winerror", None)
    if winerror == _ERROR_FILENAME_EXCED_RANGE:
        return True
    if winerror == _ERROR_PATH_NOT_FOUND:
        names = [os.fsdecode(name) for name in (exc.filename, exc.filename2) if name is not None]
        return any(len(name) >= 260 and not name.startswith(_EXTENDED_PREFIX) for name in names)
    return False


@contextlib.contextmanager
def translate_path_errors() -> Iterator[None]:
    """Re-raise the host's "path too long" ``OSError`` as :class:`StoragePathTooLongError`."""
    try:
        yield
    except OSError as exc:
        if is_path_too_long_error(exc):
            names = [os.fsdecode(n) for n in (exc.filename, exc.filename2) if n is not None]
            raise StoragePathTooLongError(max((len(n) for n in names), default=0)) from exc
        raise


def _replace(src: Path, dst: Path) -> None:
    """``os.replace`` with retries: on Windows a reader holding ``dst`` open causes a sharing violation."""
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.01 * (attempt + 1))


def _unlink(path: Path) -> bool:
    for attempt in range(_REPLACE_ATTEMPTS):
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False
        except PermissionError:
            if attempt == _REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.01 * (attempt + 1))
    return False


def _hash_file(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK_SIZE), b""):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


class FilesystemCAS:
    """Local content-addressed artifact store implementing ``bugclone_domain.protocols.ArtifactStore``."""

    backend = "fs"

    def __init__(self, root: Path) -> None:
        self.root = Path(root).expanduser().resolve()
        with translate_path_errors():
            for sub in ("tmp", "quarantine", "projects", "refs"):
                long_path(self.root / sub).mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ paths
    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):
            raise ValidationFailedError("storage key escapes the store root")
        return long_path(path)

    def _quarantine_paths(self, artifact_id: str) -> tuple[Path, Path]:
        base = self._path(quarantine_key(artifact_id))
        return long_path(base.with_name(f"{artifact_id}.bin")), long_path(base.with_name(f"{artifact_id}.json"))

    def _ref_path(self, project_id: str, artifact_id: str) -> Path:
        return self._path(f"refs/{project_id}/{artifact_id}.json")

    def _marker_dir(self, blob: Path) -> Path:
        return long_path(blob.with_name(blob.name + ".refs"))

    @staticmethod
    def _marker(markers: Path, artifact_id: str) -> Path:
        return long_path(markers / artifact_id)

    def _write_json_atomic(self, path: Path, payload: dict[str, object]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path(f"tmp/{secrets.token_hex(16)}.json")
        with tmp.open("x", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        _replace(tmp, path)

    @staticmethod
    def _read_json(path: Path) -> dict[str, object] | None:
        try:
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return None
        return data if isinstance(data, dict) else None

    async def _run(self, fn: Callable[[], T]) -> T:
        return await asyncio.to_thread(self._locked, fn)

    def _locked(self, fn: Callable[[], T]) -> T:
        with self._lock, translate_path_errors():
            return fn()

    # ------------------------------------------------------------------ write path
    async def put_quarantined(
        self, project_id: str, stream: UploadSource, media_type: str, max_bytes: int
    ) -> ArtifactRef:
        """Stream an upload into quarantine. Assigns a UUIDv7 ``artifact_id``; raises
        ``PayloadTooLargeError`` (413) as soon as more than ``max_bytes`` arrive."""
        project_id = safe_id(project_id, field="project_id")
        media_type = safe_media_type(media_type)
        if not isinstance(max_bytes, int) or max_bytes <= 0:
            raise ValidationFailedError("max_bytes must be a positive integer")
        artifact_id = new_id()
        tmp = self._path(f"tmp/{secrets.token_hex(16)}.part")
        try:
            with translate_path_errors(), tmp.open("xb") as fh:
                spooled = await spool_to_file(stream, fh, max_bytes)
                await asyncio.to_thread(os.fsync, fh.fileno())
        except BaseException:
            await asyncio.to_thread(_unlink, tmp)
            raise
        ref = ArtifactRef(
            artifact_id=artifact_id,
            project_id=project_id,
            sha256=spooled.sha256,
            bytes=spooled.size,
            media_type=media_type,
            classification=DataClassification.PROJECT_RESTRICTED,
            status=ArtifactStatus.QUARANTINED.value,
            storage_key=quarantine_key(artifact_id),
        )
        bin_path, meta_path = self._quarantine_paths(artifact_id)

        def _commit() -> None:
            _replace(tmp, bin_path)
            meta = ref.model_dump(mode="json")
            meta["created_at"] = datetime.now(UTC).isoformat()
            self._write_json_atomic(meta_path, meta)

        try:
            await self._run(_commit)
        except BaseException:
            await asyncio.to_thread(_unlink, tmp)
            await asyncio.to_thread(_unlink, bin_path)
            raise
        return ref

    async def publish(self, artifact_id: str, review: ScanReceipt) -> ArtifactRef:
        """Move a quarantined artifact to ``projects/<pid>/<classification>/<sha[:2]>/<sha>`` after a
        passed scan. The digest is re-verified; identical content in the same project and
        classification is stored once. Re-publishing with the same classification is idempotent."""
        artifact_id = safe_id(artifact_id, field="artifact_id")
        if review.artifact_id != artifact_id:
            raise ValidationFailedError("scan receipt belongs to a different artifact")
        if not review.passed:
            raise PolicyDeniedError(
                "scan did not pass; artifact stays quarantined", details={"artifact_id": artifact_id}
            )
        classification = safe_classification(review.classification)
        return await self._run(lambda: self._publish_sync(artifact_id, classification))

    def _find_published(self, artifact_id: str) -> ArtifactRef | None:
        for project_dir in long_path(self.root / "refs", force=True).iterdir():
            candidate = long_path(project_dir / f"{artifact_id}.json")
            data = self._read_json(candidate)
            if data is not None:
                return ArtifactRef.model_validate(data)
        return None

    def _publish_sync(self, artifact_id: str, classification: DataClassification) -> ArtifactRef:
        bin_path, meta_path = self._quarantine_paths(artifact_id)
        meta = self._read_json(meta_path)
        if meta is None:
            existing = self._find_published(artifact_id)
            if existing is None:
                raise ArtifactNotFoundError("quarantined artifact not found")
            if existing.classification != classification:
                raise ConflictError(
                    "artifact already published with a different classification",
                    details={"artifact_id": artifact_id, "classification": existing.classification.value},
                )
            return existing
        quarantined = ArtifactRef.model_validate(meta)
        project_id = safe_id(quarantined.project_id, field="project_id")
        sha = safe_sha256(quarantined.sha256)
        blob = self._path(blob_key(project_id, classification, sha))
        if bin_path.exists():
            digest, size = _hash_file(bin_path)
            if digest != sha or size != quarantined.bytes:
                raise IntegrityError(
                    "quarantined content does not match its recorded digest", details={"artifact_id": artifact_id}
                )
            blob.parent.mkdir(parents=True, exist_ok=True)
            if blob.exists() and _hash_file(blob) == (sha, size):
                _unlink(bin_path)  # dedup within project + classification
            else:
                _replace(bin_path, blob)  # new content, or self-heal a damaged blob with verified bytes
        elif not blob.exists():
            raise IntegrityError("quarantined content is missing", details={"artifact_id": artifact_id})
        markers = self._marker_dir(blob)
        markers.mkdir(parents=True, exist_ok=True)
        self._marker(markers, artifact_id).touch(exist_ok=True)
        ref = quarantined.model_copy(
            update={
                "classification": classification,
                "status": ArtifactStatus.PUBLISHED.value,
                "storage_key": blob_key(project_id, classification, sha),
            }
        )
        self._write_json_atomic(self._ref_path(project_id, artifact_id), ref.model_dump(mode="json"))
        _unlink(meta_path)
        return ref

    async def put_bytes(
        self, project_id: str, data: bytes, media_type: str, classification: DataClassification
    ) -> ArtifactRef:
        """Quarantine + publish in one step for trusted internal outputs (fixtures, receipts, reports)."""
        quarantined = await self.put_quarantined(project_id, bytes(data), media_type, max(len(data), 1))
        receipt = ScanReceipt(
            artifact_id=quarantined.artifact_id,
            passed=True,
            classification=safe_classification(classification),
            notes=["trusted internal output"],
        )
        return await self.publish(quarantined.artifact_id, receipt)

    # ------------------------------------------------------------------ read path
    def _load_ref_sync(self, project_id: str, artifact_id: str) -> ArtifactRef:
        data = self._read_json(self._ref_path(project_id, artifact_id))
        if data is None:
            raise ArtifactNotFoundError()
        ref = ArtifactRef.model_validate(data)
        if ref.project_id != project_id or ref.artifact_id != artifact_id:
            raise IntegrityError("artifact reference is inconsistent", details={"artifact_id": artifact_id})
        return ref

    async def get_ref(self, project_id: str, artifact_id: str) -> ArtifactRef:
        """Published reference for a trusted caller (no principal check)."""
        project_id = safe_id(project_id, field="project_id")
        artifact_id = safe_id(artifact_id, field="artifact_id")
        return await asyncio.to_thread(self._load_ref_sync, project_id, artifact_id)

    async def get_quarantined(self, artifact_id: str) -> ArtifactRef:
        artifact_id = safe_id(artifact_id, field="artifact_id")
        _, meta_path = self._quarantine_paths(artifact_id)
        data = await asyncio.to_thread(self._read_json, meta_path)
        if data is None:
            raise ArtifactNotFoundError("quarantined artifact not found")
        return ArtifactRef.model_validate(data)

    def _expected_path(self, ref: ArtifactRef) -> Path:
        artifact_id = safe_id(ref.artifact_id, field="artifact_id")
        project_id = safe_id(ref.project_id, field="project_id")
        sha = safe_sha256(ref.sha256)
        if ref.status == ArtifactStatus.QUARANTINED.value:
            key = quarantine_key(artifact_id)
            path = self._quarantine_paths(artifact_id)[0]
        else:
            key = blob_key(project_id, safe_classification(ref.classification), sha)
            path = self._path(key)
        if ref.storage_key != key:
            raise IntegrityError(
                "storage key does not match the artifact reference", details={"artifact_id": artifact_id}
            )
        return path

    async def get_stream(self, project_id: str, artifact_id: str, principal: Principal) -> AsyncIterator[bytes]:
        """Authorize, then return an async iterator over the published bytes. Inaccessible or
        unknown artifacts raise ``ArtifactNotFoundError`` before any byte is produced; the digest
        is verified while streaming (``IntegrityError`` at the end on mismatch)."""
        project_id = safe_id(project_id, field="project_id")
        artifact_id = safe_id(artifact_id, field="artifact_id")
        if principal.project_roles.get(project_id) is None and not principal.is_bootstrap_admin:
            raise ArtifactNotFoundError()
        ref = await asyncio.to_thread(self._load_ref_sync, project_id, artifact_id)
        check_read_access(principal, project_id, ref.classification)
        path = self._expected_path(ref)
        try:
            with translate_path_errors():
                fh = await asyncio.to_thread(path.open, "rb")
        except FileNotFoundError as exc:
            raise ArtifactNotFoundError() from exc
        return self._stream_file(fh, ref)

    async def _stream_file(self, fh: BinaryIO, ref: ArtifactRef) -> AsyncIterator[bytes]:
        hasher = hashlib.sha256()
        size = 0
        try:
            while True:
                chunk = await asyncio.to_thread(fh.read, CHUNK_SIZE)
                if not chunk:
                    break
                hasher.update(chunk)
                size += len(chunk)
                yield chunk
        finally:
            await asyncio.to_thread(fh.close)
        if hasher.hexdigest() != ref.sha256 or size != ref.bytes:
            raise IntegrityError("stored content does not match its digest", details={"artifact_id": ref.artifact_id})

    async def read_bytes(self, ref: ArtifactRef) -> bytes:
        """Read and verify the whole artifact (quarantined or published) for trusted internal use."""
        path = self._expected_path(ref)

        def _read() -> bytes:
            if (
                ref.status != ArtifactStatus.QUARANTINED.value
                and not self._marker(self._marker_dir(path), ref.artifact_id).exists()
            ):
                raise ArtifactNotFoundError()
            try:
                return path.read_bytes()
            except FileNotFoundError as exc:
                raise ArtifactNotFoundError() from exc

        with translate_path_errors():
            data = await asyncio.to_thread(_read)
        if hashlib.sha256(data).hexdigest() != ref.sha256:
            raise IntegrityError("stored content does not match its digest", details={"artifact_id": ref.artifact_id})
        return data

    def local_path(self, ref: ArtifactRef) -> Path | None:
        """Filesystem path of the artifact bytes (read-only use), or ``None`` if absent."""
        path = self._expected_path(ref)
        return path if path.is_file() else None

    async def copy_to_path(self, ref: ArtifactRef, dest: Path) -> Path:
        """Materialize verified bytes at ``dest`` (e.g. for decoders that need a file path)."""
        data = await self.read_bytes(ref)
        dest = Path(dest)
        target = long_path(dest.absolute())

        def _write() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = long_path(target.with_name(f".{target.name}.{secrets.token_hex(8)}.part"))
            tmp.write_bytes(data)
            _replace(tmp, target)

        with translate_path_errors():
            await asyncio.to_thread(_write)
        return dest

    # ------------------------------------------------------------------ delete / housekeeping
    async def delete(self, ref: ArtifactRef) -> bool:
        """Remove one artifact reference; the blob is deleted when no reference remains."""
        path = self._expected_path(ref)
        if ref.status == ArtifactStatus.QUARANTINED.value:

            def _delete_quarantined() -> bool:
                removed = _unlink(path)
                return _unlink(self._quarantine_paths(ref.artifact_id)[1]) or removed

            return await self._run(_delete_quarantined)

        def _delete_published() -> bool:
            ref_file = self._ref_path(ref.project_id, ref.artifact_id)
            markers = self._marker_dir(path)
            removed = _unlink(self._marker(markers, ref.artifact_id))
            removed = _unlink(ref_file) or removed
            if markers.exists() and not any(markers.iterdir()):
                markers.rmdir()
            if not markers.exists():
                _unlink(path)
                with contextlib.suppress(OSError):
                    path.parent.rmdir()  # only succeeds when the shard directory is empty
            return removed

        return await self._run(_delete_published)

    async def purge_quarantine(self, older_than_s: float) -> int:
        """Delete abandoned quarantine entries and partial uploads older than ``older_than_s`` (TH-14)."""
        cutoff = time.time() - older_than_s

        def _purge() -> int:
            removed = 0
            for folder in (long_path(self.root / "quarantine", force=True), long_path(self.root / "tmp", force=True)):
                for entry in folder.iterdir():
                    if entry.is_file() and entry.stat().st_mtime < cutoff and _unlink(entry):
                        removed += 1
            return removed

        return await self._run(_purge)

    async def usage_bytes(self, project_id: str | None = None) -> int:
        """Bytes of published blobs (one project or all) — feeds ``artifact_storage_bytes``."""
        base = long_path(self.root / "projects", force=True)
        if project_id is not None:
            base = long_path(self._path(f"projects/{safe_id(project_id, field='project_id')}"), force=True)

        def _sum() -> int:
            if not base.exists():
                return 0
            return sum(p.stat().st_size for p in base.rglob("*") if p.is_file() and p.parent.suffix != ".refs")

        with translate_path_errors():
            return await asyncio.to_thread(_sum)

    async def wipe_project(self, project_id: str) -> None:
        """Remove every published blob and reference of a project (project deletion job)."""
        project_id = safe_id(project_id, field="project_id")

        def _wipe() -> None:
            for key in (f"projects/{project_id}", f"refs/{project_id}"):
                target = self._path(key)
                if target.exists():
                    shutil.rmtree(target)

        await self._run(_wipe)
