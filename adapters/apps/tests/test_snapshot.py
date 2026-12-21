# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from pathlib import Path

import pytest

from bugclone_adapter_sdk import AdapterLifecycleError
from bugclone_adapters_apps import SnapshotReader


@pytest.mark.req("TH-06")
@pytest.mark.parametrize("subdir", ["../..", "..", "/etc", "C:/Windows", "a/../../b", "a\\..\\b", "~/x"])
def test_escaping_subdir_is_denied(make_snapshot, source_for, subdir: str) -> None:
    root = make_snapshot({"a/file.txt": "x"})
    with pytest.raises(AdapterLifecycleError) as exc:
        SnapshotReader(source_for(root, subdir=subdir))
    assert exc.value.lifecycle_code == "permission_denied"


@pytest.mark.req("TH-06")
def test_subdir_must_exist(make_snapshot, source_for) -> None:
    root = make_snapshot({"a/file.txt": "x"})
    with pytest.raises(AdapterLifecycleError) as exc:
        SnapshotReader(source_for(root, subdir="missing"))
    assert exc.value.lifecycle_code == "missing_dependency"


@pytest.mark.req("TH-06")
def test_reads_are_confined_and_bounded(make_snapshot, source_for) -> None:
    root = make_snapshot({"app/main.py": "print('hi')\n", "big.txt": "x" * 2048, "bad.json": "{nope"})
    reader = SnapshotReader(source_for(root), max_text_bytes=1024)
    assert reader.read_text("app/main.py") == "print('hi')\n"
    assert reader.read_text("big.txt") is None
    assert reader.read_json("bad.json") is None
    assert reader.read_text("absent.txt") is None
    with pytest.raises(AdapterLifecycleError) as exc:
        reader.read_text("../outside.txt")
    assert exc.value.lifecycle_code == "permission_denied"
    assert any("oversized" in n for n in reader.notes)
    assert any("unparseable" in n for n in reader.notes)


@pytest.mark.req("TH-06")
def test_subdir_scopes_the_root(make_snapshot, source_for) -> None:
    root = make_snapshot({"services/api/Dockerfile": "FROM busybox:1.37\n", "Dockerfile": "FROM scratch\n"})
    reader = SnapshotReader(source_for(root, subdir="services/api"))
    assert reader.read_text("Dockerfile") == "FROM busybox:1.37\n"


@pytest.mark.req("TH-06")
def test_walk_skips_vendored_directories(make_snapshot, source_for) -> None:
    root = make_snapshot(
        {"src/app.js": "", "node_modules/x/index.js": "", ".git/config": "", "src/deep/a/b/c/d/e.js": ""}
    )
    files = SnapshotReader(source_for(root)).walk(suffixes=(".js",), max_depth=4)
    assert files == ["src/app.js"]


@pytest.mark.req("TH-06")
def test_links_are_not_followed(make_snapshot, source_for, make_link, tmp_path: Path) -> None:
    outside = tmp_path / "host-dir"
    outside.mkdir()
    (outside / "secret.txt").write_text("not for the adapter", encoding="utf-8")
    root = make_snapshot({"Dockerfile": "FROM busybox:1.37\n"})
    make_link(root / "linked", outside)
    reader = SnapshotReader(source_for(root))
    assert reader.read_text("linked/secret.txt") is None
    assert reader.walk() == ["Dockerfile"]
    assert any("ignored symbolic link" in n for n in reader.notes)


@pytest.mark.req("TH-06")
def test_subdir_through_a_link_is_denied(make_snapshot, source_for, make_link, tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    root = make_snapshot({"Dockerfile": "FROM busybox:1.37\n"})
    make_link(root / "app", outside)
    with pytest.raises(AdapterLifecycleError) as exc:
        SnapshotReader(source_for(root, subdir="app"))
    assert exc.value.lifecycle_code == "permission_denied"
