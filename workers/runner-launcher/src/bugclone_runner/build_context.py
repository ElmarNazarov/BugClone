# SPDX-License-Identifier: Apache-2.0
"""Sanitized build-context staging (TH-02, guide §6: build contexts exclude .git, .env*, keys).

A service's build context is copied from the extracted snapshot into the sandbox directory before
``docker build`` runs. Secrets-bearing files are dropped, symlinks are never followed (links that
resolve outside the context are skipped) and the total size is bounded.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from bugclone_runner.constants import BUILD_CONTEXT_EXCLUDED_NAMES, BUILD_CONTEXT_EXCLUDED_SUFFIXES

DEFAULT_MAX_CONTEXT_BYTES = 2 * 1024 * 1024 * 1024
DEFAULT_MAX_CONTEXT_FILES = 200_000


class BuildContextError(ValueError):
    """The build context cannot be staged safely (message never contains file contents)."""


@dataclass
class StagedContext:
    path: Path
    files: int = 0
    bytes: int = 0
    excluded: list[str] = field(default_factory=list)
    skipped_links: list[str] = field(default_factory=list)


_FROM = re.compile(r"^\s*FROM\s+(.+)$", re.IGNORECASE)
_BASE_IMAGE_REF = re.compile(r"^[a-z0-9][A-Za-z0-9._/:@\-]{0,254}$")


def dockerfile_base_images(text: str) -> list[str]:
    """Registry images named by the ``FROM`` lines of a Dockerfile, in order and without duplicates.

    Earlier build stages, ``scratch``, references that depend on ``ARG`` values and anything that is
    not a plain image reference are left out (BuildKit resolves or rejects those itself)."""
    joined = re.sub(r"\\\r?\n", " ", text)
    stages: set[str] = set()
    images: list[str] = []
    for line in joined.splitlines():
        match = _FROM.match(line)
        if match is None:
            continue
        tokens = [t for t in match.group(1).split() if not t.startswith("--")]
        if not tokens:
            continue
        image = tokens[0]
        earlier_stage = image.lower() in stages
        if len(tokens) >= 3 and tokens[1].lower() == "as":
            stages.add(tokens[2].lower())
        if earlier_stage or image.lower() == "scratch" or "$" in image or image in images:
            continue
        if _BASE_IMAGE_REF.fullmatch(image):
            images.append(image)
    return images


def is_excluded(name: str) -> bool:
    lowered = name.lower()
    if lowered in BUILD_CONTEXT_EXCLUDED_NAMES:
        return True
    if lowered == ".env" or lowered.startswith(".env."):
        return True
    return lowered.endswith(BUILD_CONTEXT_EXCLUDED_SUFFIXES)


def resolve_inside(root: Path, relative: str) -> Path:
    """Resolve ``relative`` under ``root`` and refuse anything that escapes it (including via links)."""
    root_resolved = root.resolve()
    candidate = (root_resolved / relative).resolve()
    if candidate != root_resolved and root_resolved not in candidate.parents:
        raise BuildContextError("path escapes the snapshot")
    return candidate


def stage_build_context(
    source: Path,
    dest: Path,
    *,
    max_bytes: int = DEFAULT_MAX_CONTEXT_BYTES,
    max_files: int = DEFAULT_MAX_CONTEXT_FILES,
) -> StagedContext:
    """Copy ``source`` into ``dest`` without excluded files or escaping symlinks."""
    if not source.is_dir():
        raise BuildContextError("build context is not a directory")
    src_root = source.resolve()
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    staged = StagedContext(path=dest)
    for current, dirs, files in os.walk(src_root, followlinks=False):
        cur = Path(current)
        rel_dir = cur.relative_to(src_root)
        kept_dirs: list[str] = []
        for d in sorted(dirs):
            rel = (rel_dir / d).as_posix()
            entry = cur / d
            if is_excluded(d):
                staged.excluded.append(rel)
            elif entry.is_symlink():
                _copy_link(entry, src_root, dest / rel_dir / d, staged, rel)
            else:
                kept_dirs.append(d)
                (dest / rel_dir / d).mkdir(parents=True, exist_ok=True)
        dirs[:] = kept_dirs
        for f in sorted(files):
            rel = (rel_dir / f).as_posix()
            entry = cur / f
            if is_excluded(f):
                staged.excluded.append(rel)
                continue
            if entry.is_symlink():
                _copy_link(entry, src_root, dest / rel_dir / f, staged, rel)
                continue
            if not entry.is_file():
                staged.skipped_links.append(rel)
                continue
            size = entry.stat().st_size
            staged.files += 1
            staged.bytes += size
            if staged.files > max_files or staged.bytes > max_bytes:
                raise BuildContextError("build context exceeds the size limit")
            shutil.copy2(entry, dest / rel_dir / f, follow_symlinks=False)
    return staged


def _copy_link(entry: Path, src_root: Path, target: Path, staged: StagedContext, rel: str) -> None:
    """Materialize a symlink only when it resolves to a regular file inside the context."""
    try:
        resolved = entry.resolve(strict=True)
    except (OSError, RuntimeError):
        staged.skipped_links.append(rel)
        return
    if resolved != src_root and src_root not in resolved.parents:
        staged.skipped_links.append(rel)
        return
    if resolved.is_file() and not is_excluded(resolved.name):
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(resolved, target)
        staged.files += 1
        staged.bytes += resolved.stat().st_size
    else:
        staged.skipped_links.append(rel)
