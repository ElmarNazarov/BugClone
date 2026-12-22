# SPDX-License-Identifier: Apache-2.0
"""Workers/pools/leases, integrations, webhooks, experiments, fix proposals, adapters, capabilities,
device profiles (§12.4, §19.4)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from bugclone_api.db.base import Base, created_at_col, fk, id_pk, updated_at_col, version_col
from bugclone_api.db.types import JSONType, StrEnumType, UTCDateTime, id_column_type
from bugclone_domain.enums import ApprovalType, RunStatus, SupportLevel


class WorkerPool(Base):
    __tablename__ = "worker_pools"

    id: Mapped[str] = mapped_column(sa.String(100), primary_key=True)
    kind: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    capacity: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=2)
    labels: Mapped[dict[str, str]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()


class Worker(Base):
    __tablename__ = "workers"

    id: Mapped[str] = mapped_column(sa.String(200), primary_key=True)
    pool_id: Mapped[str] = mapped_column(sa.String(100), sa.ForeignKey("worker_pools.id"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    capabilities: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    state: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    reason: Mapped[str | None] = mapped_column(sa.String(500), nullable=True)
    active_sandboxes: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    heartbeat_interval_s: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=15)
    last_heartbeat_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    registered_at: Mapped[datetime] = created_at_col()
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}


class WorkerLease(Base):
    """Lease of a resource (run, sandbox, campaign episode) by a worker; expiry drives the reaper."""

    __tablename__ = "worker_leases"
    __table_args__ = (
        sa.Index("ix_worker_leases_resource", "resource_type", "resource_id"),
        sa.Index("ix_worker_leases_expiry", "released_at", "lease_until"),
    )

    id: Mapped[str] = id_pk()
    worker_id: Mapped[str] = mapped_column(sa.String(200), sa.ForeignKey("workers.id"), nullable=False, index=True)
    resource_type: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    resource_id: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    lease_until: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    created_at: Mapped[datetime] = created_at_col()
    released_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class RateLimitBucket(Base):
    """A token bucket of the shared rate limiter (``BUGCLONE_RATE_LIMIT_BACKEND=database``).

    ``key`` is a SHA-256 digest of the bucket kind and the principal id or client address (never the raw
    value); ``updated`` is the database clock in epoch seconds. PostgreSQL creates the table ``UNLOGGED``
    (migration 0005): the buckets are transient and need no WAL; a crash only refills them."""

    __tablename__ = "rate_limit_buckets"

    key: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    tokens: Mapped[float] = mapped_column(sa.Float, nullable=False)
    updated: Mapped[float] = mapped_column(sa.Float, nullable=False)
    allowed: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)


class ProjectIntegration(Base):
    """Integration configuration; only secret *references* are stored (never secret values)."""

    __tablename__ = "project_integrations"
    __table_args__ = (sa.UniqueConstraint("project_id", "provider"),)

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id", index=False)
    provider: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    enabled: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=True)
    settings: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    secret_ref: Mapped[str | None] = mapped_column(sa.String(300), nullable=True)
    webhook_secret_ref: Mapped[str | None] = mapped_column(sa.String(300), nullable=True)
    last_test_ok: Mapped[bool | None] = mapped_column(sa.Boolean, nullable=True)
    last_tested_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    live_verified: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}


class WebhookReceipt(Base):
    __tablename__ = "webhook_receipts"
    __table_args__ = (sa.UniqueConstraint("provider", "delivery_id"),)

    id: Mapped[str] = id_pk()
    provider: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    delivery_id: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    project_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    signature_valid: Mapped[bool] = mapped_column(sa.Boolean, nullable=False)
    payload_sha256: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    status: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    received_at: Mapped[datetime] = created_at_col()


class IntegrationPublication(Base):
    """One approval-gated outbound publish (issue comment, check run, chat message, draft pull request).

    Holds the sanitized ``PublishPreview`` the human approved (by ``spec_hash``) and, after delivery, the
    provider receipt. Doubles as the project-bound ``PublishReceiptStore`` of ``bugclone_integrations``.
    """

    __tablename__ = "integration_publications"
    __table_args__ = (
        sa.UniqueConstraint("project_id", "destination", "idempotency_key"),
        sa.Index("ix_integration_publications_marker", "project_id", "destination", "marker"),
    )

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id", index=False)
    case_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    run_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    subject_ref: Mapped[str | None] = mapped_column(sa.String(100), nullable=True, index=True)
    provider: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    kind: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    destination: Mapped[str] = mapped_column(sa.String(300), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    marker: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    spec_hash: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    approval_type: Mapped[ApprovalType] = mapped_column(StrEnumType(ApprovalType, 32), nullable=False)
    approval_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True, index=True)
    status: Mapped[str] = mapped_column(sa.String(24), nullable=False)
    preview: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    receipt: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    error: Mapped[str | None] = mapped_column(sa.String(500), nullable=True)
    attempts: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    created_by: Mapped[str] = fk("principals.id", index=False)
    created_at: Mapped[datetime] = created_at_col()
    updated_at: Mapped[datetime] = updated_at_col()
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}


class Experiment(Base):
    __tablename__ = "experiments"
    __table_args__ = (sa.UniqueConstraint("project_id", "idempotency_key"),)

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id", index=False)
    case_id: Mapped[str] = fk("cases.id")
    kind: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    status: Mapped[RunStatus] = mapped_column(StrEnumType(RunStatus, 32), nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    request_hash: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    created_by: Mapped[str] = fk("principals.id", index=False)
    created_at: Mapped[datetime] = created_at_col()
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}


class ExperimentAttempt(Base):
    __tablename__ = "experiment_attempts"
    __table_args__ = (sa.UniqueConstraint("experiment_id", "attempt"),)

    id: Mapped[str] = id_pk()
    experiment_id: Mapped[str] = fk("experiments.id", index=False)
    attempt: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    run_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    seed: Mapped[int | None] = mapped_column(sa.BigInteger, nullable=True)
    outcome: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    duration_ms: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    evidence_refs: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    parameters: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = created_at_col()


class FixProposal(Base):
    """Review-only patch proposals (FP-17); write-back to Git requires a separate approved action."""

    __tablename__ = "fix_proposals"
    __table_args__ = (sa.UniqueConstraint("project_id", "idempotency_key"),)

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id", index=False)
    case_id: Mapped[str] = fk("cases.id")
    run_id: Mapped[str] = fk("runs.id", index=False)
    status: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    diff_artifact_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    rationale: Mapped[str] = mapped_column(sa.Text, nullable=False, default="")
    evidence_refs: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    requires_approval_for_pr: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=True)
    idempotency_key: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    request_hash: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)
    parameters: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_by: Mapped[str] = fk("principals.id", index=False)
    created_at: Mapped[datetime] = created_at_col()


class AdapterInstallation(Base):
    __tablename__ = "adapter_installations"
    __table_args__ = (sa.UniqueConstraint("kind", "name", "version"),)

    id: Mapped[str] = id_pk()
    kind: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    name: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    version: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    digest: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)
    trusted: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    installed_by: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    approval_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    installed_at: Mapped[datetime] = created_at_col()


class CapabilityProfile(Base):
    """Last known capability/preflight report per component (``bugclone doctor``, GET /capabilities)."""

    __tablename__ = "capability_profiles"

    component: Mapped[str] = mapped_column(sa.String(100), primary_key=True)
    level: Mapped[SupportLevel] = mapped_column(StrEnumType(SupportLevel, 16), nullable=False)
    detail: Mapped[str] = mapped_column(sa.String(1000), nullable=False, default="")
    remediation: Mapped[str | None] = mapped_column(sa.String(1000), nullable=True)
    component_version: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
    reported_by: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    checked_at: Mapped[datetime] = updated_at_col()


class DeviceProfileRecord(Base):
    __tablename__ = "device_profiles"
    __table_args__ = (sa.UniqueConstraint("project_id", "profile_id"),)

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id", index=False)
    profile_id: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    platform: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    created_at: Mapped[datetime] = created_at_col()
