# SPDX-License-Identifier: Apache-2.0
"""Long store roots: Windows ``MAX_PATH`` without the LongPathsEnabled policy (FR-04, NFR-17).

Every filesystem operation of the CAS uses the extended-length form for paths near ``MAX_PATH``; whatever the
host still refuses surfaces as the typed ``StoragePathTooLongError`` (503 ``BACKEND_UNAVAILABLE``).
"""

from __future__ import annotations

import errno
import os
import shutil
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest

from bugclone_artifacts import (
    FilesystemCAS,
    StoragePathTooLongError,
    is_path_too_long_error,
    long_path,
    translate_path_errors,
)
from bugclone_domain.enums import DataClassification, ErrorCode
from bugclone_domain.errors import HTTP_STATUS_BY_CODE

WINDOWS = os.name == "nt"


async def _collect(iterator: AsyncIterator[bytes]) -> bytes:
    out = bytearray()
    async for chunk in iterator:
        out.extend(chunk)
    return bytes(out)


@pytest.fixture
def long_root(tmp_path: Path) -> Iterator[Path]:
    """A store root of ~200 characters: blob markers end up far beyond 260 characters."""
    root = tmp_path
    while len(str(root)) < 200:
        root = root / ("segment-" + "x" * 20)
    yield root
    shutil.rmtree(long_path(tmp_path, force=True), ignore_errors=True)


@pytest.mark.req("FR-04", "NFR-17")
async def test_store_round_trip_under_a_long_root(long_root: Path, member: Any) -> None:
    store = FilesystemCAS(long_root)
    ref = await store.put_bytes("proj-long", b"synthetic fixture", "text/plain", DataClassification.PROJECT_SANITIZED)
    blob = store.local_path(ref)
    assert blob is not None
    markers = len(str(blob)) + len(".refs/") + len(ref.artifact_id)
    assert markers > 260, "the test must exercise paths beyond MAX_PATH"
    assert await store.read_bytes(ref) == b"synthetic fixture"
    assert await _collect(await store.get_stream("proj-long", ref.artifact_id, member("proj-long"))) == (
        b"synthetic fixture"
    )
    copy = await store.copy_to_path(ref, long_root / ("copy-" + "y" * 40) / "fixture.txt")
    assert long_path(copy.absolute()).read_bytes() == b"synthetic fixture"
    assert await store.usage_bytes("proj-long") == len(b"synthetic fixture")
    twin = await store.put_bytes("proj-long", b"synthetic fixture", "text/plain", DataClassification.PROJECT_SANITIZED)
    assert twin.storage_key == ref.storage_key  # dedup still works through the marker directory
    assert await store.delete(ref) is True
    assert await store.read_bytes(twin) == b"synthetic fixture"
    assert await store.delete(twin) is True
    assert store.local_path(twin) is None
    await store.wipe_project("proj-long")
    assert await store.usage_bytes("proj-long") == 0


@pytest.mark.req("FR-04", "NFR-17")
def test_long_path_prefix_rules(tmp_path: Path) -> None:
    short = tmp_path / "a"
    assert long_path(short) == short
    assert long_path(Path("relative") / ("x" * 300)) == Path("relative") / ("x" * 300)
    deep = tmp_path / ("z" * 250)
    if WINDOWS:
        assert str(long_path(deep)).startswith("\\\\?\\")
        assert long_path(long_path(deep)) == long_path(deep)
        assert str(long_path(Path("\\\\server\\share") / ("q" * 250))).startswith("\\\\?\\UNC\\server\\share")
        assert str(long_path(short, force=True)).startswith("\\\\?\\")
    else:
        assert long_path(deep) == deep


@pytest.mark.req("FR-04", "NFR-17")
def test_refused_long_paths_become_a_typed_backend_error() -> None:
    too_long = OSError(errno.ENAMETOOLONG, "File name too long", "/tmp/" + "n" * 300)
    assert is_path_too_long_error(too_long)
    win206 = OSError(errno.EINVAL, "The filename or extension is too long", "C:\\x")
    win206.winerror = 206  # type: ignore[attr-defined]
    assert is_path_too_long_error(win206)
    win3_long = FileNotFoundError(errno.ENOENT, "path not found", "C:\\" + "p" * 300)
    win3_long.winerror = 3  # type: ignore[attr-defined]
    assert is_path_too_long_error(win3_long)
    win3_short = FileNotFoundError(errno.ENOENT, "path not found", "C:\\short")
    win3_short.winerror = 3  # type: ignore[attr-defined]
    assert not is_path_too_long_error(win3_short)
    assert not is_path_too_long_error(PermissionError(errno.EACCES, "denied", "/tmp/x"))

    with pytest.raises(StoragePathTooLongError) as caught, translate_path_errors():
        raise too_long
    error = caught.value
    assert error.code == ErrorCode.BACKEND_UNAVAILABLE and HTTP_STATUS_BY_CODE[error.code] == 503
    assert error.details["path_length"] == len("/tmp/" + "n" * 300)
    assert "BUGCLONE_HOME" in error.details["remediation"]
    assert "n" * 50 not in str(error), "the error message never echoes the path"
    with pytest.raises(FileNotFoundError), translate_path_errors():
        raise win3_short
