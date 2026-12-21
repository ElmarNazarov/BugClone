# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from bugclone_artifacts import (
    S3CAS,
    ArtifactStoreSettings,
    DownloadTokenExpiredError,
    DownloadTokenInvalidError,
    FilesystemCAS,
    load_or_create_signing_key,
    make_store,
    sign_download,
    signing_key,
    verify_download,
)
from bugclone_domain.enums import DataClassification
from bugclone_domain.errors import BackendUnavailableError, ValidationFailedError

KEY = b"k" * 32
AID = "0190f3c2-7a4b-7c3d-9e8f-0123456789ab"


@pytest.mark.req("NFR-25", "T-25")
def test_token_roundtrip_and_default_ttl() -> None:
    token = sign_download(KEY, artifact_id=AID, project_id="proj-a", principal_id="user-1", now=1_000_000)
    claims = verify_download(KEY, token, now=1_000_100)
    assert (claims.artifact_id, claims.project_id, claims.principal_id) == (AID, "proj-a", "user-1")
    assert claims.expires_at - claims.issued_at == 300
    assert claims.expires_at_datetime.year >= 1970
    assert AID not in token.split(".")[2]


@pytest.mark.req("NFR-25", "T-25")
def test_token_expiry() -> None:
    token = sign_download(KEY, artifact_id=AID, project_id="proj-a", principal_id="u", ttl_s=60, now=1_000_000)
    with pytest.raises(DownloadTokenExpiredError) as info:
        verify_download(KEY, token, now=1_000_060)
    assert info.value.details == {"reason": "expired"}
    assert info.value.http_status == 403


@pytest.mark.req("NFR-25", "T-25", "TH-07")
def test_token_tamper_and_wrong_key_rejected() -> None:
    token = sign_download(KEY, artifact_id=AID, project_id="proj-a", principal_id="u", now=1_000_000)
    version, body, mac = token.split(".")
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    payload["pid"] = "proj-b"
    forged_body = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    for bad in (
        f"{version}.{forged_body}.{mac}",
        f"{version}.{body}.{mac[:-2]}AA",
        f"bcd2.{body}.{mac}",
        f"{version}.{body}",
        "",
        "a.b.c",
        f"{version}.{body}.{mac}!",
        "x" * 5000,
    ):
        with pytest.raises(DownloadTokenInvalidError):
            verify_download(KEY, bad, now=1_000_010)
    with pytest.raises(DownloadTokenInvalidError):
        verify_download(b"q" * 32, token, now=1_000_010)


@pytest.mark.req("NFR-25")
def test_token_parameter_validation() -> None:
    with pytest.raises(ValueError):
        sign_download(b"short", artifact_id=AID, project_id="p", principal_id="u")
    for ttl in (0, -5, 3601):
        with pytest.raises(ValueError):
            sign_download(KEY, artifact_id=AID, project_id="p", principal_id="u", ttl_s=ttl)
    future = sign_download(KEY, artifact_id=AID, project_id="p", principal_id="u", now=2_000_000)
    with pytest.raises(DownloadTokenInvalidError):
        verify_download(KEY, future, now=1_000_000)


@pytest.mark.req("NFR-25")
def test_signing_key_file_created_once_and_reloaded(tmp_path: Path) -> None:
    path = tmp_path / "home" / "signing.key"
    first = load_or_create_signing_key(path)
    assert len(first) == 32
    assert path.read_text().strip() == first.hex()
    assert load_or_create_signing_key(path) == first
    (tmp_path / "short.key").write_text("abcd")
    with pytest.raises(ValueError):
        load_or_create_signing_key(tmp_path / "short.key")
    assert signing_key({"BUGCLONE_HOME": str(tmp_path / "home")}) == first


@pytest.mark.req("FR-04")
def test_make_store_from_env_mapping_and_objects(tmp_path: Path) -> None:
    store = make_store({"BUGCLONE_HOME": str(tmp_path)})
    assert isinstance(store, FilesystemCAS)
    assert store.root == (tmp_path / "cas").resolve()
    custom = make_store({"BUGCLONE_CAS_ROOT": str(tmp_path / "elsewhere")})
    assert isinstance(custom, FilesystemCAS) and custom.root == (tmp_path / "elsewhere").resolve()
    app_settings = SimpleNamespace(artifact_backend="fs", home=tmp_path / "h2")
    assert isinstance(make_store(app_settings), FilesystemCAS)
    s3 = make_store(
        {
            "BUGCLONE_ARTIFACT_BACKEND": "s3",
            "BUGCLONE_S3_BUCKET": "bugclone-artifacts",
            "BUGCLONE_S3_ENDPOINT_URL": "http://127.0.0.1:1",
            "BUGCLONE_S3_REGION": "us-east-1",
            "BUGCLONE_S3_ACCESS_KEY_ID": "test",
            "BUGCLONE_S3_SECRET_ACCESS_KEY": "test-secret",
            "BUGCLONE_S3_PREFIX": "tenant1",
        }
    )
    assert isinstance(s3, S3CAS) and s3.prefix == "tenant1/"
    with pytest.raises(ValidationFailedError):
        make_store({"BUGCLONE_ARTIFACT_BACKEND": "s3"})
    with pytest.raises(ValidationFailedError):
        make_store({"BUGCLONE_ARTIFACT_BACKEND": "ftp"})
    settings = ArtifactStoreSettings.from_env({"BUGCLONE_S3_SECRET_ACCESS_KEY": "hidden-value"})
    assert "hidden-value" not in repr(settings)


@pytest.mark.req("NFR-17")
async def test_unreachable_object_store_is_typed_backend_error() -> None:
    import boto3
    from botocore.config import Config

    client = boto3.client(
        "s3",
        endpoint_url="http://127.0.0.1:9",
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test-secret",
        config=Config(retries={"max_attempts": 1, "mode": "standard"}, connect_timeout=2, read_timeout=2),
    )
    store = S3CAS("bugclone-artifacts", client=client)
    with pytest.raises(BackendUnavailableError) as info:
        await store.put_bytes("proj-a", b"x", "text/plain", DataClassification.PROJECT_SANITIZED)
    assert "test-secret" not in str(info.value.details)
