# SPDX-License-Identifier: Apache-2.0
"""Is an explicit source directory the exact revision a capsule was built from? (Master §17, NFR-20, T-32).

A local replay of a ``SOURCE_REFERENCE`` capsule can be given a directory with the application
source. Before any command runs, the directory is checked against the capsule:

* a **git working tree** (the directory is the top level of a repository) must have ``HEAD`` at the
  commit recorded in the manifest, and every tracked file must still hold the content of that commit
  (untracked and ignored files are not compared);
* a **plain directory** is compared with the content digest the capsule's source lock records
  (``content_sha256``, see :func:`source_content_digest`).

A mismatch is a :class:`SourceMismatchError`: the replay is refused, nothing is provisioned. When
neither check is possible (no git, a capsule built before the content digest existed, a capsule
without a commit) the directory stays *unverified* and the replay reports that limitation.

Nothing in the directory is executed: git is only asked for ``rev-parse`` and ``ls-tree`` (object
reads that run no hooks, filters or configured helpers) and file contents are hashed here.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from bugclone_api.snapshots import is_secret_path
from bugclone_domain.errors import PolicyDeniedError

GIT_TIMEOUT_S = 60
_SKIPPED_PREFIXES = (".git/", ".bugclone/")
SOURCE_MISMATCH = "SOURCE_MISMATCH"
REMEDIATION_MISMATCH = (
    "pass an unmodified checkout of the commit the capsule names (git clone/worktree at that commit, or "
    "git archive of it) and keep build outputs out of a plain directory"
)


class SourceMismatchError(PolicyDeniedError):
    """The explicit source directory is not the revision the capsule was built from."""


@dataclass(frozen=True)
class SourceCheck:
    """Outcome of an explicit-directory check: ``verified`` and how (``git-commit``, ``content-digest``,
    ``none`` when nothing could be checked)."""

    verified: bool
    method: str


def _relative_files(root: Path) -> list[tuple[str, Path]]:
    files: list[tuple[str, Path]] = []
    for path in root.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel.startswith(_SKIPPED_PREFIXES) or "__pycache__" in rel.split("/"):
            continue
        if is_secret_path(rel):  # source snapshots never contain secret-like paths
            continue
        files.append((rel, path))
    files.sort(key=lambda item: item[0])
    return files


def _file_sha256(path: Path) -> str:
    """SHA-256 of the file with CRLF line ends read as LF (a checkout with core.autocrlf writes CRLF)."""
    digest = hashlib.sha256()
    carry = b""
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            data = carry + chunk
            carry = b"\r" if data.endswith(b"\r") else b""
            digest.update(data[:-1].replace(b"\r\n", b"\n") if carry else data.replace(b"\r\n", b"\n"))
    digest.update(carry)
    return digest.hexdigest()


def source_content_digest(root: Path) -> str:
    """``sha256:<hex>`` over the relative path and SHA-256 of every regular file below ``root`` (CRLF read
    as LF).

    Symbolic links, ``.git/``, ``.bugclone/``, ``__pycache__`` and secret-like paths (which source
    snapshots leave out) are skipped, so a snapshot and a ``git archive`` of the same commit agree."""
    digest = hashlib.sha256()
    for rel, path in _relative_files(root):
        digest.update(rel.encode("utf-8") + b"\0" + _file_sha256(path).encode("ascii") + b"\n")
    return "sha256:" + digest.hexdigest()


def _git_env() -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"})
    return env


def _git(git: str, root: Path, *args: str) -> bytes | None:
    try:
        completed = subprocess.run(  # argv list, fixed git subcommands, no shell
            [git, "-C", str(root), *args],
            capture_output=True,
            env=_git_env(),
            timeout=GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return completed.stdout if completed.returncode == 0 else None


def _blob_id(data: bytes, length: int) -> str:
    header = b"blob " + str(len(data)).encode("ascii") + b"\0"
    algo = hashlib.sha256 if length == 64 else hashlib.sha1
    return algo(header + data, usedforsecurity=False).hexdigest()


def _tracked_content_matches(root: Path, tree: bytes) -> str | None:
    """``None`` when every tracked file holds the committed content, else the first differing path."""
    for record in tree.split(b"\0"):
        if not record:
            continue
        meta, _, raw_path = record.partition(b"\t")
        parts = meta.decode("ascii", errors="replace").split()
        if len(parts) != 3 or parts[1] != "blob":
            continue  # submodules and anything that is not a file
        rel = raw_path.decode("utf-8", errors="surrogateescape")
        path = root.joinpath(*rel.split("/"))
        if path.is_symlink():
            data = os.readlink(path).encode("utf-8", errors="surrogateescape")
        elif path.is_file():
            data = path.read_bytes()
        else:
            return rel
        oid = parts[2]
        # a checkout with core.autocrlf writes CRLF line ends for LF blobs
        if _blob_id(data, len(oid)) != oid and _blob_id(data.replace(b"\r\n", b"\n"), len(oid)) != oid:
            return rel
    return None


def _git_check(root: Path, commit: str) -> SourceCheck | None:
    """Check a git working tree; ``None`` when ``root`` is not the top of a readable repository."""
    git = shutil.which("git")
    if git is None or not (root / ".git").exists():
        return None
    top = _git(git, root, "rev-parse", "--show-toplevel")
    if top is None or Path(top.decode("utf-8", errors="replace").strip()).resolve() != root.resolve():
        return None
    head_raw = _git(git, root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    tree = _git(git, root, "ls-tree", "-r", "-z", "--full-tree", "HEAD")
    if head_raw is None or tree is None:
        return None
    head = head_raw.decode("ascii", errors="replace").strip().lower()
    if head != commit.lower():
        raise SourceMismatchError(
            f"the source checkout is at commit {head[:12]}, the capsule was built from commit {commit[:12]}",
            details={"remediation": REMEDIATION_MISMATCH, "found_commit": head, "expected_commit": commit},
        )
    changed = _tracked_content_matches(root, tree)
    if changed is not None:
        raise SourceMismatchError(
            f"the source checkout of commit {commit[:12]} has local changes to tracked files",
            details={"remediation": REMEDIATION_MISMATCH, "file": changed[:200]},
        )
    return SourceCheck(verified=True, method="git-commit")


def check_explicit_source(root: Path, app_dir: Path, *, commit: str | None, content_sha256: str | None) -> SourceCheck:
    """Check an explicit source directory against the capsule; raises :class:`SourceMismatchError`."""
    if commit:
        checked = _git_check(root, commit)
        if checked is not None:
            return checked
    if content_sha256:
        found = source_content_digest(app_dir)
        if found != content_sha256:
            raise SourceMismatchError(
                "the source directory does not hold the content of the revision the capsule was built from",
                details={"remediation": REMEDIATION_MISMATCH, "expected": content_sha256, "found": found},
            )
        return SourceCheck(verified=True, method="content-digest")
    return SourceCheck(verified=False, method="none")
