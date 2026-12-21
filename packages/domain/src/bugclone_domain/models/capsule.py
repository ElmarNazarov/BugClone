# SPDX-License-Identifier: Apache-2.0
"""Portable Bug Capsule manifest (§11.2).

The manifest hash is ``sha256`` over canonical JSON of the manifest *without* the ``signature``
field. The signature (optional, ed25519) attests the signer, not the truth of the claims.

Added in 0.11 (serialized only when set, so the hash of every earlier manifest is unchanged):
``portability`` (the ``bugclone.portability.v1`` document, FP-28), ``negative_control_oracle_path`` and
``experiments`` (FP-07 / FP-14 experiment summaries).
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import Field, field_validator, model_validator

from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import CapsuleVariant, DataMode, ExportGate, RunProfile, SourceKind, Verdict
from bugclone_domain.models.common import StrictModel, omit_empty, omit_none
from bugclone_domain.models.platform import ExperimentKind, ExperimentVariantResult
from bugclone_domain.version import CAPSULE_SCHEMA, PORTABILITY_SCHEMA

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def safe_capsule_path(value: str) -> str:
    """A relative capsule path with forward slashes, no drive, no root and no ``..`` segment."""
    norm = value.replace("\\", "/")
    if not value or norm.startswith("/") or ":" in norm.split("/")[0] or ".." in norm.split("/") or norm != value:
        raise ValueError(f"unsafe capsule path: {value!r}")
    return value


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


# ---------------------------------------------------------------------------- portability (FP-28)
class PortabilityFileDigest(StrictModel):
    path: str = Field(min_length=1, max_length=240, description="Capsule path, or source path for lockfiles")
    sha256: str | None = Field(default=None, description="Lower-case hex; filled by the builder for capsule files")

    @field_validator("sha256")
    @classmethod
    def _hex(cls, v: str | None) -> str | None:
        if v is not None and not _HEX64.match(v):
            raise ValueError("sha256 must be 64 lower-case hex characters")
        return v


class PortabilityAdapterRef(StrictModel):
    kind: Literal["app", "datastore", "dependency", "device"]
    name: str = Field(min_length=1, max_length=100)
    version: str = Field(min_length=1, max_length=64)


class PortabilityImageRef(StrictModel):
    service: str
    origin: Literal["digest", "tag", "build"]
    ref: str | None = Field(default=None, description="Image reference as declared")
    digest: str | None = Field(default=None, description="sha256:<hex> when the reference is digest-pinned")
    build_context: str | None = None
    dockerfile: str | None = None


class PortabilitySourcePin(StrictModel):
    kind: str
    commit: str | None = None
    snapshot_sha256: str | None = None
    subdir: str | None = None
    requires_authorized_checkout: bool = True


class PortabilityServiceNode(StrictModel):
    name: str
    role: str
    depends_on: list[str] = Field(default_factory=list)


class PortabilityDependencyGraph(StrictModel):
    services: list[PortabilityServiceNode] = Field(default_factory=list)
    start_order: list[str] = Field(default_factory=list)
    lockfiles: list[PortabilityFileDigest] = Field(default_factory=list)


class PortabilityFixtureSet(StrictModel):
    datastore: str = Field(description="Service name of the datastore")
    engine: str = Field(description="Canonical engine name, e.g. postgresql, mongodb, redis")
    adapter_version: str | None = None
    files: list[PortabilityFileDigest] = Field(min_length=1)


class PortabilityEventScript(StrictModel):
    id: str = Field(min_length=1, max_length=100)
    protocol: str = "http"
    file: PortabilityFileDigest


class PortabilityDevicePrerequisite(StrictModel):
    profile_id: str
    platform: Literal["android", "ios", "electron"]
    os_version: str
    automation_driver: str
    image_ref: str | None = None
    host_tools: list[str] = Field(default_factory=list, description="Executables the host must provide")


class CapsulePortability(StrictModel):
    """``bugclone.portability.v1`` (FP-28, FT-24): what a replay on another host checks before it executes
    anything. Field-for-field the document ``bugclone_capsule`` writes to ``app/portability.json``."""

    schema_version: Literal["bugclone.portability.v1"] = PORTABILITY_SCHEMA
    support_profile_ids: list[str] = Field(min_length=1)
    run_profile: RunProfile
    adapters: list[PortabilityAdapterRef] = Field(min_length=1)
    images: list[PortabilityImageRef] = Field(default_factory=list)
    runner_image: str | None = None
    source: PortabilitySourcePin
    dependency_graph: PortabilityDependencyGraph
    fixture_sets: list[PortabilityFixtureSet] = Field(default_factory=list)
    event_scripts: list[PortabilityEventScript] = Field(default_factory=list)
    device_prerequisites: list[PortabilityDevicePrerequisite] = Field(default_factory=list)
    host_requirements: list[str] = Field(default_factory=lambda: ["docker-engine", "docker-compose"])
    requires_model_provider: Literal[False] = False

    def capsule_files(self) -> list[PortabilityFileDigest]:
        """Every capsule file the document names (fixture sets and event scripts)."""
        out = [f for fs in self.fixture_sets for f in fs.files]
        out.extend(e.file for e in self.event_scripts)
        return out


# ------------------------------------------------------------------------------ experiments (FP-07, FP-14)
class ExperimentSummary(StrictModel):
    """An experiment packaged with the capsule (added in 0.11). The full ``ExperimentResult`` JSON is the
    capsule file ``result_path``; a fault-injection experiment adds its ``bugclone.fault-events.v1`` log at
    ``fault_events_path``. Both must be listed in ``CapsuleManifest.files``. ``strict_verdict`` is the
    verification gate's verdict for the experiment; the capsule verdict is decided separately."""

    experiment_id: str = Field(min_length=1, max_length=200)
    kind: ExperimentKind
    strict_verdict: str
    match_count: int = Field(default=0, ge=0)
    sample_count: int = Field(default=0, ge=0)
    confidence_interval: tuple[float, float] | None = None
    profile_fingerprint: str
    fault_profile_fingerprint: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    variants: list[ExperimentVariantResult] = Field(default_factory=list)
    result_path: str | None = None
    fault_events_path: str | None = None

    @field_validator("result_path", "fault_events_path")
    @classmethod
    def _safe(cls, v: str | None) -> str | None:
        return safe_capsule_path(v) if v is not None else None

    @model_validator(mode="after")
    def _counts(self) -> ExperimentSummary:
        if self.match_count > self.sample_count:
            raise ValueError("match_count cannot exceed sample_count")
        return self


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
    portability: CapsulePortability | None = Field(
        default=None,
        description="bugclone.portability.v1 document, also stored as app/portability.json (added in 0.11)",
        exclude_if=omit_none,
    )
    negative_control_oracle_path: str | None = Field(
        default=None,
        description="Capsule path of the negative-control oracle, listed in files (added in 0.11)",
        exclude_if=omit_none,
    )
    experiments: list[ExperimentSummary] = Field(
        default_factory=list, description="Packaged experiment summaries (added in 0.11)", exclude_if=omit_empty
    )
    signature: CapsuleSignature | None = None

    @field_validator("negative_control_oracle_path")
    @classmethod
    def _safe_oracle_path(cls, v: str | None) -> str | None:
        return safe_capsule_path(v) if v is not None else None

    @model_validator(mode="after")
    def _referenced_files_listed(self) -> CapsuleManifest:
        listed = {f.path for f in self.files}
        referenced: list[str] = []
        if self.negative_control_oracle_path is not None:
            referenced.append(self.negative_control_oracle_path)
        for experiment in self.experiments:
            referenced.extend(p for p in (experiment.result_path, experiment.fault_events_path) if p is not None)
        missing = sorted({p for p in referenced if p not in listed})
        if missing:
            raise ValueError(f"manifest references capsule files that are not listed in files: {missing}")
        return self

    def manifest_hash(self) -> str:
        return content_hash(self.model_dump(mode="json", exclude={"signature"}))
