# SPDX-License-Identifier: Apache-2.0
"""Run specs, runs, events, activities/receipts, sandboxes, datasets, candidates, oracle runs, usage."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from bugclone_api.db.base import Base, created_at_col, fk, id_pk, updated_at_col, version_col
from bugclone_api.db.types import JSONType, StrEnumType, UTCDateTime, id_column_type
from bugclone_domain.enums import (
    ActivityState,
    DataMode,
    ExportGate,
    FixVerdict,
    OracleOutcome,
    RootCauseAssessment,
    RunEventType,
    RunKind,
    RunProfile,
    RunStatus,
    SandboxState,
    Stage,
    Verdict,
)


class RunSpec(Base):
    """Immutable run specification; limits explicitly recorded in ``params``."""

    __tablename__ = "run_specs"

    id: Mapped[str] = id_pk()
    case_id: Mapped[str] = fk("cases.id")
    source_id: Mapped[str | None] = fk("sources.id", nullable=True, index=False)
    plan_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    app_spec_artifact_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    oracle_spec_artifact_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    policy_artifact_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    params: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    spec_hash: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    created_at: Mapped[datetime] = created_at_col()


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (
        sa.UniqueConstraint("project_id", "idempotency_key"),
        sa.Index("ix_runs_claim", "status", "lease_until", "available_at"),
        sa.Index("ix_runs_case_created", "case_id", "created_at"),
    )

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id")
    case_id: Mapped[str] = fk("cases.id", index=False)
    run_spec_id: Mapped[str] = fk("run_specs.id")
    kind: Mapped[RunKind] = mapped_column(StrEnumType(RunKind, 32), nullable=False)
    profile: Mapped[RunProfile] = mapped_column(StrEnumType(RunProfile, 32), nullable=False)
    data_mode: Mapped[DataMode] = mapped_column(StrEnumType(DataMode, 40), nullable=False)
    workflow_id: Mapped[str] = mapped_column(sa.String(100), nullable=False, unique=True)
    status: Mapped[RunStatus] = mapped_column(StrEnumType(RunStatus, 32), nullable=False)
    verdict: Mapped[Verdict | None] = mapped_column(StrEnumType(Verdict, 32), nullable=True)
    root_cause: Mapped[RootCauseAssessment] = mapped_column(StrEnumType(RootCauseAssessment, 32), nullable=False)
    fix_verdict: Mapped[FixVerdict] = mapped_column(StrEnumType(FixVerdict, 32), nullable=False)
    export_gate: Mapped[ExportGate] = mapped_column(StrEnumType(ExportGate, 16), nullable=False)
    parent_run_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    capsule_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    attempt_no: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=1)
    idempotency_key: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    request_hash: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    created_by: Mapped[str] = fk("principals.id", index=False)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    available_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    progress_stage: Mapped[Stage | None] = mapped_column(StrEnumType(Stage, 32), nullable=True)
    progress_done: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    progress_total: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    progress_message: Mapped[str | None] = mapped_column(sa.String(500), nullable=True)
    waiting_reason: Mapped[str | None] = mapped_column(sa.String(500), nullable=True)
    pending_approval_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    event_seq: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    lease_owner: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    claim_token: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
    claimed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    verification: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    report: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    reference_signature: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}


class RunEvent(Base):
    """Ordered, sanitized SSE source. Primary key (run_id, seq)."""

    __tablename__ = "run_events"

    run_id: Mapped[str] = mapped_column(id_column_type(), sa.ForeignKey("runs.id"), primary_key=True)
    seq: Mapped[int] = mapped_column(sa.Integer, primary_key=True, autoincrement=False)
    event_type: Mapped[RunEventType] = mapped_column(StrEnumType(RunEventType, 32), nullable=False)
    stage: Mapped[Stage | None] = mapped_column(StrEnumType(Stage, 32), nullable=True)
    state: Mapped[RunStatus | None] = mapped_column(StrEnumType(RunStatus, 32), nullable=True)
    payload_sanitized: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


def _scope_from_run(context: Any) -> str:
    """Default ``scope`` of run activities: ``run:<run_id>`` (rows written before scopes existed)."""
    run_id = context.get_current_parameters().get("run_id")
    if not run_id:
        raise ValueError("activities without a run need an explicit scope such as 'case:<id>'")
    return f"run:{run_id}"


class Activity(Base):
    """Durable activity attempts with idempotent logical keys (FR-39, T-19).

    ``scope`` names the aggregate the logical key belongs to: ``run:<id>`` for run activities (then
    ``run_id`` is set too), ``case:<id>``, ``capsule:<id>``, ``project:<id>`` ... for run-less work.
    """

    __tablename__ = "activities"
    __table_args__ = (
        sa.UniqueConstraint("scope", "logical_key", "attempt"),
        sa.Index("ix_activities_reaper", "state", "lease_until"),
    )

    id: Mapped[str] = id_pk()
    run_id: Mapped[str | None] = fk("runs.id", nullable=True)
    scope: Mapped[str] = mapped_column(sa.String(100), nullable=False, default=_scope_from_run)
    type: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    logical_key: Mapped[str] = mapped_column(sa.String(300), nullable=False)
    attempt: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=1)
    state: Mapped[ActivityState] = mapped_column(StrEnumType(ActivityState, 16), nullable=False)
    worker_id: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    receipt_artifact_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    error: Mapped[str | None] = mapped_column(sa.String(1000), nullable=True)
    started_at: Mapped[datetime] = created_at_col()
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}


class ActivityReceipt(Base):
    """Authoritative result of a logical activity; exactly one per (scope, logical key)."""

    __tablename__ = "activity_receipts"
    __table_args__ = (sa.UniqueConstraint("scope", "logical_key"),)

    id: Mapped[str] = id_pk()
    activity_id: Mapped[str] = fk("activities.id")
    run_id: Mapped[str | None] = fk("runs.id", nullable=True, index=False)
    scope: Mapped[str] = mapped_column(sa.String(100), nullable=False, default=_scope_from_run)
    logical_key: Mapped[str] = mapped_column(sa.String(300), nullable=False)
    receipt: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    receipt_hash: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    receipt_artifact_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    created_at: Mapped[datetime] = created_at_col()


class Sandbox(Base):
    __tablename__ = "sandboxes"
    __table_args__ = (sa.Index("ix_sandboxes_cleanup", "cleanup_state", "expires_at"),)

    id: Mapped[str] = id_pk()
    run_id: Mapped[str] = fk("runs.id")
    executor_id: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    runtime_handle: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    network_handle: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    state: Mapped[SandboxState] = mapped_column(StrEnumType(SandboxState, 16), nullable=False)
    cleanup_state: Mapped[str] = mapped_column(sa.String(16), nullable=False, default="PENDING")
    cleanup_errors: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()


class DatasetSpecRecord(Base):
    """Immutable dataset specification of a run (seed, mode, generator version)."""

    __tablename__ = "dataset_specs"

    id: Mapped[str] = id_pk()
    run_id: Mapped[str] = fk("runs.id")
    schema_artifact_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    constraints_artifact_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    schema_hash: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    seed: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    generation_mode: Mapped[DataMode] = mapped_column(StrEnumType(DataMode, 40), nullable=False)
    generator_version: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    created_at: Mapped[datetime] = created_at_col()


class Candidate(Base):
    """Candidate dataset metadata; fixture bytes are a restricted CAS reference."""

    __tablename__ = "candidates"
    __table_args__ = (sa.UniqueConstraint("dataset_spec_id", "candidate_hash"),)

    id: Mapped[str] = id_pk()
    dataset_spec_id: Mapped[str] = fk("dataset_specs.id", index=False)
    run_id: Mapped[str] = fk("runs.id")
    parent_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    candidate_hash: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    parent_hash: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)
    fixture_ref: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    origin: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    row_count: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    bytes: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    objective: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    constraint_state: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    oracle_state: Mapped[str | None] = mapped_column(sa.String(32), nullable=True)
    accepted: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)
    cache_hit: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = created_at_col()


class DatasetReportRecord(Base):
    """Latest FR-35 dataset report + metadata-only graph of a run."""

    __tablename__ = "dataset_reports"

    run_id: Mapped[str] = mapped_column(id_column_type(), sa.ForeignKey("runs.id"), primary_key=True)
    report: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    graph: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    updated_at: Mapped[datetime] = updated_at_col()


class OracleRun(Base):
    __tablename__ = "oracle_runs"
    __table_args__ = (sa.UniqueConstraint("run_id", "logical_key"),)

    id: Mapped[str] = id_pk()
    run_id: Mapped[str] = fk("runs.id", index=False)
    candidate_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    logical_key: Mapped[str] = mapped_column(sa.String(300), nullable=False)
    replay_idx: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    outcome: Mapped[OracleOutcome] = mapped_column(StrEnumType(OracleOutcome, 32), nullable=False)
    is_negative_control: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)
    signature: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    result: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    result_ref: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    duration_ms: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = created_at_col()


class UsageCounter(Base):
    """Atomic compare-and-reserve counters (NFR-07/NFR-14)."""

    __tablename__ = "usage_counters"

    run_id: Mapped[str] = mapped_column(id_column_type(), sa.ForeignKey("runs.id"), primary_key=True)
    metric: Mapped[str] = mapped_column(sa.String(32), primary_key=True)
    used: Mapped[float] = mapped_column(sa.Float, nullable=False, default=0)
    limit_value: Mapped[float | None] = mapped_column(sa.Float, nullable=True)
    updated_at: Mapped[datetime] = updated_at_col()


class StorePlanRecord(Base):
    """Per-store fixture plan of a run (§19.4 store_plans)."""

    __tablename__ = "store_plans"
    __table_args__ = (sa.UniqueConstraint("run_id", "store_id"),)

    id: Mapped[str] = id_pk()
    run_id: Mapped[str] = fk("runs.id", index=False)
    store_id: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    engine: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    payload_ref: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    format: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    created_at: Mapped[datetime] = created_at_col()


class DependencyPlanRecord(Base):
    """Dependency virtualization plan of a run (§19.4 dependency_plans)."""

    __tablename__ = "dependency_plans"
    __table_args__ = (sa.UniqueConstraint("run_id", "dependency_id"),)

    id: Mapped[str] = id_pk()
    run_id: Mapped[str] = fk("runs.id", index=False)
    dependency_id: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    created_at: Mapped[datetime] = created_at_col()
