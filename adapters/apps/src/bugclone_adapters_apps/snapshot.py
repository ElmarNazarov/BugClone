# SPDX-License-Identifier: Apache-2.0
"""Confined, read-only access to an approved source snapshot.

Adapters only *read* files through :class:`SnapshotReader`; nothing from a snapshot is imported,
executed or followed through symbolic links, and file sizes / walk breadth are bounded.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path, PurePosixPath
from typing import Any

from bugclone_adapter_sdk import AdapterLifecycleError
from bugclone_adapter_sdk.safe_yaml import load_yaml_document
from bugclone_domain.protocols import SourceRefInput

MAX_TEXT_BYTES = 512 * 1024
MAX_WALK_ENTRIES = 5000
SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "dist",
        "build",
        "target",
        ".next",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "coverage",
    }
)
_DRIVE = re.compile(r"^[A-Za-z]:")


def is_link(path: Path) -> bool:
    """Symbolic links and Windows junctions are never followed."""
    return path.is_symlink() or path.is_junction()


def relative_parts(rel: str, what: str = "path") -> tuple[str, ...]:
    """Validate a snapshot-relative POSIX path and return its normalized parts.

    Absolute paths, drive letters, backslashes, ``~`` and ``..`` are denied (``permission_denied``).
    """
    if (
        not isinstance(rel, str)
        or not rel
        or rel.startswith(("/", "\\"))
        or "\\" in rel
        or "\x00" in rel
        or _DRIVE.match(rel)
    ):
        raise AdapterLifecycleError("permission_denied", f"{what} must be a relative path inside the snapshot")
    parts = tuple(p for p in PurePosixPath(rel).parts if p != ".")
    if ".." in parts or (parts and parts[0].startswith("~")):
        raise AdapterLifecycleError("permission_denied", f"{what} must stay inside the snapshot")
    return parts


class SnapshotReader:
    """Read-only view of ``snapshot_dir[/subdir]``; never follows symbolic links."""

    def __init__(self, source: SourceRefInput, *, max_text_bytes: int = MAX_TEXT_BYTES) -> None:
        base = Path(source.snapshot_dir) if source.snapshot_dir else None
        if base is None or not base.is_dir():
            raise AdapterLifecycleError(
                "missing_dependency",
                "source snapshot directory does not exist",
                remediation="snapshot the approved source before inspecting it",
            )
        base = base.resolve(strict=True)
        root = base
        if source.subdir not in (None, "", "."):
            for part in relative_parts(str(source.subdir), "subdir"):
                root = root / part
                if is_link(root):
                    raise AdapterLifecycleError("permission_denied", "subdir crosses a symbolic link or junction")
            if not root.is_dir():
                raise AdapterLifecycleError("missing_dependency", "subdir does not exist in the snapshot")
            root = root.resolve(strict=True)
            if not root.is_relative_to(base):
                raise AdapterLifecycleError("permission_denied", "subdir must stay inside the snapshot")
        self.base = base
        self.root = root
        self.max_text_bytes = max_text_bytes
        self._notes: list[str] = []

    # ------------------------------------------------------------------------------ notes
    def note(self, message: str) -> None:
        if message not in self._notes:
            self._notes.append(message)

    @property
    def notes(self) -> list[str]:
        return list(self._notes)

    # ------------------------------------------------------------------------------ paths
    def path(self, rel: str) -> Path | None:
        """Path of an existing entry inside the root, or ``None`` if absent or reached via a symlink."""
        current = self.root
        for part in relative_parts(rel):
            current = current / part
            if is_link(current):
                self.note(f"ignored symbolic link {rel}")
                return None
            if not current.exists():
                return None
        return current

    def is_file(self, rel: str) -> bool:
        p = self.path(rel)
        return p is not None and p.is_file()

    def is_dir(self, rel: str) -> bool:
        p = self.path(rel)
        return p is not None and p.is_dir()

    def first_file(self, candidates: tuple[str, ...] | list[str]) -> str | None:
        return next((c for c in candidates if self.is_file(c)), None)

    # ------------------------------------------------------------------------------ reads
    def read_bytes(self, rel: str) -> bytes | None:
        p = self.path(rel)
        if p is None or not p.is_file():
            return None
        if p.stat().st_size > self.max_text_bytes:
            self.note(f"skipped oversized file {rel}")
            return None
        return p.read_bytes()

    def read_text(self, rel: str) -> str | None:
        data = self.read_bytes(rel)
        if data is None:
            return None
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError:
            self.note(f"skipped non-UTF-8 file {rel}")
            return None

    def read_json(self, rel: str) -> Any | None:
        text = self.read_text(rel)
        if text is None:
            return None
        try:
            return json.loads(text)
        except ValueError:
            self.note(f"skipped unparseable JSON {rel}")
            return None

    def read_toml(self, rel: str) -> dict[str, Any] | None:
        text = self.read_text(rel)
        if text is None:
            return None
        try:
            return tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            self.note(f"skipped unparseable TOML {rel}")
            return None

    def read_yaml(self, rel: str) -> Any | None:
        """Parse YAML with alias/size limits. Corrupt YAML raises ``corrupt_artifact``."""
        p = self.path(rel)
        if p is None or not p.is_file():
            return None
        return load_yaml_document(p.read_bytes(), source=rel)

    # ------------------------------------------------------------------------------ walking
    def walk(self, *, suffixes: tuple[str, ...] = (), max_depth: int = 4, limit: int = MAX_WALK_ENTRIES) -> list[str]:
        """Sorted relative POSIX paths of regular files (no symlinks, skipping vendored/build dirs)."""
        found: list[str] = []
        seen = 0

        def visit(directory: Path, prefix: str, depth: int) -> None:
            nonlocal seen
            try:
                entries = sorted(directory.iterdir(), key=lambda e: e.name)
            except OSError:
                return
            for entry in entries:
                seen += 1
                if seen > limit:
                    self.note(f"source walk truncated after {limit} entries")
                    return
                if is_link(entry):
                    continue
                rel = f"{prefix}{entry.name}"
                if entry.is_dir():
                    if depth < max_depth and entry.name not in SKIP_DIRS:
                        visit(entry, rel + "/", depth + 1)
                elif entry.is_file() and (not suffixes or entry.name.endswith(suffixes)):
                    found.append(rel)

        visit(self.root, "", 1)
        return found
