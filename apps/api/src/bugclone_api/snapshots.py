# SPDX-License-Identifier: Apache-2.0
"""Deterministic source snapshots of a local git commit without executing repository code (FR-07, TH-02).

Instead of ``git archive`` (which may invoke repository-configured filter drivers) the snapshot is built
from raw objects: ``git ls-tree -r -z -l`` lists the tree and ``git cat-file --batch`` streams blob bytes.
Neither command runs hooks, filters, fsmonitor or other repository-configured programs. Secret-bearing
files (``.env*``, private keys, credential rc files) and submodules are skipped and reported.
The tarball is deterministic: sorted entries, fixed owner, commit timestamp as mtime.

The output directory may sit below a long ``BUGCLONE_HOME``: on Windows the tarball is written through the
extended-length path form, and a path the host still refuses raises ``StoragePathTooLongError`` (503 with
remediation) instead of an unhandled ``OSError``.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import subprocess
import tarfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from bugclone_artifacts import long_path, translate_path_errors
from bugclone_domain.errors import BackendUnavailableError, ValidationFailedError

GIT_TIMEOUT_S = 120
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,199}$")
_SECRET_NAMES = re.compile(
    r"(^|/)(\.env(\..+)?|id_(rsa|dsa|ecdsa|ed25519)(\.pub)?|\.netrc|\.npmrc|\.pypirc|\.git-credentials|"
    r"credentials(\.json)?|[^/]+\.(pem|key|p12|pfx|jks|keystore|kdbx))$",
    re.IGNORECASE,
)
_ALLOWED_DOTENV = re.compile(r"(^|/)\.env\.(example|sample|template|dist)$", re.IGNORECASE)


@dataclass(frozen=True)
class GitSnapshot:
    tar_path: Path
    commit_sha: str
    sha256: str
    size: int
    file_count: int
    skipped: list[str] = field(default_factory=list)


def git_available() -> bool:
    return shutil.which("git") is not None


def _git_env() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "LC_ALL": "C",
        }
    )
    return env


def _git(repo: Path, *args: str, input_bytes: bytes | None = None) -> bytes:
    git = shutil.which("git")
    if git is None:
        raise BackendUnavailableError("git is not installed", details={"remediation": "install git and retry"})
    argv = [git, "-C", str(repo), "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false", *args]
    completed = subprocess.run(
        argv,
        input=input_bytes,
        capture_output=True,
        timeout=GIT_TIMEOUT_S,
        env=_git_env(),
        check=False,
    )
    if completed.returncode != 0:
        raise ValidationFailedError(
            f"git {args[0]} failed", details={"exit_code": completed.returncode, "command": args[0]}
        )
    return completed.stdout


def is_secret_path(path: str) -> bool:
    return bool(_SECRET_NAMES.search(path)) and not _ALLOWED_DOTENV.search(path)


def normalize_subdir(subdir: str | None) -> str | None:
    if subdir is None or subdir.strip() in ("", ".", "/"):
        return None
    candidate = PurePosixPath(subdir.replace("\\", "/").strip("/"))
    if candidate.is_absolute() or any(part in ("..", ".") for part in candidate.parts):
        raise ValidationFailedError("subdir must be a relative path inside the repository")
    return candidate.as_posix()


def resolve_commit(repo: Path, rev: str) -> str:
    if not _REF_RE.match(rev) or ".." in rev:
        raise ValidationFailedError("invalid commit or ref", details={"ref": rev[:64]})
    out = _git(repo, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}")
    sha = out.decode("ascii", errors="replace").strip()
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
        raise ValidationFailedError("commit could not be resolved", details={"ref": rev[:64]})
    return sha


def _parse_tree(raw: bytes) -> list[tuple[str, str, str, int | None, str]]:
    entries: list[tuple[str, str, str, int | None, str]] = []
    for record in raw.split(b"\0"):
        if not record:
            continue
        meta, _, path_bytes = record.partition(b"\t")
        parts = meta.decode("ascii").split()
        mode, obj_type, oid = parts[0], parts[1], parts[2]
        size = None if parts[3] == "-" else int(parts[3])
        entries.append((mode, obj_type, oid, size, path_bytes.decode("utf-8", errors="surrogateescape")))
    return entries


def build_git_snapshot(
    repo_path: Path,
    rev: str,
    *,
    out_dir: Path,
    max_bytes: int,
    subdir: str | None = None,
) -> GitSnapshot:
    """Create ``<out_dir>/<sha>.tar`` from commit ``rev`` of the local repository ``repo_path``."""
    with translate_path_errors():
        return _build_git_snapshot(repo_path, rev, out_dir=out_dir, max_bytes=max_bytes, subdir=subdir)


def _build_git_snapshot(
    repo_path: Path,
    rev: str,
    *,
    out_dir: Path,
    max_bytes: int,
    subdir: str | None,
) -> GitSnapshot:
    repo = repo_path.resolve()
    if not repo.is_dir():
        raise ValidationFailedError("repository path does not exist or is not a directory")
    _git(repo, "rev-parse", "--git-dir")
    commit = resolve_commit(repo, rev)
    commit_time = int(_git(repo, "show", "-s", "--format=%ct", commit).decode("ascii").strip() or "0")
    entries = _parse_tree(_git(repo, "ls-tree", "-r", "-z", "-l", "--full-tree", commit))
    sub = normalize_subdir(subdir)
    if sub is not None and not any(path == sub or path.startswith(sub + "/") for *_rest, path in entries):
        raise ValidationFailedError("subdir does not exist at this commit", details={"subdir": sub})

    skipped: list[str] = []
    selected: list[tuple[str, str, str, int]] = []
    total = 0
    for mode, obj_type, oid, size, path in sorted(entries, key=lambda item: item[4]):
        if obj_type == "commit":
            skipped.append(f"submodule:{path}")
            continue
        if obj_type != "blob" or size is None:
            continue
        if is_secret_path(path):
            skipped.append(f"secret-like:{path}")
            continue
        total += size
        if total > max_bytes:
            raise ValidationFailedError("source snapshot exceeds the size limit", details={"limit_bytes": max_bytes})
        selected.append((mode, oid, path, size))

    out_dir = long_path(out_dir.absolute())
    out_dir.mkdir(parents=True, exist_ok=True)
    tar_path = long_path(out_dir / f"{commit}.tar")
    git = shutil.which("git")
    assert git is not None
    proc = subprocess.Popen(
        [git, "-C", str(repo), "cat-file", "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=_git_env(),
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        with tarfile.open(tar_path, "w", format=tarfile.PAX_FORMAT) as tar:
            for mode, oid, path, _size in selected:
                proc.stdin.write(oid.encode("ascii") + b"\n")
                proc.stdin.flush()
                header = proc.stdout.readline().decode("ascii").split()
                if len(header) != 3 or header[1] != "blob":
                    raise ValidationFailedError("unexpected object in repository tree", details={"path": path[:200]})
                data = proc.stdout.read(int(header[2]))
                proc.stdout.read(1)  # trailing LF
                info = tarfile.TarInfo(path)
                info.mtime = commit_time
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                if mode == "120000":
                    info.type = tarfile.SYMTYPE
                    info.linkname = data.decode("utf-8", errors="surrogateescape")
                    info.mode = 0o777
                    tar.addfile(info)
                else:
                    info.size = len(data)
                    info.mode = 0o755 if mode == "100755" else 0o644
                    tar.addfile(info, io.BytesIO(data))
    except BaseException:
        tar_path.unlink(missing_ok=True)
        raise
    finally:
        proc.stdin.close()
        proc.wait(timeout=GIT_TIMEOUT_S)
        proc.stdout.close()

    digest = hashlib.sha256()
    with tar_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return GitSnapshot(
        tar_path=tar_path,
        commit_sha=commit,
        sha256=digest.hexdigest(),
        size=tar_path.stat().st_size,
        file_count=len(selected),
        skipped=skipped,
    )
