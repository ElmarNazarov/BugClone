# SPDX-License-Identifier: Apache-2.0
"""Locations of the repository, the committed suites, schemas and results."""

from __future__ import annotations

import os
from pathlib import Path

from bugclone_domain.errors import BackendUnavailableError

#: Environment override for the repository root (useful when the package is installed elsewhere).
REPO_ROOT_ENV = "BUGCLONE_REPO_ROOT"


def _is_repo_root(path: Path) -> bool:
    return (path / "benchmarks" / "suites").is_dir() and (path / "examples").is_dir()


def repo_root() -> Path:
    """The monorepo root: ``$BUGCLONE_REPO_ROOT``, else the first parent of this package or of the
    working directory that contains ``benchmarks/suites`` and ``examples``."""
    override = os.environ.get(REPO_ROOT_ENV)
    if override:
        root = Path(override).resolve()
        if not _is_repo_root(root):
            raise BackendUnavailableError(
                f"{REPO_ROOT_ENV} does not point at a BugClone checkout",
                details={"remediation": "point it at the repository root (with benchmarks/suites and examples)"},
            )
        return root
    for start in (Path(__file__).resolve(), Path.cwd().resolve()):
        for candidate in (start, *start.parents):
            if _is_repo_root(candidate):
                return candidate
    raise BackendUnavailableError(
        "BugClone repository root not found",
        details={"remediation": f"run from a BugClone checkout or set {REPO_ROOT_ENV}"},
    )


def benchmarks_dir() -> Path:
    return repo_root() / "benchmarks"


def suites_dir() -> Path:
    return benchmarks_dir() / "suites"


def schemas_dir() -> Path:
    return benchmarks_dir() / "schemas"


def results_dir() -> Path:
    return benchmarks_dir() / "results"


def baseline_path() -> Path:
    return results_dir() / "baseline.json"


def examples_dir() -> Path:
    return repo_root() / "examples"


def resolve_repo_path(relative: str) -> Path:
    """Resolve a repository-relative path and refuse anything that escapes the repository."""
    root = repo_root()
    candidate = (root / relative).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError("path escapes the repository")
    return candidate


def resolve_within(base: Path, relative: str) -> Path:
    """Resolve ``relative`` inside ``base`` (suite directories); traversal is refused."""
    base = base.resolve()
    candidate = (base / relative).resolve()
    if candidate != base and base not in candidate.parents:
        raise ValueError("path escapes the suite directory")
    return candidate
