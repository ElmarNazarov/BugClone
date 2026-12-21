# SPDX-License-Identifier: Apache-2.0
"""Backup and restore of a BugClone home (FT-22, NFR-19).

``backup`` writes one tar archive (``bugclone.backup.v1``):

* ``db/bugclone.db`` - a consistent snapshot of the SQLite metadata database taken with SQLite's online backup
  API (safe while the API and workers keep writing, WAL included), or ``db/postgres.dump`` - a ``pg_dump
  --format=custom`` of the PostgreSQL database (one serializable snapshot). ``pg_dump`` runs from ``PATH``
  when installed with the server's major version, otherwise from the pinned ``postgres`` image
  (``BUGCLONE_PG_TOOLS_IMAGE``, default :data:`DEFAULT_PG_TOOLS_IMAGE`) through Docker when the image has the
  server's major version, otherwise from ``PATH`` anyway; the password is passed through the environment,
  never argv. (A newer client writes statements an older server rejects, such as ``SET transaction_timeout``.)
* ``cas/...`` - the filesystem content-addressed store (objects, refs, markers, quarantine). With the S3 backend
  the objects stay in the bucket (bucket versioning/replication is the operator's backup) and the manifest
  says so.
  ``--exclude-restricted`` (NFR-19: the operator decides about raw/restricted objects) leaves out the
  ``PROJECT_RESTRICTED`` and ``SECRET_REF`` object trees and the quarantine; their metadata rows stay, so the
  restored artifacts exist but have no bytes (downloads fail with not-found) and the manifest counts them.
* ``keys/...`` and ``signing.key`` - the capsule signing key pair and the download-link signing key, so that
  restored capsules keep verifying against the same key id.
* ``MANIFEST.json`` - format, tool version, schema revision, snapshot time and the sha256/size of every file.

Never included: the plaintext owner token (``{home}/token``; run ``bootstrap`` after a restore to issue a new
one), ``tmp``, ``sandboxes``, ``logs``, ``snapshots`` and ``demo-repos``. A backup contains restricted
artifacts and private keys: it is as sensitive as the home itself (written ``0600`` on POSIX).

``restore`` accepts only an empty (or missing) target home and an empty target database, verifies every file
against the manifest while extracting (unlisted, non-regular or unsafe members are rejected), restores the
database at the recorded revision and verifies every audit hash chain. Nothing is overwritten.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import IO, Any

from sqlalchemy.engine import make_url

from bugclone_api.settings import Settings
from bugclone_artifacts import long_path
from bugclone_domain.errors import BackendUnavailableError, ConflictError, IntegrityError, ValidationFailedError
from bugclone_domain.version import TOOL_VERSION

BACKUP_FORMAT = "bugclone.backup.v1"
MANIFEST_NAME = "MANIFEST.json"
SQLITE_MEMBER = "db/bugclone.db"
PG_MEMBER = "db/postgres.dump"
PG_TOOLS_IMAGE_ENV = "BUGCLONE_PG_TOOLS_IMAGE"
#: Pinned client tools image (pg_dump/pg_restore 16 handle PostgreSQL 16 servers; never ``latest``).
DEFAULT_PG_TOOLS_IMAGE = "postgres:16.16-alpine"
KEY_FILES = ("signing.key",)
KEY_DIRS = ("keys",)
RESTRICTED_CLASS_DIRS = frozenset({"PROJECT_RESTRICTED", "SECRET_REF"})
_CHUNK = 1024 * 1024
_LOOPBACK = {"localhost", "127.0.0.1", "::1"}


@dataclass(frozen=True)
class BackupReport:
    archive: str
    archive_sha256: str
    archive_bytes: int
    dialect: str
    schema_revision: str | None
    snapshot_started_at: str
    snapshot_finished_at: str
    finished_at: str
    files: int
    cas_files: int
    missing_objects: int
    duration_seconds: float
    include_restricted: bool = True
    excluded_objects: int = 0
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class RestoreReport:
    home: str
    dialect: str
    schema_revision: str | None
    files: int
    bytes: int
    audit_chains: int
    audit_events: int
    audit_chains_verified: bool
    duration_seconds: float
    notes: list[str] = field(default_factory=list)


def _now() -> datetime:
    return datetime.now(UTC)


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with long_path(path.absolute()).open("rb") as fh:
        while chunk := fh.read(_CHUNK):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _private_open(path: Path) -> IO[bytes]:
    fd = os.open(long_path(path.absolute()), os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    return os.fdopen(fd, "wb")


# ============================================================================== database snapshot
def _sqlite_path(url: str) -> Path:
    parsed = make_url(url)
    if not parsed.database or parsed.database == ":memory:":
        raise ValidationFailedError("an in-memory SQLite database cannot be backed up")
    return Path(parsed.database)


def _sqlite_snapshot(source: Path, target: Path) -> None:
    if not source.is_file():
        raise BackendUnavailableError("metadata database not found", details={"remediation": "run bootstrap first"})
    src = sqlite3.connect(str(source), timeout=30)
    try:
        dst = sqlite3.connect(str(target))
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
        finally:
            dst.close()
    finally:
        src.close()


def _sqlite_revision(path: Path) -> str | None:
    conn = sqlite3.connect(str(path))
    try:
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    return str(row[0]) if row else None


def _sqlite_live_objects(path: Path) -> list[str]:
    conn = sqlite3.connect(str(path))
    try:
        rows = conn.execute("SELECT storage_key FROM artifacts WHERE status IN ('VALIDATED', 'PUBLISHED')").fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    return [str(row[0]) for row in rows if row[0]]


@dataclass(frozen=True)
class _PgTarget:
    host: str
    port: int
    user: str
    password: str | None
    database: str
    server_major: int | None = None


def _pg_target(url: str) -> _PgTarget:
    parsed = make_url(url)
    if not parsed.database:
        raise ValidationFailedError("the PostgreSQL URL has no database name")
    return _PgTarget(
        host=parsed.host or "127.0.0.1",
        port=int(parsed.port or 5432),
        user=parsed.username or "postgres",
        password=parsed.password,
        database=parsed.database,
    )


def _parse_major(text: str) -> int | None:
    """Major version from ``pg_dump (PostgreSQL) 18.7 ...`` or an image tag such as ``16.16-alpine``."""
    match = re.search(r"(?<![\d.])(\d+)(?:\.\d+)?", text)
    return int(match.group(1)) if match else None


def _tool_major(path: str) -> int | None:
    try:
        done = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return _parse_major(done.stdout) if done.returncode == 0 else None


async def _pg_server_major(url: str) -> int | None:
    from sqlalchemy import text

    from bugclone_api.db import Database

    db = Database(url)
    try:
        async with db.engine.connect() as conn:
            value = (await conn.execute(text("SHOW server_version_num"))).scalar_one()
        return int(value) // 10000
    except Exception:  # an unknown version keeps the host client
        return None
    finally:
        await db.dispose()


def _pg_tool(tool: str, target: _PgTarget, args: list[str]) -> tuple[list[str], dict[str, str]]:
    """argv + environment for ``pg_dump``/``pg_restore``.

    The host binary when its major version matches the server's (or the server's is unknown), else the pinned
    Docker image when its major version matches, else the host binary anyway.
    """
    env = {**os.environ}
    if target.password:
        env["PGPASSWORD"] = target.password
    connection = ["--host", target.host, "--port", str(target.port), "--username", target.user]
    local = shutil.which(tool)
    image = os.environ.get(PG_TOOLS_IMAGE_ENV) or DEFAULT_PG_TOOLS_IMAGE
    if local is not None:
        server = target.server_major
        if server is None or _tool_major(local) == server:
            return [local, *connection, *args], env
        tag = image.rsplit(":", 1)[1] if ":" in image.rsplit("/", 1)[-1] else ""
        if shutil.which("docker") is None or _parse_major(tag) != server:
            return [local, *connection, *args], env
    if shutil.which("docker") is None:
        raise BackendUnavailableError(
            f"{tool} is not installed and Docker is not available",
            details={"remediation": f"install the PostgreSQL client tools ({tool}) or Docker"},
        )
    argv = ["docker", "run", "--rm", "-i"]
    if target.host in _LOOPBACK and sys.platform.startswith("linux"):
        # A native Linux engine: the host gateway cannot reach a port published on the loopback only.
        argv.append("--network=host")
    else:
        # Docker Desktop forwards host.docker.internal to the host's loopback.
        connection[1] = "host.docker.internal" if target.host in _LOOPBACK else target.host
        argv.append("--add-host=host.docker.internal:host-gateway")
    if target.password:
        argv += ["-e", "PGPASSWORD"]
    return [*argv, image, tool, *connection, *args], env


def _run_tool(argv: list[str], env: dict[str, str], *, stdin: IO[bytes] | None, stdout: IO[bytes] | None) -> None:
    try:
        completed = subprocess.run(
            argv, stdin=stdin, stdout=stdout, stderr=subprocess.PIPE, env=env, timeout=3600, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BackendUnavailableError(f"{Path(argv[0]).name} failed to run: {type(exc).__name__}") from exc
    if completed.returncode != 0:
        message = completed.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["no output"]
        password = env.get("PGPASSWORD")
        text = message[0].replace(password, "[REDACTED]") if password else message[0]
        raise BackendUnavailableError(
            "PostgreSQL client tool failed", details={"exit_code": completed.returncode, "message": text[:300]}
        )


async def _pg_revision_and_objects(url: str) -> tuple[str | None, list[str]]:
    from sqlalchemy import text

    from bugclone_api.db import Database
    from bugclone_api.db.migrate import current_revision

    db = Database(url)
    try:
        revision = await current_revision(db.engine)
        async with db.engine.connect() as conn:
            rows = await conn.execute(
                text("SELECT storage_key FROM artifacts WHERE status IN ('VALIDATED', 'PUBLISHED')")
            )
            keys = [str(row[0]) for row in rows if row[0]]
        return revision, keys
    finally:
        await db.dispose()


# ============================================================================== backup
def _home_files(root: Path, prefix: str) -> Iterator[tuple[Path, str]]:
    base = long_path(root.absolute(), force=True)
    if not base.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames.sort()
        for name in sorted(filenames):
            full = Path(dirpath) / name
            if full.is_symlink() or not full.is_file():
                continue
            rel = full.relative_to(base).as_posix()
            yield full, f"{prefix}/{rel}"


def is_restricted_member(name: str) -> bool:
    """True for CAS members that hold raw or restricted bytes (``cas/quarantine/...`` and
    ``cas/projects/<pid>/<PROJECT_RESTRICTED|SECRET_REF>/...``)."""
    parts = name.split("/")
    if len(parts) > 2 and parts[0] == "cas" and parts[1] == "quarantine":
        return True
    return len(parts) > 4 and parts[0] == "cas" and parts[1] == "projects" and parts[3] in RESTRICTED_CLASS_DIRS


class _Archive:
    def __init__(self, tar: tarfile.TarFile) -> None:
        self.tar = tar
        self.files: list[dict[str, Any]] = []

    def add(self, path: Path, name: str) -> None:
        sha256, size = _sha256_file(path)
        info = tarfile.TarInfo(name)
        info.size = size
        info.mtime = int(time.time())
        info.mode = 0o600
        with long_path(path.absolute()).open("rb") as fh:
            self.tar.addfile(info, fh)
        self.files.append({"path": name, "sha256": sha256, "bytes": size})

    def add_bytes(self, data: bytes, name: str) -> None:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        info.mtime = int(time.time())
        info.mode = 0o600
        self.tar.addfile(info, io.BytesIO(data))


def create_backup(settings: Settings, out: Path, *, include_restricted: bool = True) -> BackupReport:
    """Write a consistent backup of ``settings.home`` to ``out`` (refuses to overwrite).

    ``include_restricted=False`` leaves raw and restricted objects out of the archive (see the module docs).
    """
    started = time.perf_counter()
    out = out.absolute()
    if out.exists():
        raise ConflictError("the backup file already exists; choose a new name", details={"path": out.name})
    out.parent.mkdir(parents=True, exist_ok=True)
    url = settings.resolved_database_url()
    dialect = make_url(url).get_backend_name()
    staging = out.with_name(f".{out.name}.staging")
    partial = out.with_name(f".{out.name}.partial")
    notes: list[str] = []
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    try:
        snapshot_started = _now()
        if dialect == "sqlite":
            db_file = staging / "bugclone.db"
            _sqlite_snapshot(_sqlite_path(url), db_file)
            snapshot_finished = _now()
            revision = _sqlite_revision(db_file)
            live_objects = _sqlite_live_objects(db_file)
            member = SQLITE_MEMBER
        elif dialect == "postgresql":
            db_file = staging / "postgres.dump"
            target = replace(_pg_target(url), server_major=asyncio.run(_pg_server_major(url)))
            argv, env = _pg_tool(
                "pg_dump", target, ["--format=custom", "--no-owner", "--no-privileges", "--dbname", target.database]
            )
            with db_file.open("wb") as fh:
                _run_tool(argv, env, stdin=None, stdout=fh)
            snapshot_finished = _now()
            revision, live_objects = asyncio.run(_pg_revision_and_objects(url))
            member = PG_MEMBER
        else:
            raise ValidationFailedError(f"unsupported metadata database: {dialect}")
        cas_root = Path(getattr(settings, "cas_root", None) or settings.home / "cas")
        with _private_open(partial) as raw, tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
            archive = _Archive(tar)
            archive.add(db_file, member)
            cas_names: set[str] = set()
            if settings.artifact_backend == "fs":
                for path, name in _home_files(cas_root, "cas"):
                    if not include_restricted and is_restricted_member(name):
                        continue
                    archive.add(path, name)
                    cas_names.add(name)
            else:
                notes.append("artifact objects live in the S3 bucket; back it up with bucket versioning/replication")
            for name in KEY_FILES:
                key = settings.home / name
                if name == "signing.key":
                    key = settings.resolved_signing_key_file()
                if key.is_file():
                    archive.add(key, name)
            for directory in KEY_DIRS:
                for path, name in _home_files(settings.home / directory, directory):
                    archive.add(path, name)
            missing = excluded = 0
            if settings.artifact_backend == "fs":
                absent = [f"cas/{key}" for key in live_objects if f"cas/{key}" not in cas_names]
                excluded = 0 if include_restricted else sum(1 for name in absent if is_restricted_member(name))
                missing = len(absent) - excluded
                if excluded:
                    notes.append(
                        f"{excluded} restricted object(s) were excluded by the backup policy; "
                        "their artifacts are restored without bytes"
                    )
                if missing:
                    notes.append(f"{missing} published object(s) referenced by the snapshot are missing from the CAS")
            notes.append("the plaintext owner token is not included; run 'bootstrap' after restoring")
            manifest = {
                "format": BACKUP_FORMAT,
                "tool_version": TOOL_VERSION,
                "created_at": _now().isoformat(),
                "database": {"dialect": dialect, "member": member, "schema_revision": revision},
                "snapshot_started_at": snapshot_started.isoformat(),
                "snapshot_finished_at": snapshot_finished.isoformat(),
                "artifact_backend": settings.artifact_backend,
                "missing_objects": missing,
                "include_restricted": include_restricted,
                "excluded_objects": excluded,
                "files": archive.files,
                "notes": notes,
            }
            archive.add_bytes(json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8"), MANIFEST_NAME)
        os.replace(partial, out)
    except BaseException:
        with contextlib.suppress(OSError):
            partial.unlink()
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    archive_sha, archive_bytes = _sha256_file(out)
    return BackupReport(
        archive=str(out),
        archive_sha256=archive_sha,
        archive_bytes=archive_bytes,
        dialect=dialect,
        schema_revision=revision,
        snapshot_started_at=snapshot_started.isoformat(),
        snapshot_finished_at=snapshot_finished.isoformat(),
        finished_at=_now().isoformat(),
        files=len(manifest["files"]),
        cas_files=len(cas_names),
        missing_objects=missing,
        duration_seconds=round(time.perf_counter() - started, 3),
        include_restricted=include_restricted,
        excluded_objects=excluded,
        notes=notes,
    )


# ============================================================================== restore
def _safe_member(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or not path.parts or "\\" in name or ":" in path.parts[0]:
        raise IntegrityError("backup contains an unsafe path", details={"member": name[:200]})
    return path


def read_manifest(tar: tarfile.TarFile) -> dict[str, Any]:
    try:
        member = tar.getmember(MANIFEST_NAME)
    except KeyError as exc:
        raise ValidationFailedError("not a BugClone backup: MANIFEST.json is missing") from exc
    handle = tar.extractfile(member)
    if handle is None:
        raise ValidationFailedError("not a BugClone backup: MANIFEST.json is not a file")
    try:
        manifest = json.loads(handle.read(4 * _CHUNK).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValidationFailedError("not a BugClone backup: MANIFEST.json is not valid JSON") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != BACKUP_FORMAT:
        raise ValidationFailedError(f"unsupported backup format (expected {BACKUP_FORMAT})")
    return manifest


def _require_empty_home(home: Path) -> None:
    if home.exists() and (not home.is_dir() or any(home.iterdir())):
        raise ConflictError("restore target home is not empty; restore only into a new, empty home")


def _extract(tar: tarfile.TarFile, manifest: dict[str, Any], home: Path, staging: Path) -> tuple[int, int]:
    expected = {entry["path"]: entry for entry in manifest.get("files", [])}
    database_member = manifest["database"]["member"]
    seen: set[str] = set()
    total = 0
    for member in tar.getmembers():
        if member.name == MANIFEST_NAME:
            continue
        rel = _safe_member(member.name)
        entry = expected.get(member.name)
        if entry is None or not member.isreg():
            raise IntegrityError(
                "backup contains a member that is not in its manifest", details={"member": member.name[:200]}
            )
        if member.name in seen:
            raise IntegrityError("backup lists a member twice", details={"member": member.name[:200]})
        seen.add(member.name)
        target = staging / rel.name if member.name == database_member else home.joinpath(*rel.parts)
        target = long_path(target.absolute())
        target.parent.mkdir(parents=True, exist_ok=True)
        source = tar.extractfile(member)
        assert source is not None
        digest = hashlib.sha256()
        size = 0
        with _private_open(target) as fh:
            while chunk := source.read(_CHUNK):
                digest.update(chunk)
                size += len(chunk)
                fh.write(chunk)
        if digest.hexdigest() != entry["sha256"] or size != int(entry["bytes"]):
            raise IntegrityError(
                "backup member does not match its manifest hash", details={"member": member.name[:200]}
            )
        total += size
    missing = sorted(set(expected) - seen)
    if missing:
        raise IntegrityError("backup is incomplete", details={"missing": missing[:20], "count": len(missing)})
    return len(seen), total


async def _verify_restored(url: str) -> tuple[str | None, int, int, bool]:
    from sqlalchemy import select

    from bugclone_api.db import Database
    from bugclone_api.db.migrate import current_revision
    from bugclone_api.db.models import AuditChainHead
    from bugclone_api.services import audit

    db = Database(url)
    try:
        revision = await current_revision(db.engine)
        async with db.session() as session:
            chains = list((await session.execute(select(AuditChainHead.chain_id))).scalars())
            checked = 0
            verified = True
            for chain_id in chains:
                result = await audit.verify_chain(session, chain_id)
                checked += result.checked
                verified = verified and result.ok
        return revision, len(chains), checked, verified
    finally:
        await db.dispose()


async def _pg_is_empty(url: str) -> bool:
    from sqlalchemy import inspect

    from bugclone_api.db import Database

    db = Database(url)
    try:
        async with db.engine.connect() as conn:
            tables = await conn.run_sync(lambda c: inspect(c).get_table_names())
        return not tables
    finally:
        await db.dispose()


def restore_backup(archive: Path, home: Path, *, database_url: str | None = None) -> RestoreReport:
    """Restore ``archive`` into the new, empty ``home`` (and, for PostgreSQL, the empty ``database_url``)."""
    started = time.perf_counter()
    home = home.absolute()
    _require_empty_home(home)
    if not archive.is_file():
        raise ValidationFailedError("backup file not found")
    created_home = not home.exists()
    home.mkdir(parents=True, exist_ok=True)
    staging = home / ".restore"
    notes: list[str] = []
    try:
        staging.mkdir()
        with tarfile.open(archive, mode="r:*") as tar:
            manifest = read_manifest(tar)
            dialect = str(manifest["database"]["dialect"])
            target_backend = make_url(database_url).get_backend_name() if database_url else None
            if dialect == "postgresql" and target_backend != "postgresql":
                raise ValidationFailedError("a PostgreSQL backup needs --database-url of an empty PostgreSQL database")
            if dialect == "sqlite" and target_backend not in (None, "sqlite"):
                raise ValidationFailedError("a SQLite backup restores into a SQLite database")
            files, size = _extract(tar, manifest, home, staging)
        dump = staging / PurePosixPath(manifest["database"]["member"]).name
        if dialect == "sqlite":
            target_db = _sqlite_path(database_url) if database_url else home / "bugclone.db"
            if target_db.exists():
                raise ConflictError("the target SQLite database already exists")
            target_db.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dump), str(target_db))
            url = database_url or f"sqlite+aiosqlite:///{target_db.resolve().as_posix()}"
        else:
            assert database_url is not None
            if not asyncio.run(_pg_is_empty(database_url)):
                raise ConflictError("the target PostgreSQL database is not empty")
            target = replace(_pg_target(database_url), server_major=asyncio.run(_pg_server_major(database_url)))
            argv, env = _pg_tool(
                "pg_restore", target, ["--no-owner", "--no-privileges", "--exit-on-error", "--dbname", target.database]
            )
            with dump.open("rb") as fh:
                _run_tool(argv, env, stdin=fh, stdout=None)
            url = database_url
        for name in (*KEY_DIRS, *KEY_FILES):
            path = home / name
            if path.exists() and os.name == "posix":
                os.chmod(path, 0o700 if path.is_dir() else 0o600)
        revision, chains, events, verified = asyncio.run(_verify_restored(url))
        if revision != manifest["database"].get("schema_revision"):
            raise IntegrityError("restored schema revision differs from the backup manifest")
        if not verified:
            notes.append("an audit hash chain did not verify after the restore; investigate before use")
        notes.append("run 'bootstrap' to issue a new owner token and to upgrade the schema to the head revision")
        notes.extend(str(note) for note in manifest.get("notes", []) if "owner token" not in str(note))
    except BaseException:
        if created_home:
            shutil.rmtree(long_path(home, force=True), ignore_errors=True)
        else:
            for child in list(home.iterdir()):
                if child.is_dir():
                    shutil.rmtree(long_path(child.absolute(), force=True), ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return RestoreReport(
        home=str(home),
        dialect=dialect,
        schema_revision=revision,
        files=files,
        bytes=size,
        audit_chains=chains,
        audit_events=events,
        audit_chains_verified=verified,
        duration_seconds=round(time.perf_counter() - started, 3),
        notes=notes,
    )


def report_dict(report: BackupReport | RestoreReport) -> dict[str, Any]:
    return asdict(report)
