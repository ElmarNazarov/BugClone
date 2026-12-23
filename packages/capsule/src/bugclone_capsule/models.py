# SPDX-License-Identifier: Apache-2.0
"""Typed inputs and results of the capsule library.

``CapsuleInputs`` carries *pre-rendered* content (tests, fixtures, schema, oracle, replay launch
template, reports, privacy report). The capsule library never renders tests or scans privacy itself,
so it has no dependency on the oracle or privacy packages: the packaging activity hands it the
outputs of ``bugclone_oracle.render_*`` and ``bugclone_privacy.leak_gate``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from bugclone_capsule.layout import FileRole, check_leaf_name, check_screenshot_name
from bugclone_capsule.portability import PortabilityDocument
from bugclone_domain.enums import CapsuleVariant, DataMode, Verdict
from bugclone_domain.models.app import AppSpec, LaunchManifest
from bugclone_domain.models.capsule import (
    CapsuleManifest,
    CapsulePrivacy,
    CapsuleRuntime,
    CapsuleSource,
    CapsuleVerification,
    ExperimentSummary,
)
from bugclone_domain.models.dataset import DatasetSpec
from bugclone_domain.models.oracle import OracleResult, OracleSpec, ReferenceSignature
from bugclone_domain.models.platform import DeviceTarget
from bugclone_domain.version import TOOL_VERSION

MIB = 1024 * 1024

#: NFR-10: default cap of the capsule non-source payload.
DEFAULT_MAX_PAYLOAD_BYTES = 250 * MIB


class ExtraFile(BaseModel):
    """An additional file placed under one of the layout directories (e.g. a MongoDB fixture plan)."""

    model_config = ConfigDict(extra="forbid")

    directory: Literal["app", "fixtures", "tests", "evidence", "reports"]
    name: str
    content: bytes
    role: FileRole = "other"
    executable: bool = False

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        return check_leaf_name(v)


class PackagedExperiment(BaseModel):
    """An experiment packaged with the capsule (FP-07, FP-14): its summary for ``manifest.experiments``,
    the full ``ExperimentResult`` JSON and, for fault injection, the ``bugclone.fault-events.v1`` log.
    The builder writes them to ``evidence/experiments/<id>.json`` and ``<id>.fault-events.json`` and sets
    the summary's ``result_path`` / ``fault_events_path``; paths given in ``summary`` are ignored."""

    model_config = ConfigDict(extra="forbid")

    summary: ExperimentSummary
    result: dict[str, Any] = Field(description="ExperimentResult as JSON (already sanitized)")
    fault_events: bytes | None = Field(default=None, description="bugclone.fault-events.v1 JSON (sanitized)")

    @field_validator("summary")
    @classmethod
    def _leaf(cls, v: ExperimentSummary) -> ExperimentSummary:
        check_leaf_name(v.experiment_id)
        return v


