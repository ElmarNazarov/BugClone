# SPDX-License-Identifier: Apache-2.0
"""Explicit source directories are checked against the capsule before a replay runs (NFR-20, T-32)."""

from __future__ import annotations

from pathlib import Path

import pytest

from bugclone_orchestrator.source_check import SourceMismatchError, check_explicit_source, source_content_digest


def _tree(root: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        path = root.joinpath(*rel.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


BASE = {"app/main.py": b"print('ok')\n", "README.md": b"# synthetic\n"}


@pytest.mark.req("NFR-20", "T-32")
def test_content_digest_ignores_line_ends_metadata_and_secret_like_paths(tmp_path: Path) -> None:
    lf = source_content_digest(_tree(tmp_path / "lf", BASE))
    crlf = source_content_digest(_tree(tmp_path / "crlf", {k: v.replace(b"\n", b"\r\n") for k, v in BASE.items()}))
    extra = _tree(
        tmp_path / "extra",
        {**BASE, ".git/HEAD": b"ref: refs/heads/main\n", "app/__pycache__/main.pyc": b"\0", ".env": b"X=1\n"},
    )
    assert lf.startswith("sha256:") and len(lf) == 71
    assert lf == crlf == source_content_digest(extra)


@pytest.mark.req("NFR-20", "T-32")
def test_content_digest_changes_with_content_names_and_added_files(tmp_path: Path) -> None:
    base = source_content_digest(_tree(tmp_path / "a", BASE))
    changed = source_content_digest(_tree(tmp_path / "b", {**BASE, "app/main.py": b"print('fixed')\n"}))
    renamed = source_content_digest(
        _tree(tmp_path / "c", {"app/run.py": BASE["app/main.py"], "README.md": b"# synthetic\n"})
    )
    added = source_content_digest(_tree(tmp_path / "d", {**BASE, "app/extra.py": b"\n"}))
    assert len({base, changed, renamed, added}) == 4


@pytest.mark.req("NFR-20", "T-32")
def test_plain_directory_is_verified_by_digest_or_refused(tmp_path: Path) -> None:
    good = _tree(tmp_path / "good", BASE)
    digest = source_content_digest(good)
    ok = check_explicit_source(good, good, commit="a" * 40, content_sha256=digest)
    assert ok.verified and ok.method == "content-digest"

    wrong = _tree(tmp_path / "wrong", {**BASE, "app/main.py": b"print('fixed')\n"})
    with pytest.raises(SourceMismatchError) as caught:
        check_explicit_source(wrong, wrong, commit="a" * 40, content_sha256=digest)
    assert caught.value.details["remediation"]


@pytest.mark.req("NFR-20", "T-32")
def test_capsule_without_a_content_digest_leaves_a_plain_directory_unverified(tmp_path: Path) -> None:
    src = _tree(tmp_path / "src", BASE)
    result = check_explicit_source(src, src, commit="a" * 40, content_sha256=None)
    assert not result.verified and result.method == "none"


@pytest.mark.req("NFR-20", "T-32")
def test_a_directory_inside_another_repository_is_not_taken_for_that_repository(tmp_path: Path) -> None:
    # only the top level of a working tree is compared by commit; a nested plain directory falls back
    # to the content digest
    src = _tree(tmp_path / "nested", BASE)
    result = check_explicit_source(src, src, commit="b" * 40, content_sha256=source_content_digest(src))
    assert result.verified and result.method == "content-digest"
