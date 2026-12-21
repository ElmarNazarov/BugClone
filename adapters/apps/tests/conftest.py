# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from bugclone_domain.enums import DataClassification
from bugclone_domain.protocols import ArtifactRef, SourceRefInput

REPO_ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = REPO_ROOT / "examples"
DEMOS = ("demo-order-system", "demo-api", "demo-data-only", "warehouse-crm")
DEMO_ADAPTERS = {
    "demo-order-system": "fastapi-postgres",
    "demo-api": "node-express-postgres",
    "demo-data-only": "compose-generic",
    "warehouse-crm": "fastapi-postgres",
}

SnapshotFactory = Callable[[dict[str, str]], Path]


@pytest.fixture
def make_snapshot(tmp_path: Path) -> SnapshotFactory:
    """Write ``{relative path: text}`` into a fresh snapshot directory."""
    counter = {"n": 0}

    def make(files: dict[str, str]) -> Path:
        counter["n"] += 1
        root = tmp_path / f"snapshot-{counter['n']}"
        root.mkdir()
        for rel, text in files.items():
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="\n")
        return root

    return make


@pytest.fixture
def demo_copy(tmp_path: Path) -> Callable[..., Path]:
    """Copy of a demo app (optionally without its bugclone.app.yaml) outside the repository."""

    def copy(name: str, *, keep_manifest: bool = True) -> Path:
        target = tmp_path / f"copy-{name}"
        shutil.copytree(
            EXAMPLES / name, target, ignore=shutil.ignore_patterns("__pycache__", "node_modules", ".pytest_cache")
        )
        if not keep_manifest:
            (target / "bugclone.app.yaml").unlink()
        return target

    return copy


def _source_for(path: Path, **kw: str | None) -> SourceRefInput:
    return SourceRefInput(source_id=f"src-{path.name}", snapshot_dir=str(path), **kw)


def _fixture_ref(media_type: str = "application/sql", status: str = "VALIDATED") -> ArtifactRef:
    return ArtifactRef(
        artifact_id="art-fixture-0001",
        project_id="proj-demo",
        sha256="0" * 64,
        bytes=1024,
        media_type=media_type,
        classification=DataClassification.PUBLIC_FIXTURE,
        status=status,
        storage_key="cas/00/fixture",
    )


@pytest.fixture
def source_for() -> Callable[..., SourceRefInput]:
    return _source_for


@pytest.fixture
def fixture_ref() -> Callable[..., ArtifactRef]:
    return _fixture_ref


def _make_link(link: Path, target: Path) -> None:
    """Symbolic link, or a directory junction on Windows hosts that do not grant symlink creation."""
    try:
        os.symlink(target, link, target_is_directory=target.is_dir())
        return
    except OSError:
        if os.name == "nt" and target.is_dir():
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
            return
    pytest.skip("this host can create neither symbolic links nor junctions for this target")


@pytest.fixture
def make_link() -> Callable[[Path, Path], None]:
    return _make_link


@pytest.fixture
def examples_dir() -> Path:
    return EXAMPLES
