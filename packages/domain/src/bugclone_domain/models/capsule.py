"""Portable Bug Capsule manifest (§11.2).

The manifest hash is ``sha256`` over canonical JSON of the manifest *without* the ``signature``
field. The signature (optional, ed25519) attests the signer, not the truth of the claims.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator

from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import CapsuleVariant, DataMode, ExportGate, RunProfile, SourceKind, Verdict
from bugclone_domain.models.common import StrictModel
from bugclone_domain.version import CAPSULE_SCHEMA


class CapsuleFile(StrictModel):
    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes: int = Field(ge=0)
    executable: bool = Field(default=False, description="Executed only by the BugClone replay safe runner")
    role: Literal[
        "manifest_doc",
        "app_spec",
        "launch_template",
        "source_lock",
        "source_archive",
        "schema",
        "fixture",
        "negative_fixture",
        "dataset_spec",
        "oracle",
        "test",
        "evidence",
        "report",
        "readme",
        "limitations",
        "other",
    ] = "other"

    @field_validator("path")
    @classmethod
    def _safe_relative(cls, v: str) -> str:
        norm = v.replace("\\", "/")
        if norm.startswith("/") or ":" in norm.split("/")[0] or ".." in norm.split("/") or norm != v:
            raise ValueError(f"unsafe capsule path: {v!r}")
        return v


class CapsuleSource(StrictModel):
    kind: SourceKind
    commit: str | None = None
    snapshot_sha256: str | None = None
    source_included: bool = False
    requires_authorized_checkout: bool = True
    repo_uri_redacted: str | None = None


class CapsuleRuntime(StrictModel):
    profile: RunProfile = RunProfile.LOCAL_TRUSTED
    images: list[str] = Field(default_factory=list)
    adapter: str | None = None
    adapter_version: str | None = None
    support_profile_ids: list[str] = Field(default_factory=list)
    runner_image: str | None = None


class CapsuleVerification(StrictModel):
    matched_replays: int = 0
    total_replays: int = 0
    negative_control: Literal["PASS", "FAIL", "NOT_RUN"] = "NOT_RUN"


class CapsulePrivacy(StrictModel):
    gate: ExportGate = ExportGate.NOT_RUN
    scope: str = "listed-export-files"
    findings_count: int = 0


class CapsuleSignature(StrictModel):
    algorithm: Literal["ed25519"] = "ed25519"
    key_id: str
    value: str


class CapsuleManifest(StrictModel):
    schema_version: Literal["bugclone.capsule.v1"] = CAPSULE_SCHEMA
    capsule_id: str
    case_id: str
    run_id: str
    created_at: datetime
    tool_version: str
    capsule_variant: CapsuleVariant
    verdict: Verdict
    source: CapsuleSource
    runtime: CapsuleRuntime
    oracle_version: str = "v1"
    oracle_sha256: str
    reference_signature_id: str | None = None
    data_mode: DataMode = DataMode.SYNTHETIC_ONLY
    seed: int | None = None
    fixture_hash: str | None = None
    verification: CapsuleVerification
    privacy: CapsulePrivacy
    files: list[CapsuleFile]
    limitations: list[str] = Field(default_factory=list)
    entrypoints: dict[str, str] = Field(default_factory=lambda: {"replay": "bugclone replay <capsule>"})
    signature: CapsuleSignature | None = None

    def manifest_hash(self) -> str:
        return content_hash(self.model_dump(mode="json", exclude={"signature"}))
