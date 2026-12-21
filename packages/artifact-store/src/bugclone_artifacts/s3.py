# SPDX-License-Identifier: Apache-2.0
"""S3-compatible content-addressed store (guide §6 ``S3CAS``; AWS S3, MinIO, Ceph RGW...).

Same object layout and semantics as :class:`bugclone_artifacts.filesystem.FilesystemCAS`, with keys
under an optional ``prefix``. Objects are written without ACLs (bucket-private); when the store
creates the bucket it also enables the public-access block where the backend supports it.
Uploads are spooled to a bounded temporary file while hashing, so ``max_bytes`` is enforced before
anything reaches the bucket. Object-store outages surface as ``BackendUnavailableError`` (NFR-17).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import tempfile
import threading
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from bugclone_artifacts.access import check_read_access
from bugclone_artifacts.errors import ArtifactNotFoundError
from bugclone_artifacts.ids import (
    blob_key,
    quarantine_key,
    safe_classification,
    safe_id,
    safe_media_type,
    safe_sha256,
)
from bugclone_artifacts.streams import CHUNK_SIZE, UploadSource, spool_to_file
from bugclone_domain.enums import ArtifactStatus, DataClassification
from bugclone_domain.errors import (
    BackendUnavailableError,
    ConflictError,
    IntegrityError,
    PolicyDeniedError,
    ValidationFailedError,
)
from bugclone_domain.ids import new_id
from bugclone_domain.protocols import ArtifactRef, Principal, ScanReceipt

T = TypeVar("T")

SPOOL_MEMORY_BYTES = 8 * 1024 * 1024
_NOT_FOUND_CODES = frozenset({"404", "NoSuchKey", "NotFound"})
_NO_BUCKET_CODES = frozenset({"404", "NoSuchBucket", "NotFound"})


def _error_code(exc: BaseException) -> str | None:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        code = response.get("Error", {}).get("Code")
        return str(code) if code is not None else None
    return None


class S3CAS:
    """Content-addressed artifact store on an S3-compatible bucket."""

    backend = "s3"

    def __init__(
        self,
        bucket: str,
        *,
        client: Any | None = None,
        prefix: str = "",
        endpoint_url: str | None = None,
        region_name: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        addressing_style: str = "path",
        create_bucket: bool = False,
        spool_dir: Path | None = None,
    ) -> None:
        if not bucket or len(bucket) > 255:
            raise ValidationFailedError("invalid bucket name")
        self.bucket = bucket
        clean_prefix = prefix.strip("/")
        if clean_prefix and any(part in ("", ".", "..") for part in clean_prefix.split("/")):
            raise ValidationFailedError("invalid key prefix")
        self.prefix = f"{clean_prefix}/" if clean_prefix else ""
        self._create_bucket = create_bucket
        self._region = region_name
        self._spool_dir = spool_dir
        self._lock = threading.RLock()
        self._bucket_ready = False
        if client is None:
            import boto3
            from botocore.config import Config

            client = boto3.client(
                "s3",
                endpoint_url=endpoint_url,
                region_name=region_name,
                aws_access_key_id=access_key_id,
                aws_secret_access_key=secret_access_key,
                config=Config(
                    s3={"addressing_style": addressing_style},
                    retries={"max_attempts": 5, "mode": "standard"},
                    signature_version="s3v4",
                ),
            )
        self._client = client

    # ------------------------------------------------------------------ plumbing
    def _key(self, relative: str) -> str:
        return self.prefix + relative

    async def _call(self, fn: Callable[[], T]) -> T:
        return await asyncio.to_thread(self._guarded, fn)

    def _guarded(self, fn: Callable[[], T]) -> T:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            self._ensure_bucket()
            return fn()
        except ClientError as exc:
            if _error_code(exc) in _NOT_FOUND_CODES:
                raise ArtifactNotFoundError() from exc
            raise BackendUnavailableError(
                "object storage request failed", details={"code": _error_code(exc) or "unknown"}
            ) from exc
        except BotoCoreError as exc:
            raise BackendUnavailableError(
                "object storage is unavailable", details={"error": type(exc).__name__}
            ) from exc

    def _ensure_bucket(self) -> None:
        if self._bucket_ready:
            return
        from botocore.exceptions import ClientError

        with self._lock:
            if self._bucket_ready:
                return
            try:
                self._client.head_bucket(Bucket=self.bucket)
            except ClientError as exc:
                if _error_code(exc) not in _NO_BUCKET_CODES or not self._create_bucket:
                    raise BackendUnavailableError(
                        "artifact bucket is not accessible",
                        details={
                            "bucket": self.bucket,
                            "remediation": "create the private bucket or set BUGCLONE_S3_CREATE_BUCKET=true",
                        },
                    ) from exc
                kwargs: dict[str, Any] = {"Bucket": self.bucket}
                if self._region and self._region != "us-east-1":
                    kwargs["CreateBucketConfiguration"] = {"LocationConstraint": self._region}
                self._client.create_bucket(**kwargs)
                try:
                    self._client.put_public_access_block(
                        Bucket=self.bucket,
                        PublicAccessBlockConfiguration={
                            "BlockPublicAcls": True,
                            "IgnorePublicAcls": True,
                            "BlockPublicPolicy": True,
                            "RestrictPublicBuckets": True,
                        },
                    )
                except ClientError:
                    pass  # not implemented by some S3-compatible servers; objects are written without ACLs
            self._bucket_ready = True

    def _exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            self._client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if _error_code(exc) in _NOT_FOUND_CODES:
                return False
            raise
        return True

    def _get_json(self, key: str) -> dict[str, Any] | None:
        from botocore.exceptions import ClientError

        try:
            body = self._client.get_object(Bucket=self.bucket, Key=key)["Body"]
        except ClientError as exc:
            if _error_code(exc) in _NOT_FOUND_CODES:
                return None
            raise
        try:
            data = json.loads(body.read().decode("utf-8"))
        finally:
            body.close()
        return data if isinstance(data, dict) else None

    def _put_json(self, key: str, payload: dict[str, Any]) -> None:
        data = json.dumps(payload, sort_keys=True).encode("utf-8")
        self._client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType="application/json")

    def _delete(self, key: str) -> bool:
        existed = self._exists(key)
        if existed:
            self._client.delete_object(Bucket=self.bucket, Key=key)
        return existed

    def _hash_object(self, key: str) -> tuple[str, int]:
        body = self._client.get_object(Bucket=self.bucket, Key=key)["Body"]
        h = hashlib.sha256()
        size = 0
        try:
            while True:
                chunk = body.read(CHUNK_SIZE)
                if not chunk:
                    break
                h.update(chunk)
                size += len(chunk)
        finally:
            body.close()
        return h.hexdigest(), size

    # ------------------------------------------------------------------ write path
    async def put_quarantined(
        self, project_id: str, stream: UploadSource, media_type: str, max_bytes: int
    ) -> ArtifactRef:
        project_id = safe_id(project_id, field="project_id")
        media_type = safe_media_type(media_type)
        if not isinstance(max_bytes, int) or max_bytes <= 0:
            raise ValidationFailedError("max_bytes must be a positive integer")
        artifact_id = new_id()
        with tempfile.SpooledTemporaryFile(max_size=SPOOL_MEMORY_BYTES, dir=self._spool_dir) as spool:
            spooled = await spool_to_file(stream, spool, max_bytes)  # type: ignore[arg-type]
            spool.seek(0)
            ref = ArtifactRef(
                artifact_id=artifact_id,
                project_id=project_id,
                sha256=spooled.sha256,
                bytes=spooled.size,
                media_type=media_type,
                classification=DataClassification.PROJECT_RESTRICTED,
                status=ArtifactStatus.QUARANTINED.value,
                storage_key=quarantine_key(artifact_id),
            )
            data_key = self._key(quarantine_key(artifact_id))

            def _upload() -> None:
                self._client.upload_fileobj(spool, self.bucket, data_key, ExtraArgs={"ContentType": media_type})
                meta = ref.model_dump(mode="json")
                meta["created_at"] = datetime.now(UTC).isoformat()
                self._put_json(data_key + ".json", meta)

            await self._call(_upload)
        return ref

    async def publish(self, artifact_id: str, review: ScanReceipt) -> ArtifactRef:
        artifact_id = safe_id(artifact_id, field="artifact_id")
        if review.artifact_id != artifact_id:
            raise ValidationFailedError("scan receipt belongs to a different artifact")
        if not review.passed:
            raise PolicyDeniedError(
                "scan did not pass; artifact stays quarantined", details={"artifact_id": artifact_id}
            )
        classification = safe_classification(review.classification)
        return await self._call(lambda: self._publish_sync(artifact_id, classification))

    def _find_published(self, artifact_id: str) -> ArtifactRef | None:
        paginator = self._client.get_paginator("list_objects_v2")
        suffix = f"/{artifact_id}.json"
        for page in paginator.paginate(Bucket=self.bucket, Prefix=self._key("refs/")):
            for item in page.get("Contents", []):
                if item["Key"].endswith(suffix):
                    data = self._get_json(item["Key"])
                    if data is not None:
                        return ArtifactRef.model_validate(data)
        return None

    def _publish_sync(self, artifact_id: str, classification: DataClassification) -> ArtifactRef:
        with self._lock:
            data_key = self._key(quarantine_key(artifact_id))
            meta = self._get_json(data_key + ".json")
            if meta is None:
                existing = self._find_published(artifact_id)
                if existing is None:
                    raise ArtifactNotFoundError("quarantined artifact not found")
                if existing.classification != classification:
                    raise ConflictError(
                        "artifact already published with a different classification",
                        details={"artifact_id": artifact_id, "classification": existing.classification.value},
                    )
                return existing
            quarantined = ArtifactRef.model_validate(meta)
            project_id = safe_id(quarantined.project_id, field="project_id")
            sha = safe_sha256(quarantined.sha256)
            relative_blob = blob_key(project_id, classification, sha)
            blob = self._key(relative_blob)
            if self._exists(data_key):
                digest, size = self._hash_object(data_key)
                if digest != sha or size != quarantined.bytes:
                    raise IntegrityError(
                        "quarantined content does not match its recorded digest", details={"artifact_id": artifact_id}
                    )
                if not (self._exists(blob) and self._hash_object(blob) == (sha, size)):
                    self._client.copy_object(
                        Bucket=self.bucket,
                        Key=blob,
                        CopySource={"Bucket": self.bucket, "Key": data_key},
                        ContentType=quarantined.media_type,
                        MetadataDirective="REPLACE",
                    )
                self._client.delete_object(Bucket=self.bucket, Key=data_key)
            elif not self._exists(blob):
                raise IntegrityError("quarantined content is missing", details={"artifact_id": artifact_id})
            self._client.put_object(Bucket=self.bucket, Key=f"{blob}.refs/{artifact_id}", Body=b"")
            ref = quarantined.model_copy(
                update={
                    "classification": classification,
                    "status": ArtifactStatus.PUBLISHED.value,
                    "storage_key": relative_blob,
                }
            )
            self._put_json(self._key(f"refs/{project_id}/{artifact_id}.json"), ref.model_dump(mode="json"))
            self._client.delete_object(Bucket=self.bucket, Key=data_key + ".json")
            return ref

    async def put_bytes(
        self, project_id: str, data: bytes, media_type: str, classification: DataClassification
    ) -> ArtifactRef:
        quarantined = await self.put_quarantined(project_id, bytes(data), media_type, max(len(data), 1))
        receipt = ScanReceipt(
            artifact_id=quarantined.artifact_id,
            passed=True,
            classification=safe_classification(classification),
            notes=["trusted internal output"],
        )
        return await self.publish(quarantined.artifact_id, receipt)

    # ------------------------------------------------------------------ read path
    def _load_ref_sync(self, project_id: str, artifact_id: str) -> ArtifactRef:
        data = self._get_json(self._key(f"refs/{project_id}/{artifact_id}.json"))
        if data is None:
            raise ArtifactNotFoundError()
        ref = ArtifactRef.model_validate(data)
        if ref.project_id != project_id or ref.artifact_id != artifact_id:
            raise IntegrityError("artifact reference is inconsistent", details={"artifact_id": artifact_id})
        return ref

    async def get_ref(self, project_id: str, artifact_id: str) -> ArtifactRef:
        project_id = safe_id(project_id, field="project_id")
        artifact_id = safe_id(artifact_id, field="artifact_id")
        return await self._call(lambda: self._load_ref_sync(project_id, artifact_id))

    async def get_quarantined(self, artifact_id: str) -> ArtifactRef:
        artifact_id = safe_id(artifact_id, field="artifact_id")
        data = await self._call(lambda: self._get_json(self._key(quarantine_key(artifact_id)) + ".json"))
        if data is None:
            raise ArtifactNotFoundError("quarantined artifact not found")
        return ArtifactRef.model_validate(data)

    def _expected_key(self, ref: ArtifactRef) -> str:
        artifact_id = safe_id(ref.artifact_id, field="artifact_id")
        project_id = safe_id(ref.project_id, field="project_id")
        sha = safe_sha256(ref.sha256)
        if ref.status == ArtifactStatus.QUARANTINED.value:
            relative = quarantine_key(artifact_id)
        else:
            relative = blob_key(project_id, safe_classification(ref.classification), sha)
        if ref.storage_key != relative:
            raise IntegrityError(
                "storage key does not match the artifact reference", details={"artifact_id": artifact_id}
            )
        return self._key(relative)

    async def get_stream(self, project_id: str, artifact_id: str, principal: Principal) -> AsyncIterator[bytes]:
        project_id = safe_id(project_id, field="project_id")
        artifact_id = safe_id(artifact_id, field="artifact_id")
        if principal.project_roles.get(project_id) is None and not principal.is_bootstrap_admin:
            raise ArtifactNotFoundError()
        ref = await self._call(lambda: self._load_ref_sync(project_id, artifact_id))
        check_read_access(principal, project_id, ref.classification)
        key = self._expected_key(ref)
        body = await self._call(lambda: self._client.get_object(Bucket=self.bucket, Key=key)["Body"])
        return self._stream_body(body, ref)

    async def _stream_body(self, body: Any, ref: ArtifactRef) -> AsyncIterator[bytes]:
        hasher = hashlib.sha256()
        size = 0
        try:
            while True:
                chunk = await asyncio.to_thread(body.read, CHUNK_SIZE)
                if not chunk:
                    break
                hasher.update(chunk)
                size += len(chunk)
                yield chunk
        finally:
            await asyncio.to_thread(body.close)
        if hasher.hexdigest() != ref.sha256 or size != ref.bytes:
            raise IntegrityError("stored content does not match its digest", details={"artifact_id": ref.artifact_id})

    async def read_bytes(self, ref: ArtifactRef) -> bytes:
        key = self._expected_key(ref)

        def _read() -> bytes:
            if ref.status != ArtifactStatus.QUARANTINED.value and not self._exists(f"{key}.refs/{ref.artifact_id}"):
                raise ArtifactNotFoundError()
            body = self._client.get_object(Bucket=self.bucket, Key=key)["Body"]
            try:
                return bytes(body.read())
            finally:
                body.close()

        data = await self._call(_read)
        if hashlib.sha256(data).hexdigest() != ref.sha256:
            raise IntegrityError("stored content does not match its digest", details={"artifact_id": ref.artifact_id})
        return data

    def local_path(self, ref: ArtifactRef) -> Path | None:
        """Objects have no local path; use :meth:`copy_to_path`."""
        self._expected_key(ref)
        return None

    async def copy_to_path(self, ref: ArtifactRef, dest: Path) -> Path:
        data = await self.read_bytes(ref)
        dest = Path(dest)

        def _write() -> None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)

        await asyncio.to_thread(_write)
        return dest

    # ------------------------------------------------------------------ delete / housekeeping
    async def delete(self, ref: ArtifactRef) -> bool:
        key = self._expected_key(ref)
        if ref.status == ArtifactStatus.QUARANTINED.value:

            def _delete_quarantined() -> bool:
                removed = self._delete(key)
                return self._delete(key + ".json") or removed

            return await self._call(_delete_quarantined)

        def _delete_published() -> bool:
            with self._lock:
                removed = self._delete(f"{key}.refs/{ref.artifact_id}")
                removed = self._delete(self._key(f"refs/{ref.project_id}/{ref.artifact_id}.json")) or removed
                listing = self._client.list_objects_v2(Bucket=self.bucket, Prefix=f"{key}.refs/", MaxKeys=1)
                if not listing.get("Contents"):
                    self._delete(key)
                return removed

        return await self._call(_delete_published)

    async def usage_bytes(self, project_id: str | None = None) -> int:
        prefix = self._key("projects/" + (f"{safe_id(project_id, field='project_id')}/" if project_id else ""))

        def _sum() -> int:
            total = 0
            paginator = self._client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
                total += sum(int(item.get("Size", 0)) for item in page.get("Contents", []))
            return total

        return await self._call(_sum)

    async def wipe_project(self, project_id: str) -> None:
        project_id = safe_id(project_id, field="project_id")

        def _wipe() -> None:
            paginator = self._client.get_paginator("list_objects_v2")
            for prefix in (self._key(f"projects/{project_id}/"), self._key(f"refs/{project_id}/")):
                for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
                    for item in page.get("Contents", []):
                        self._client.delete_object(Bucket=self.bucket, Key=item["Key"])

        await self._call(_wipe)
