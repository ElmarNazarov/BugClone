# SPDX-License-Identifier: Apache-2.0
"""Source snapshot extraction is confined to its directory (TH-02, NFR-06)."""

from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest

from bugclone_domain.errors import ValidationFailedError
from bugclone_orchestrator.snapshots import extract_regular_files, safe_member_parts


def _tar(path: Path, members: list[tuple[str, bytes | None, bytes]]) -> Path:
    """``(name, data, type)``; ``data`` None with a link type makes a link to ``../outside``."""
    with tarfile.open(path, "w") as tar:
        for name, data, kind in members:
            info = tarfile.TarInfo(name)
            info.type = kind
            if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
                info.linkname = "../outside"
                tar.addfile(info)
            else:
                payload = data or b""
                info.size = len(payload)
                tar.addfile(info, io.BytesIO(payload))
    return path


@pytest.mark.req("TH-02")
@pytest.mark.parametrize(
    "name",
    ["../evil.py", "a/../../evil.py", "/etc/passwd", "C:/Windows/x", "a\\b.py", "CON", "dir/aux.txt", "x:y", "trail. "],
)
def test_unsafe_member_names_are_rejected(name: str) -> None:
    assert safe_member_parts(name) is None


@pytest.mark.req("TH-02")
def test_safe_member_names_are_normalized() -> None:
    assert safe_member_parts("./app/orders.py") == ["app", "orders.py"]


@pytest.mark.req("TH-02")
def test_extraction_keeps_regular_files_inside_the_destination(tmp_path: Path) -> None:
    archive = _tar(
        tmp_path / "src.tar",
        [
            ("app/main.py", b"print('ok')\n", tarfile.REGTYPE),
            ("../escape.py", b"bad", tarfile.REGTYPE),
            ("link", None, tarfile.SYMTYPE),
            ("hard", None, tarfile.LNKTYPE),
            ("App/Main.py", b"dup", tarfile.REGTYPE),
        ],
    )
    dest = tmp_path / "out"
    count, skipped = extract_regular_files(archive, dest)
    assert count == 1
    assert (dest / "app" / "main.py").read_bytes() == b"print('ok')\n"
    assert not (tmp_path / "escape.py").exists()
    assert not (dest / "link").exists() and not (dest / "hard").exists()
    assert any(s.startswith("unsafe-name:") for s in skipped)
    assert any(s.startswith("non-regular:") for s in skipped)
    assert any(s.startswith("duplicate:") for s in skipped)


@pytest.mark.req("TH-02", "NFR-06")
def test_extraction_limits_are_enforced(tmp_path: Path) -> None:
    archive = _tar(tmp_path / "big.tar", [(f"f{i}.txt", b"x" * 10, tarfile.REGTYPE) for i in range(5)])
    with pytest.raises(ValidationFailedError):
        extract_regular_files(archive, tmp_path / "a", max_files=3)
    with pytest.raises(ValidationFailedError):
        extract_regular_files(archive, tmp_path / "b", max_total_bytes=25)


@pytest.mark.req("NFR-12", "FT-21")
def test_concurrent_installs_of_one_snapshot_never_replace_a_completed_directory(tmp_path: Path) -> None:
    """Several runs of one case start together: every one gets the complete snapshot (regression: a
    second extraction removed the directory another run was reading)."""
    import hashlib
    from concurrent.futures import ThreadPoolExecutor

    from bugclone_orchestrator.snapshots import cached_snapshot, install_snapshot_tar

    files = [(f"app/module_{i}.py", f"VALUE = {i}\n".encode() * 50, tarfile.REGTYPE) for i in range(40)]
    archive = _tar(tmp_path / "src.tar", files)
    sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    home = tmp_path / "home"

    def install(_: int) -> tuple[Path, list[str]]:
        root, _count = install_snapshot_tar(home, archive, sha)
        return root, sorted(p.relative_to(root).as_posix() for p in root.rglob("*.py"))

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(install, range(12)))
    expected = sorted(name for name, _, _ in files)
    assert all(listing == expected for _, listing in results)
    assert {root for root, _ in results} == {cached_snapshot(home, sha)}
    assert not list((home / "snapshots").glob(".staging-*")), "no staging directory is left behind"
