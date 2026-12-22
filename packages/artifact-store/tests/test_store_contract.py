# SPDX-License-Identifier: Apache-2.0
"""Behaviour shared by FilesystemCAS and S3CAS (fake client; MinIO when Docker is available)."""

from __future__ import annotations

import hashlib
import io
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest

from bugclone_artifacts import (
    S3CAS,
    ArtifactAccessDeniedError,
    ArtifactNotFoundError,
    FilesystemCAS,
    InvalidIdentifierError,
    PayloadTooLargeError,
)
from bugclone_domain.enums import ArtifactStatus, DataClassification, Scope
from bugclone_domain.errors import ConflictError, IntegrityError, PolicyDeniedError, ValidationFailedError
from bugclone_domain.protocols import ArtifactStore, Principal, ScanReceipt

SANITIZED = DataClassification.PROJECT_SANITIZED
RESTRICTED = DataClassification.PROJECT_RESTRICTED


async def chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


async def collect(iterator: AsyncIterator[bytes]) -> bytes:
    out = bytearray()
    async for chunk in iterator:
        out.extend(chunk)
    return bytes(out)


def receipt(artifact_id: str, classification: DataClassification = SANITIZED, passed: bool = True) -> ScanReceipt:
    return ScanReceipt(artifact_id=artifact_id, passed=passed, classification=classification)


@pytest.mark.req("FR-04", "NFR-08")
async def test_streaming_quarantine_records_provenance(store: FilesystemCAS | S3CAS) -> None:
    assert isinstance(store, ArtifactStore)
    ref = await store.put_quarantined("proj-a", chunks(b"hello ", b"world"), "Text/Plain", 1024)
    assert ref.sha256 == hashlib.sha256(b"hello world").hexdigest()
    assert ref.bytes == 11
    assert ref.media_type == "text/plain"
    assert ref.status == ArtifactStatus.QUARANTINED.value
    assert ref.classification is RESTRICTED
    assert ref.storage_key == f"quarantine/{ref.artifact_id}"
    assert uuid.UUID(ref.artifact_id).version == 7
    assert await store.read_bytes(ref) == b"hello world"
    assert (await store.get_quarantined(ref.artifact_id)).sha256 == ref.sha256


@pytest.mark.req("NFR-08", "FR-03", "NFR-18")
async def test_max_bytes_enforced_while_streaming(store: FilesystemCAS | S3CAS) -> None:
    async def endless() -> AsyncIterator[bytes]:
        for _ in range(1000):
            yield b"x" * 1024

    with pytest.raises(PayloadTooLargeError) as info:
        await store.put_quarantined("proj-a", endless(), "application/octet-stream", 4096)
    assert info.value.http_status == 413
    assert info.value.details["max_bytes"] == 4096
    if isinstance(store, FilesystemCAS):
        assert list((store.root / "tmp").iterdir()) == []
        assert list((store.root / "quarantine").iterdir()) == []
    assert await store.usage_bytes() == 0


@pytest.mark.req("FR-04", "TH-07")
async def test_publish_dedup_within_project_and_classification(store: FilesystemCAS | S3CAS, member: Any) -> None:
    payload = b'{"order": 1}'
    first = await store.put_quarantined("proj-a", chunks(payload), "application/json", 1024)
    second = await store.put_quarantined("proj-a", chunks(payload), "application/json", 1024)
    pub1 = await store.publish(first.artifact_id, receipt(first.artifact_id))
    pub2 = await store.publish(second.artifact_id, receipt(second.artifact_id))
    sha = hashlib.sha256(payload).hexdigest()
    assert pub1.storage_key == pub2.storage_key == f"projects/proj-a/PROJECT_SANITIZED/{sha[:2]}/{sha}"
    assert pub1.status == ArtifactStatus.PUBLISHED.value
    assert await store.usage_bytes("proj-a") == len(payload)

    other_class = await store.put_bytes("proj-a", payload, "application/json", RESTRICTED)
    other_project = await store.put_bytes("proj-b", payload, "application/json", SANITIZED)
    assert len({pub1.storage_key, other_class.storage_key, other_project.storage_key}) == 3

    principal = member("proj-a")
    assert await collect(await store.get_stream("proj-a", pub2.artifact_id, principal)) == payload

    assert await store.delete(pub1) is True
    assert await store.read_bytes(pub2) == payload  # blob survives while referenced
    with pytest.raises(ArtifactNotFoundError):
        await store.read_bytes(pub1)
    assert await store.delete(pub2) is True
    assert await store.usage_bytes("proj-a") == len(payload)  # only the RESTRICTED copy remains
    assert await store.delete(pub2) is False


@pytest.mark.req("FR-05", "TH-05")
async def test_publish_requires_matching_passed_scan(store: FilesystemCAS | S3CAS) -> None:
    ref = await store.put_quarantined("proj-a", chunks(b"raw"), "text/plain", 100)
    with pytest.raises(PolicyDeniedError):
        await store.publish(ref.artifact_id, receipt(ref.artifact_id, passed=False))
    with pytest.raises(ValidationFailedError):
        await store.publish(ref.artifact_id, receipt("0190f3c2-0000-7000-8000-000000000000"))
    published = await store.publish(ref.artifact_id, receipt(ref.artifact_id))
    again = await store.publish(ref.artifact_id, receipt(ref.artifact_id))
    assert again.storage_key == published.storage_key
    with pytest.raises(ConflictError):
        await store.publish(ref.artifact_id, receipt(ref.artifact_id, RESTRICTED))
    with pytest.raises(ArtifactNotFoundError):
        await store.publish("0190f3c2-0000-7000-8000-00000000abcd", receipt("0190f3c2-0000-7000-8000-00000000abcd"))


