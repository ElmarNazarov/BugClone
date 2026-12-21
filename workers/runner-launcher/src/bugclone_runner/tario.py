# SPDX-License-Identifier: Apache-2.0
"""Tar streams for ``docker cp`` (delivery into created containers and bounded retrieval)."""

from __future__ import annotations

import io
import posixpath
import tarfile
from collections.abc import Mapping
from pathlib import Path

from bugclone_runner.constants import EXECUTOR_UID


class ArchiveError(ValueError):
    pass


def build_tar(
    files: Mapping[str, bytes], *, uid: int = EXECUTOR_UID, gid: int = EXECUTOR_UID, mode: int = 0o640
) -> bytes:
    """In-memory tar of ``files`` (relative POSIX names) owned by the executor user."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name, data in sorted(files.items()):
            clean = posixpath.normpath(name)
            if clean.startswith(("/", "..")) or clean == ".":
                raise ArchiveError("archive member names must be relative")
            info = tarfile.TarInfo(clean)
            info.size = len(data)
            info.mode = mode
            info.uid = uid
            info.gid = gid
            info.mtime = 0
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def read_single_file(tar_bytes: bytes, *, max_bytes: int) -> bytes:
    """Content of the single regular file in a ``docker cp <ctr>:<file> -`` stream."""
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tar:
        for member in tar:
            if member.isfile():
                if member.size > max_bytes:
                    raise ArchiveError("file exceeds the size limit")
                fh = tar.extractfile(member)
                return b"" if fh is None else fh.read()
    raise ArchiveError("no regular file in archive")


def extract_regular_files(
    tar_bytes: bytes, dest: Path, *, max_total_bytes: int, max_files: int = 200, strip_first: bool = True
) -> list[Path]:
    """Extract only regular files (no links/devices), jailed below ``dest`` and size-bounded."""
    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    written: list[Path] = []
    total = 0
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:") as tar:
        for member in tar:
            if not member.isfile():
                continue
            raw_parts = member.name.replace("\\", "/").split("/")
            if member.name.startswith("/") or ".." in raw_parts:
                continue  # absolute or traversing member names are dropped, never rewritten
            parts = [p for p in raw_parts if p not in ("", ".")]
            if strip_first and len(parts) > 1:
                parts = parts[1:]
            if not parts:
                continue
            target = (root / Path(*parts)).resolve()
            if root not in target.parents:
                continue
            total += member.size
            if total > max_total_bytes or len(written) >= max_files:
                raise ArchiveError("artifacts exceed the size limit")
            fh = tar.extractfile(member)
            if fh is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(fh.read())
            written.append(target)
    return written
