# SPDX-License-Identifier: Apache-2.0
"""Filesystem-specific behaviour: tamper detection, quarantine recovery and housekeeping."""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from bugclone_artifacts import FilesystemCAS
from bugclone_domain.enums import DataClassification
from bugclone_domain.errors import IntegrityError
from bugclone_domain.protocols import ScanReceipt


async def _collect(iterator: AsyncIterator[bytes]) -> bytes:
    out = bytearray()
    async for chunk in iterator:
        out.extend(chunk)
    return bytes(out)


@pytest.mark.req("TH-12", "FR-04")
async def test_tampered_blob_detected_on_read_and_stream(tmp_path: Path, member: Any) -> None:
    store = FilesystemCAS(tmp_path)
    ref = await store.put_bytes("proj-a", b"original", "text/plain", DataClassification.PROJECT_SANITIZED)
    blob = store.local_path(ref)
    assert blob is not None
    blob.write_bytes(b"tampered")
    with pytest.raises(IntegrityError):
        await store.read_bytes(ref)
    with pytest.raises(IntegrityError):
        await _collect(await store.get_stream("proj-a", ref.artifact_id, member("proj-a")))


@pytest.mark.req("TH-12", "FR-04")
async def test_tampered_quarantine_is_not_published_and_damaged_blob_self_heals(tmp_path: Path) -> None:
    store = FilesystemCAS(tmp_path)
    ref = await store.put_quarantined("proj-a", b"upload", "text/plain", 100)
    path = store.local_path(ref)
    assert path is not None
    path.write_bytes(b"swapped")
    with pytest.raises(IntegrityError):
        await store.publish(
            ref.artifact_id,
            ScanReceipt(artifact_id=ref.artifact_id, passed=True, classification=DataClassification.PROJECT_SANITIZED),
        )

    good = await store.put_bytes("proj-a", b"content", "text/plain", DataClassification.PROJECT_SANITIZED)
    blob = store.local_path(good)
    assert blob is not None
    blob.write_bytes(b"corrupt")
    again = await store.put_bytes("proj-a", b"content", "text/plain", DataClassification.PROJECT_SANITIZED)
    assert again.storage_key == good.storage_key
    assert await store.read_bytes(good) == b"content"


@pytest.mark.req("NFR-12", "FR-04")
async def test_publish_recovers_after_interrupted_move(tmp_path: Path) -> None:
    store = FilesystemCAS(tmp_path)
    ref = await store.put_quarantined("proj-a", b"resume", "text/plain", 100)
    receipt = ScanReceipt(artifact_id=ref.artifact_id, passed=True, classification=DataClassification.PROJECT_SANITIZED)
    quarantined = store.local_path(ref)
    assert quarantined is not None
    # Simulate a crash after the blob was moved but before the reference was written.
    from bugclone_artifacts.ids import blob_key

    target = store.root / blob_key("proj-a", DataClassification.PROJECT_SANITIZED, ref.sha256)
    target.parent.mkdir(parents=True)
    os.replace(quarantined, target)
    published = await store.publish(ref.artifact_id, receipt)
    assert await store.read_bytes(published) == b"resume"


@pytest.mark.req("TH-14")
async def test_purge_quarantine_removes_only_old_entries(tmp_path: Path) -> None:
    store = FilesystemCAS(tmp_path)
    old = await store.put_quarantined("proj-a", b"old", "text/plain", 10)
    fresh = await store.put_quarantined("proj-a", b"new", "text/plain", 10)
    stale_time = time.time() - 3600
    for suffix in (".bin", ".json"):
        os.utime(store.root / "quarantine" / f"{old.artifact_id}{suffix}", (stale_time, stale_time))
    (store.root / "tmp" / "abandoned.part").write_bytes(b"partial")
    os.utime(store.root / "tmp" / "abandoned.part", (stale_time, stale_time))
    assert await store.purge_quarantine(600) == 3
    assert store.local_path(old) is None
    assert store.local_path(fresh) is not None


@pytest.mark.req("FR-04", "NFR-15")
async def test_concurrent_identical_publishes_store_one_blob(tmp_path: Path) -> None:
    store = FilesystemCAS(tmp_path)
    refs = await asyncio.gather(
        *(
            store.put_bytes("proj-a", b"same bytes", "text/plain", DataClassification.PROJECT_SANITIZED)
            for _ in range(8)
        )
    )
    assert len({r.storage_key for r in refs}) == 1
    assert len({r.artifact_id for r in refs}) == 8
    assert await store.usage_bytes("proj-a") == len(b"same bytes")
    blob = store.local_path(refs[0])
    assert blob is not None
    assert len(list(blob.with_name(blob.name + ".refs").iterdir())) == 8
