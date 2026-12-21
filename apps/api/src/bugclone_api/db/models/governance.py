# SPDX-License-Identifier: Apache-2.0
"""Approvals, capsules, append-only hash-chained audit log, audit exports and the transactional outbox."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from bugclone_api.db.base import Base, created_at_col, fk, id_pk, updated_at_col, version_col
from bugclone_api.db.types import JSONType, StrEnumType, UTCDateTime, id_column_type
from bugclone_domain.enums import (
    ApprovalStatus,
    ApprovalType,
    CapsuleVariant,
    CapsuleVerificationState,
    ExportGate,
)


class Approval(Base):
    """Typed approval bound to the exact scope hash (TH-11). Single-use types are consumed atomically."""

    __tablename__ = "approvals"
    __table_args__ = (sa.Index("ix_approvals_lookup", "project_id", "approval_type", "status"),)

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id", index=False)
    case_id: Mapped[str | None] = fk("cases.id", nullable=True)
    run_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True, index=True)
    approval_type: Mapped[ApprovalType] = mapped_column(StrEnumType(ApprovalType, 40), nullable=False)
    scope: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    scope_hash: Mapped[str] = mapped_column(sa.String(80), nullable=False, index=True)
    status: Mapped[ApprovalStatus] = mapped_column(StrEnumType(ApprovalStatus, 16), nullable=False)
    single_use: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)
    requested_by: Mapped[str] = fk("principals.id", index=False)
    approved_by: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    reason: Mapped[str] = mapped_column(sa.String(1000), nullable=False, default="")
    comment: Mapped[str | None] = mapped_column(sa.String(2000), nullable=True)
    created_at: Mapped[datetime] = created_at_col()
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}


class Capsule(Base):
    __tablename__ = "capsules"
    __table_args__ = (sa.UniqueConstraint("project_id", "idempotency_key"),)

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id", index=False)
    case_id: Mapped[str] = fk("cases.id")
    run_id: Mapped[str] = fk("runs.id")
    variant: Mapped[CapsuleVariant] = mapped_column(StrEnumType(CapsuleVariant, 32), nullable=False)
    include_source: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)
    manifest_hash: Mapped[str | None] = mapped_column(sa.String(80), nullable=True)
    manifest: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    capsule_artifact_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    verification_state: Mapped[CapsuleVerificationState] = mapped_column(
        StrEnumType(CapsuleVerificationState, 16), nullable=False
    )
    export_gate: Mapped[ExportGate] = mapped_column(StrEnumType(ExportGate, 16), nullable=False)
    pending_approval_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    request_hash: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    created_by: Mapped[str] = fk("principals.id", index=False)
    created_at: Mapped[datetime] = created_at_col()
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}


class AuditChainHead(Base):
    """Current head (sequence + hash) of each audit hash chain (one chain per project + ``global``)."""

    __tablename__ = "audit_chain_heads"

    chain_id: Mapped[str] = mapped_column(sa.String(64), primary_key=True)
    seq: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    head_hash: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    updated_at: Mapped[datetime] = updated_at_col()


class AuditEvent(Base):
    """Append-only, hash-chained audit event. UPDATE/DELETE are rejected by DB triggers."""

    __tablename__ = "audit_events"
    __table_args__ = (
        sa.UniqueConstraint("chain_id", "seq"),
        sa.Index("ix_audit_events_project_time", "project_id", "occurred_at"),
    )

    id: Mapped[str] = id_pk()
    chain_id: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    seq: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    project_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    principal_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    operation: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    subject_ref: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    outcome: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    request_id: Mapped[str | None] = mapped_column(sa.String(128), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    metadata_sanitized: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    prev_hash: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    hash: Mapped[str] = mapped_column(sa.String(64), nullable=False)


class AuditExport(Base):
    __tablename__ = "audit_exports"

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id")
    requested_by: Mapped[str] = fk("principals.id", index=False)
    since: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    until: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    status: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    artifact_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    event_count: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    head_hash: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
    chain_verified: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = created_at_col()


class OutboxMessage(Base):
    """Transactional outbox; written in the same transaction as the aggregate change (§5.6, T-28)."""

    __tablename__ = "outbox"
    __table_args__ = (sa.Index("ix_outbox_pending", "status", "available_at"),)

    id: Mapped[str] = id_pk()
    event_type: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    aggregate_type: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    aggregate_id: Mapped[str] = mapped_column(id_column_type(), nullable=False, index=True)
    project_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    dedup_key: Mapped[str] = mapped_column(sa.String(300), nullable=False, unique=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    attempts: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=10)
    available_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    claimed_by: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    claim_token: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_error: Mapped[str | None] = mapped_column(sa.String(1000), nullable=True)
    created_at: Mapped[datetime] = created_at_col()
    processed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