@pytest.mark.req("FR-01", "TH-07", "T-01")
async def test_cross_project_access_is_not_found(store: FilesystemCAS | S3CAS, member: Any) -> None:
    ref = await store.put_bytes("proj-a", b"evidence", "text/plain", SANITIZED)
    outsider = member("proj-b")
    with pytest.raises(ArtifactNotFoundError):
        await store.get_stream("proj-a", ref.artifact_id, outsider)
    with pytest.raises(ArtifactNotFoundError):
        await store.get_stream("proj-b", ref.artifact_id, outsider)  # guessed id under own project
    admin = Principal(id="root", is_bootstrap_admin=True)
    assert await collect(await store.get_stream("proj-a", ref.artifact_id, admin)) == b"evidence"


@pytest.mark.req("FR-01", "TH-07", "NFR-25")
async def test_restricted_artifacts_need_restricted_scope(store: FilesystemCAS | S3CAS, member: Any) -> None:
    ref = await store.put_bytes("proj-a", b"raw upload", "text/plain", RESTRICTED)
    with pytest.raises(ArtifactAccessDeniedError):
        await store.get_stream("proj-a", ref.artifact_id, member("proj-a"))
    scoped = member("proj-a", scopes=[Scope.ARTIFACT_RESTRICTED_READ.value])
    assert await collect(await store.get_stream("proj-a", ref.artifact_id, scoped)) == b"raw upload"
    owner = member("proj-a", role="owner")
    assert await collect(await store.get_stream("proj-a", ref.artifact_id, owner)) == b"raw upload"


@pytest.mark.req("TH-06", "TH-07")
@pytest.mark.parametrize("bad", ["../etc", "a/b", "a\\b", "CON", "nul", "", ".hidden", "x" * 200, "C:evil", "a..b/"])
async def test_path_traversal_and_windows_names_rejected(store: FilesystemCAS | S3CAS, bad: str) -> None:
    with pytest.raises(InvalidIdentifierError):
        await store.put_quarantined(bad, chunks(b"x"), "text/plain", 10)


@pytest.mark.req("TH-06", "TH-12")
async def test_manipulated_reference_is_rejected(store: FilesystemCAS | S3CAS) -> None:
    ref = await store.put_bytes("proj-a", b"data", "text/plain", SANITIZED)
    forged = ref.model_copy(update={"storage_key": "../../outside"})
    with pytest.raises(IntegrityError):
        await store.read_bytes(forged)
    with pytest.raises(InvalidIdentifierError):
        await store.read_bytes(ref.model_copy(update={"project_id": "../proj-b"}))
    with pytest.raises(InvalidIdentifierError):
        await store.put_quarantined("proj-a", chunks(b"x"), "not a media type", 10)


@pytest.mark.req("NFR-08")
@pytest.mark.parametrize(
    "make_source",
    [
        lambda: b"payload-bytes",
        lambda: bytearray(b"payload-bytes"),
        lambda: [b"payload-", b"bytes"],
        lambda: iter([b"payload", b"-bytes"]),
        lambda: io.BytesIO(b"payload-bytes"),
    ],
    ids=["bytes", "bytearray", "list", "iterator", "file"],
)
async def test_accepts_bytes_iterables_and_file_objects(store: FilesystemCAS | S3CAS, make_source: Any) -> None:
    ref = await store.put_quarantined("proj-a", make_source(), "application/octet-stream", 100)
    assert await store.read_bytes(ref) == b"payload-bytes"


@pytest.mark.req("NFR-08")
async def test_async_reader_and_rejects_text(store: FilesystemCAS | S3CAS) -> None:
    class AsyncReader:
        def __init__(self) -> None:
            self._buf = io.BytesIO(b"async-data")

        async def read(self, size: int = -1) -> bytes:
            return self._buf.read(size)

    ref = await store.put_quarantined("proj-a", AsyncReader(), "application/octet-stream", 100)
    assert await store.read_bytes(ref) == b"async-data"
    with pytest.raises(TypeError):
        await store.put_quarantined("proj-a", "text is not bytes", "text/plain", 100)


@pytest.mark.req("FR-04", "TH-14")
async def test_delete_quarantined_and_wipe_project(store: FilesystemCAS | S3CAS) -> None:
    quarantined = await store.put_quarantined("proj-w", chunks(b"q"), "text/plain", 10)
    assert await store.delete(quarantined) is True
    with pytest.raises(ArtifactNotFoundError):
        await store.get_quarantined(quarantined.artifact_id)
    published = await store.put_bytes("proj-w", b"p", "text/plain", SANITIZED)
    await store.wipe_project("proj-w")
    with pytest.raises(ArtifactNotFoundError):
        await store.get_ref("proj-w", published.artifact_id)
    assert await store.usage_bytes("proj-w") == 0


@pytest.mark.req("FR-04")
async def test_copy_to_path_and_local_path(store: FilesystemCAS | S3CAS, tmp_path: Any) -> None:
    ref = await store.put_bytes("proj-a", b"materialize me", "text/plain", SANITIZED)
    dest = await store.copy_to_path(ref, tmp_path / "out" / "file.txt")
    assert dest.read_bytes() == b"materialize me"
    local = store.local_path(ref)
    if isinstance(store, FilesystemCAS):
        assert local is not None and local.is_relative_to(store.root) and local.read_bytes() == b"materialize me"
    else:
        assert local is None
