# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import io
import os
import secrets
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError

from bugclone_artifacts import S3CAS, FilesystemCAS
from bugclone_domain.protocols import Principal

MINIO_IMAGE = os.environ.get("BUGCLONE_TEST_MINIO_IMAGE", "bitnamilegacy/minio:2025.4.22")


def _client_error(code: str, op: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, op)


class _Body:
    def __init__(self, data: bytes) -> None:
        self._buf = io.BytesIO(data)

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def close(self) -> None:
        self._buf.close()


class _Paginator:
    def __init__(self, client: FakeS3Client) -> None:
        self._client = client

    def paginate(self, *, Bucket: str, Prefix: str = "") -> Iterator[dict[str, Any]]:
        keys = sorted(k for k in self._client.objects if k.startswith(Prefix))
        for i in range(0, max(len(keys), 1), 2):
            chunk = keys[i : i + 2]
            yield {"Contents": [{"Key": k, "Size": len(self._client.objects[k])} for k in chunk]} if chunk else {}


class FakeS3Client:
    """In-memory subset of the boto3 S3 client API used by S3CAS (unit tests without Docker)."""

    def __init__(self, *, bucket_exists: bool = True) -> None:
        self.objects: dict[str, bytes] = {}
        self.content_types: dict[str, str] = {}
        self.bucket_exists = bucket_exists
        self.public_access_blocked = False
        self.acl_calls = 0

    def head_bucket(self, *, Bucket: str) -> dict[str, Any]:
        if not self.bucket_exists:
            raise _client_error("404", "HeadBucket")
        return {}

    def create_bucket(self, *, Bucket: str, **_: Any) -> dict[str, Any]:
        self.bucket_exists = True
        return {}

    def put_public_access_block(self, **_: Any) -> dict[str, Any]:
        self.public_access_blocked = True
        return {}

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.objects:
            raise _client_error("404", "HeadObject")
        return {"ContentLength": len(self.objects[Key])}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        if Key not in self.objects:
            raise _client_error("NoSuchKey", "GetObject")
        return {"Body": _Body(self.objects[Key])}

    def put_object(
        self, *, Bucket: str, Key: str, Body: bytes, ContentType: str | None = None, **kw: Any
    ) -> dict[str, Any]:
        if "ACL" in kw:
            self.acl_calls += 1
        self.objects[Key] = bytes(Body)
        if ContentType:
            self.content_types[Key] = ContentType
        return {}

    def upload_fileobj(self, Fileobj: Any, Bucket: str, Key: str, ExtraArgs: dict[str, Any] | None = None) -> None:
        if ExtraArgs and "ACL" in ExtraArgs:
            self.acl_calls += 1
        self.objects[Key] = Fileobj.read()
        if ExtraArgs and "ContentType" in ExtraArgs:
            self.content_types[Key] = ExtraArgs["ContentType"]

    def copy_object(self, *, Bucket: str, Key: str, CopySource: dict[str, str], **kw: Any) -> dict[str, Any]:
        source = CopySource["Key"]
        if source not in self.objects:
            raise _client_error("NoSuchKey", "CopyObject")
        self.objects[Key] = self.objects[source]
        if kw.get("ContentType"):
            self.content_types[Key] = kw["ContentType"]
        return {}

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.objects.pop(Key, None)
        return {}

    def list_objects_v2(self, *, Bucket: str, Prefix: str = "", MaxKeys: int = 1000) -> dict[str, Any]:
        keys = sorted(k for k in self.objects if k.startswith(Prefix))[:MaxKeys]
        return {"KeyCount": len(keys), "Contents": [{"Key": k, "Size": len(self.objects[k])} for k in keys]}

    def get_paginator(self, name: str) -> _Paginator:
        assert name == "list_objects_v2"
        return _Paginator(self)


def _docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@pytest.fixture(scope="session")
def minio() -> Iterator[dict[str, str]]:
    """Ephemeral MinIO (pinned image) on a random loopback port; removed after the session."""
    if not _docker_available():
        pytest.skip("Docker engine is not available")
    image_check = subprocess.run(["docker", "image", "inspect", MINIO_IMAGE], capture_output=True, timeout=60)
    if image_check.returncode != 0:
        pulled = subprocess.run(["docker", "pull", MINIO_IMAGE], capture_output=True, timeout=600)
        if pulled.returncode != 0:
            pytest.skip(f"cannot pull {MINIO_IMAGE}")
    name = f"bctest-minio-{secrets.token_hex(4)}"
    user = "bctest" + secrets.token_hex(4)
    password = secrets.token_hex(16)
    run = subprocess.run(
        [
            "docker", "run", "-d", "--rm", "--name", name,
            "-e", f"MINIO_ROOT_USER={user}", "-e", f"MINIO_ROOT_PASSWORD={password}",
            "-p", "127.0.0.1::9000", MINIO_IMAGE,
        ],
        capture_output=True,
        timeout=120,
    )  # fmt: skip
    if run.returncode != 0:
        pytest.skip("could not start the MinIO container")
    try:
        port_out = subprocess.run(["docker", "port", name, "9000/tcp"], capture_output=True, text=True, timeout=30)
        host_port = port_out.stdout.strip().splitlines()[0].rsplit(":", 1)[1]
        endpoint = f"http://127.0.0.1:{host_port}"
        import boto3

        client = boto3.client(
            "s3", endpoint_url=endpoint, aws_access_key_id=user, aws_secret_access_key=password, region_name="us-east-1"
        )
        deadline = time.monotonic() + 90
        while True:
            try:
                client.list_buckets()
                break
            except Exception:
                if time.monotonic() > deadline:
                    pytest.fail("MinIO did not become ready")
                time.sleep(1)
        yield {"endpoint": endpoint, "user": user, "password": password}
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=120)


@pytest.fixture(params=["fs", "s3-fake", pytest.param("s3-minio", marks=pytest.mark.docker)])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> FilesystemCAS | S3CAS:
    if request.param == "fs":
        return FilesystemCAS(tmp_path / "cas")
    if request.param == "s3-fake":
        return S3CAS("bugclone-test", client=FakeS3Client(bucket_exists=False), create_bucket=True, prefix="t1")
    info = request.getfixturevalue("minio")
    return S3CAS(
        f"bctest-{secrets.token_hex(4)}",
        endpoint_url=info["endpoint"],
        region_name="us-east-1",
        access_key_id=info["user"],
        secret_access_key=info["password"],
        create_bucket=True,
        prefix="cas",
    )


@pytest.fixture
def member() -> Any:
    def _member(project_id: str, *, role: str = "developer", scopes: list[str] | None = None) -> Principal:
        return Principal(id=f"user-{project_id}", project_roles={project_id: role}, scopes=scopes or [])

    return _member


@pytest.fixture
def fake_s3() -> Any:
    """Factory for in-memory S3 clients."""
    return FakeS3Client
