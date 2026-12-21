# SPDX-License-Identifier: Apache-2.0
"""Sources, artifact metadata, cases and case evidence (§6.1)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from bugclone_api.db.base import Base, created_at_col, fk, id_pk, updated_at_col, version_col
from bugclone_api.db.types import JSONType, StrEnumType, UTCDateTime, id_column_type
from bugclone_domain.enums import (
    ArtifactRole,
    ArtifactStatus,
    CaseCategory,
    CaseState,
    ConfidenceClass,
    DataClassification,
    DataMode,
    FactKind,
    HypothesisState,
    RunProfile,
    SourceKind,
    Verdict,
)


class Source(Base):
    """Immutable source revision registration. Repository credentials never live in the DB."""

    __tablename__ = "sources"

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id")
    kind: Mapped[SourceKind] = mapped_column(StrEnumType(SourceKind, 32), nullable=False)
    repo_uri_redacted: Mapped[str | None] = mapped_column(sa.String(500), nullable=True)
    commit_sha: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
    ref_name: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    subdir: Mapped[str | None] = mapped_column(sa.String(300), nullable=True)
    snapshot_artifact_id: Mapped[str | None] = fk("artifacts.id", nullable=True)
    snapshot_sha256: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
    adapter_id: Mapped[str | None] = mapped_column(sa.String(100), nullable=True)
    license_note: Mapped[str | None] = mapped_column(sa.String(500), nullable=True)
    file_count: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    skipped_entries: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    created_by: Mapped[str] = fk("principals.id")
    created_at: Mapped[datetime] = created_at_col()


class Artifact(Base):
    """Artifact metadata; bytes live in the CAS. Dedup per project + classification only."""

    __tablename__ = "artifacts"
    __table_args__ = (sa.UniqueConstraint("project_id", "sha256", "classification"),)

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id")
    sha256: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    media_type: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    bytes: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    storage_key: Mapped[str] = mapped_column(sa.String(500), nullable=False)
    store_artifact_id: Mapped[str] = mapped_column(id_column_type(), nullable=False)
    classification: Mapped[DataClassification] = mapped_column(StrEnumType(DataClassification, 32), nullable=False)
    status: Mapped[ArtifactStatus] = mapped_column(StrEnumType(ArtifactStatus, 16), nullable=False, index=True)
    role: Mapped[ArtifactRole] = mapped_column(StrEnumType(ArtifactRole, 32), nullable=False)
    uploader_id: Mapped[str] = fk("principals.id")
    original_name: Mapped[str | None] = mapped_column(sa.String(255), nullable=True)
    scan: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    validation: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    reject_reason: Mapped[str | None] = mapped_column(sa.String(500), nullable=True)
    sanitized_artifact_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()
    retention_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True, index=True)
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}


class Case(Base):
    __tablename__ = "cases"
    __table_args__ = (
        sa.UniqueConstraint("project_id", "idempotency_key"),
        sa.Index("ix_cases_project_state_created", "project_id", "state", "created_at"),
    )

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id", index=False)
    title: Mapped[str] = mapped_column(sa.String(300), nullable=False)
    description_sanitized: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    redaction_count: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    category: Mapped[CaseCategory] = mapped_column(StrEnumType(CaseCategory, 32), nullable=False)
    expected: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    observed: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    source_id: Mapped[str | None] = fk("sources.id", nullable=True)
    run_profile: Mapped[RunProfile] = mapped_column(StrEnumType(RunProfile, 32), nullable=False)
    data_mode: Mapped[DataMode] = mapped_column(StrEnumType(DataMode, 40), nullable=False)
    budgets: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    external_provider_allowed: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)
    state: Mapped[CaseState] = mapped_column(StrEnumType(CaseState, 16), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    request_hash: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)
    latest_run_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    latest_verdict: Mapped[Verdict | None] = mapped_column(StrEnumType(Verdict, 32), nullable=True)
    created_by: Mapped[str] = fk("principals.id")
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}


class CaseArtifact(Base):
    """Append-only linkage; both sides must belong to the same project (enforced by the service)."""

    __tablename__ = "case_artifacts"
    __table_args__ = (sa.UniqueConstraint("case_id", "artifact_id", "role"),)

    id: Mapped[str] = id_pk()
    case_id: Mapped[str] = fk("cases.id")
    artifact_id: Mapped[str] = fk("artifacts.id")
    role: Mapped[ArtifactRole] = mapped_column(StrEnumType(ArtifactRole, 32), nullable=False)
    locator: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    attached_by: Mapped[str] = fk("principals.id", index=False)
    created_at: Mapped[datetime] = created_at_col()


class Observation(Base):
    __tablename__ = "observations"

    id: Mapped[str] = id_pk()
    case_id: Mapped[str] = fk("cases.id")
    run_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    source_artifact_id: Mapped[str | None] = fk("artifacts.id", nullable=True, index=False)
    locator: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    fact_kind: Mapped[FactKind] = mapped_column(StrEnumType(FactKind, 16), nullable=False)
    text_sanitized: Mapped[str] = mapped_column(sa.Text, nullable=False)
    confidence_class: Mapped[ConfidenceClass] = mapped_column(StrEnumType(ConfidenceClass, 16), nullable=False)
    extractor: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = created_at_col()


class Hypothesis(Base):
    __tablename__ = "hypotheses"

    id: Mapped[str] = id_pk()
    case_id: Mapped[str] = fk("cases.id")
    run_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    statement: Mapped[str] = mapped_column(sa.Text, nullable=False)
    evidence_refs: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    predicted_signal: Mapped[str] = mapped_column(sa.Text, nullable=False, default="")
    test_plan_ref: Mapped[str | None] = mapped_column(sa.String(100), nullable=True)
    state: Mapped[HypothesisState] = mapped_column(StrEnumType(HypothesisState, 16), nullable=False)
    created_at: Mapped[datetime] = created_at_col()


class Analysis(Base):
    """Latest analysis state of a case (missing inputs, code refs, verdict hint, plan pointer)."""

    __tablename__ = "analyses"

    id: Mapped[str] = id_pk()
    case_id: Mapped[str] = fk("cases.id")
    run_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    status: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    verdict_hint: Mapped[str] = mapped_column(sa.String(32), nullable=False, default="NEEDS_INPUT")
    missing_inputs: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, nullable=False, default=list)
    code_refs: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, nullable=False, default=list)
    warnings: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    # EvidenceConflict dumps (FT-06, contracts 0.11); NULL for analyses recorded before migration 0004.
    conflicts: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONType, nullable=True)
    plan_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    requested_by: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}


class VisualTimelineRecord(Base):
    """The case's visual laboratory timeline (FP-09; contracts 0.11 §5): one row per case.

    ``evidence_key`` fingerprints the visual artifacts the timeline was (or is being) built from; a new key
    queues a rebuild. ``timeline`` is the ``bugclone.visual-timeline.v1`` document with file names only;
    ``timeline_artifact_id`` is the same document stored as a derived JSON artifact. ``attempts`` counts the
    builds queued for the current evidence (a failed build is re-queued by the next read, up to a limit).
    ``requests`` remembers idempotency keys of corrections and overlay requests (key -> request hash/result).
    """

    __tablename__ = "visual_timelines"

    id: Mapped[str] = id_pk()
    case_id: Mapped[str] = fk("cases.id", index=False)
    project_id: Mapped[str] = mapped_column(id_column_type(), nullable=False)
    status: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    evidence_key: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)
    timeline: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    timeline_artifact_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    reason: Mapped[str | None] = mapped_column(sa.String(1000), nullable=True)
    attempts: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    requests: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    requested_by: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()
    version: Mapped[int] = version_col()

    __table_args__ = (sa.UniqueConstraint("case_id"),)
    __mapper_args__ = {"version_id_col": version}


class TestPlanRecord(Base):
    """Approved-or-proposed TestPlan (immutable once stored; a new plan gets a new id)."""

    __tablename__ = "test_plans"
    __test__ = False
    __table_args__ = (sa.UniqueConstraint("case_id", "plan_key"),)

    id: Mapped[str] = id_pk()
    case_id: Mapped[str] = fk("cases.id")
    project_id: Mapped[str] = fk("projects.id")
    plan_key: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    plan: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    spec_hash: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    app_spec_hash: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)
    planner: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    approval_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    created_by: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    created_at: Mapped[datetime] = created_at_col()
