# SPDX-License-Identifier: Apache-2.0
"""S3-specific behaviour with the in-memory fake client (bucket privacy, integrity, layout)."""

from __future__ import annotations

from typing import Any

import pytest

from bugclone_artifacts import S3CAS
from bugclone_domain.enums import DataClassification
from bugclone_domain.errors import BackendUnavailableError, IntegrityError


@pytest.mark.req("NFR-25", "TH-07")
async def test_missing_bucket_is_created_private_or_reported(fake_s3: Any) -> None:
    absent = S3CAS("bucket-x", client=fake_s3(bucket_exists=False))
    with pytest.raises(BackendUnavailableError) as info:
        await absent.put_bytes("proj-a", b"x", "text/plain", DataClassification.PROJECT_SANITIZED)
    assert "remediation" in info.value.details

    client = fake_s3(bucket_exists=False)
    store = S3CAS("bucket-x", client=client, create_bucket=True, prefix="/tenant/")
    ref = await store.put_bytes("proj-a", b"x", "text/plain", DataClassification.PROJECT_SANITIZED)
    assert client.bucket_exists and client.public_access_blocked
    assert client.acl_calls == 0
    assert f"tenant/{ref.storage_key}" in client.objects
    assert f"tenant/refs/proj-a/{ref.artifact_id}.json" in client.objects
    assert client.content_types[f"tenant/{ref.storage_key}"] == "text/plain"
    assert not any(k.startswith("tenant/quarantine/") for k in client.objects)


@pytest.mark.req("TH-12", "FR-04")
async def test_tampered_object_detected(fake_s3: Any) -> None:
    client = fake_s3()
    store = S3CAS("bucket-x", client=client)
    ref = await store.put_bytes("proj-a", b"original", "text/plain", DataClassification.PROJECT_SANITIZED)
    client.objects[ref.storage_key] = b"tampered"
    with pytest.raises(IntegrityError):
        await store.read_bytes(ref)

    quarantined = await store.put_quarantined("proj-a", b"upload", "text/plain", 100)
    client.objects[quarantined.storage_key] = b"swapped"
    from bugclone_domain.protocols import ScanReceipt

    with pytest.raises(IntegrityError):
        await store.publish(
            quarantined.artifact_id,
            ScanReceipt(
                artifact_id=quarantined.artifact_id, passed=True, classification=DataClassification.PROJECT_SANITIZED
            ),
        )


@pytest.mark.req("TH-06")
def test_invalid_prefix_rejected(fake_s3: Any) -> None:
    from bugclone_domain.errors import ValidationFailedError

    for prefix in ("a/../b", "a//b"):
        with pytest.raises(ValidationFailedError):
            S3CAS("bucket-x", client=fake_s3(), prefix=prefix)