class CapsuleInputs(BaseModel):
    """Everything needed to write a capsule directory (§11.1). All content is already sanitized."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=False)

    capsule_id: str = Field(min_length=1)
    case_id: str = Field(min_length=1)
    run_id: str = Field(min_length=1)
    created_at: datetime = Field(description="Fixed timestamp; part of the deterministic output")
    title: str = Field(min_length=1, max_length=300)
    expected_result: str = Field(
        min_length=1, max_length=4000, description="Human statement of what a successful replay demonstrates"
    )
    tool_version: str = TOOL_VERSION
    variant: CapsuleVariant = CapsuleVariant.SOURCE_REFERENCE
    verdict: Verdict
    source: CapsuleSource
    runtime: CapsuleRuntime = Field(default_factory=CapsuleRuntime)
    data_mode: DataMode = DataMode.SYNTHETIC_ONLY
    seed: int | None = None
    fixture_hash: str | None = None
    reference_signature_id: str | None = None
    oracle_version: str = "v1"
    verification: CapsuleVerification
    privacy: CapsulePrivacy

    app_spec: AppSpec
    launch_template: LaunchManifest | dict[str, Any] | str = Field(
        description="Policy-compiled replay launch template (YAML text or mapping); executed only by the safe runner"
    )
    source_lock: dict[str, Any] | None = Field(default=None, description="Defaults to a lock derived from `source`")
    schema_sql: str
    fixture_sql: str
    dataset_spec: DatasetSpec | dict[str, Any] | None = None
    oracle: OracleSpec
    test_api_py: str | None = None
    test_ui_spec_ts: str | None = None
    negative_control_fixture_sql: str | None = None
    negative_control_files: dict[str, bytes] = Field(default_factory=dict)
    normalized_reference: ReferenceSignature | dict[str, Any] | None = None
    replay_results: list[OracleResult] = Field(default_factory=list)
    sanitized_screenshots: dict[str, bytes] = Field(default_factory=dict)
    reproduction_report: dict[str, Any] = Field(description="Structured reproduction report (ReportOut-like)")
    privacy_report: dict[str, Any] = Field(description="bugclone_privacy.PrivacyReport as JSON")
    limitations: list[str] = Field(default_factory=list)
    license_note: str | None = None
    source_archive: bytes | None = Field(default=None, description="tar.gz of distributable source (SOURCE_INCLUDED)")
    extra_files: list[ExtraFile] = Field(default_factory=list)
    portability: PortabilityDocument | None = Field(
        default=None, description="FP-28 portability document, written as app/portability.json"
    )
    experiments: list[PackagedExperiment] = Field(
        default_factory=list, description="Experiments packaged as evidence (manifest.experiments)"
    )
    max_payload_bytes: int = Field(default=DEFAULT_MAX_PAYLOAD_BYTES, ge=1)
    device_target: DeviceTarget | None = Field(
        default=None,
        description="Native device target (FP-18..20), written as app/device-target.json: the capsule replays on a "
        "device host through the device adapter, against the pinned builds",
    )

    @field_validator("reproduction_report", "privacy_report", mode="before")
    @classmethod
    def _models_to_json(cls, v: Any) -> Any:
        if isinstance(v, BaseModel):
            return v.model_dump(mode="json")
        return v

    @field_validator("sanitized_screenshots")
    @classmethod
    def _screenshot_names(cls, v: dict[str, bytes]) -> dict[str, bytes]:
        for name in v:
            check_screenshot_name(name)
        return v

    @field_validator("negative_control_files")
    @classmethod
    def _negative_names(cls, v: dict[str, bytes]) -> dict[str, bytes]:
        for name in v:
            check_leaf_name(name)
        return v


class CapsuleSigningKey(BaseModel):
    """Ed25519 private key (PEM, unencrypted PKCS#8) used to sign a capsule manifest."""

    model_config = ConfigDict(extra="forbid")

    private_key_pem: bytes = Field(repr=False)
    key_id: str = Field(min_length=1, max_length=200)


class CapsuleLimits(BaseModel):
    """Read/extract limits (TH-06, NFR-08, NFR-10). Enforced before and while decompressing."""

    model_config = ConfigDict(extra="forbid")

    max_entries: int = Field(default=10_000, ge=1)
    max_total_bytes: int = Field(default=1024 * MIB, ge=1, description="Total expanded size")
    max_file_bytes: int = Field(default=512 * MIB, ge=1)
    max_payload_bytes: int = Field(default=DEFAULT_MAX_PAYLOAD_BYTES, ge=1, description="Non-source payload")
    max_ratio: float = Field(default=250.0, gt=1.0, description="Max expanded/compressed ratio per entry")
    ratio_min_bytes: int = Field(default=1 * MIB, ge=0, description="Ratio is checked for entries above this size")
    max_document_bytes: int = Field(default=16 * MIB, ge=1, description="manifest/checksums/oracle/lock parse cap")


IssueSeverity = Literal["error", "warning"]


class CapsuleIssue(BaseModel):
    """One finding of inspection/verification. Messages never contain file contents."""

    model_config = ConfigDict(extra="forbid")

    code: str
    severity: IssueSeverity = "error"
    path: str | None = None
    message: str


class CapsuleFileStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    role: str
    bytes: int
    sha256: str | None = None
    executable: bool = False
    status: Literal["ok", "hash_mismatch", "size_mismatch", "missing", "unlisted"]


class CapsuleInspection(BaseModel):
    """Result of :func:`inspect_capsule` / :func:`verify_capsule`. Nothing in the capsule is executed."""

    model_config = ConfigDict(extra="forbid")

    path: str
    format: Literal["bcz", "directory"]
    valid: bool
    archive_sha256: str | None = None
    manifest: CapsuleManifest | None = None
    manifest_hash: str | None = None
    capsule_id: str | None = None
    case_id: str | None = None
    run_id: str | None = None
    variant: CapsuleVariant | None = None
    verdict: Verdict | None = None
    signed: bool = False
    signature_key_id: str | None = None
    signature_verified: bool | None = None
    entry_count: int = 0
    total_bytes: int = 0
    payload_bytes: int = 0
    files: list[CapsuleFileStatus] = Field(default_factory=list)
    executable_files: list[str] = Field(default_factory=list)
    requirements: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    issues: list[CapsuleIssue] = Field(default_factory=list)

    @property
    def errors(self) -> list[CapsuleIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[CapsuleIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    def summary(self) -> dict[str, Any]:
        """Stable, compact JSON summary (``bugclone capsule inspect --json``)."""
        manifest = self.manifest
        return {
            "path": self.path,
            "format": self.format,
            "valid": self.valid,
            "archive_sha256": self.archive_sha256,
            "manifest_hash": self.manifest_hash,
            "capsule_id": self.capsule_id,
            "case_id": self.case_id,
            "run_id": self.run_id,
            "variant": self.variant.value if self.variant else None,
            "verdict": self.verdict.value if self.verdict else None,
            "verification": manifest.verification.model_dump(mode="json") if manifest else None,
            "privacy": manifest.privacy.model_dump(mode="json") if manifest else None,
            "source": manifest.source.model_dump(mode="json") if manifest else None,
            "runtime": manifest.runtime.model_dump(mode="json") if manifest else None,
            "tool_version": manifest.tool_version if manifest else None,
            "created_at": manifest.created_at.isoformat() if manifest else None,
            "entrypoints": dict(manifest.entrypoints) if manifest else {},
            "signed": self.signed,
            "signature_key_id": self.signature_key_id,
            "signature_verified": self.signature_verified,
            "entry_count": self.entry_count,
            "total_bytes": self.total_bytes,
            "payload_bytes": self.payload_bytes,
            "executable_files": list(self.executable_files),
            "requirements": list(self.requirements),
            "limitations": list(self.limitations),
            "issues": [i.model_dump(mode="json") for i in self.issues],
        }
