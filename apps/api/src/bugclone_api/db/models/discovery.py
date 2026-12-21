# SPDX-License-Identifier: Apache-2.0
"""Autonomous discovery metadata (§21.6). Sanitized summaries only, never raw DOM/PII; large data in CAS."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from bugclone_api.db.base import Base, created_at_col, fk, id_pk, updated_at_col, version_col
from bugclone_api.db.types import JSONType, StrEnumType, UTCDateTime, id_column_type
from bugclone_domain.enums import (
    ApprovalStatus,
    CampaignStatus,
    FindingStatus,
    InvariantProvenance,
    InvariantReviewStatus,
)


class DiscoveryCampaign(Base):
    __tablename__ = "discovery_campaigns"
    __table_args__ = (
        sa.UniqueConstraint("project_id", "idempotency_key"),
        sa.Index("ix_discovery_campaigns_status", "project_id", "status"),
    )

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id", index=False)
    immutable_revision: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    spec_hash: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    spec_ref: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    profile: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    scope_ref: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    policy_id: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    status: Mapped[CampaignStatus] = mapped_column(StrEnumType(CampaignStatus, 32), nullable=False)
    budget: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    seed: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    request_hash: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    episodes_done: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    actions_done: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    stop_reason: Mapped[str | None] = mapped_column(sa.String(500), nullable=True)
    pending_approval_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    followup_of: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    # Model calls the campaign made (migration 0004); NULL until a worker began counting.
    llm_calls: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    created_by: Mapped[str] = fk("principals.id", index=False)
    created_at: Mapped[datetime] = created_at_col()
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}


class DiscoveryEpisode(Base):
    __tablename__ = "discovery_episodes"
    __table_args__ = (sa.UniqueConstraint("campaign_id", "episode_key", "attempt"),)

    id: Mapped[str] = id_pk()
    campaign_id: Mapped[str] = fk("discovery_campaigns.id", index=False)
    episode_key: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    actor_profile: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    checkpoint_ref: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    seed: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    attempt: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=1)
    runtime_id: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    action_count: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    scope_status: Mapped[str] = mapped_column(sa.String(32), nullable=False, default="in_scope")
    status: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    created_at: Mapped[datetime] = created_at_col()
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class DiscoveryAction(Base):
    """Executed typed ActionSpec within an episode (sanitized; typed inputs are references)."""

    __tablename__ = "discovery_actions"
    __table_args__ = (sa.UniqueConstraint("episode_id", "seq"),)

    id: Mapped[str] = id_pk()
    campaign_id: Mapped[str] = fk("discovery_campaigns.id")
    episode_id: Mapped[str] = fk("discovery_episodes.id", index=False)
    seq: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    action: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    outcome: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    created_at: Mapped[datetime] = created_at_col()


class DiscoveryState(Base):
    __tablename__ = "discovery_states"
    __table_args__ = (sa.UniqueConstraint("campaign_id", "state_hash"),)

    id: Mapped[str] = id_pk()
    campaign_id: Mapped[str] = fk("discovery_campaigns.id", index=False)
    state_hash: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    role: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
    route: Mapped[str | None] = mapped_column(sa.String(300), nullable=True)
    summary: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    visits: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=1)
    first_seen_at: Mapped[datetime] = created_at_col()


class DiscoveryTransition(Base):
    __tablename__ = "discovery_transitions"
    __table_args__ = (
        sa.UniqueConstraint(
            "campaign_id", "from_state", "to_state", "action_handle", "actor_id", name="uq_discovery_transitions_edge"
        ),
    )

    id: Mapped[str] = id_pk()
    campaign_id: Mapped[str] = fk("discovery_campaigns.id", index=False)
    from_state: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    to_state: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    role: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
    action_kind: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    action_handle: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    actor_id: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    coverage_key: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    observed: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=True)
    before_ref: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    after_ref: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    count: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = created_at_col()


class InvariantSpecRecord(Base):
    __tablename__ = "invariant_specs"
    __table_args__ = (sa.UniqueConstraint("project_id", "invariant_id", "version"),)

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id", index=False)
    invariant_id: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    version: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    provenance: Mapped[InvariantProvenance] = mapped_column(StrEnumType(InvariantProvenance, 32), nullable=False)
    scope: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    review_status: Mapped[InvariantReviewStatus] = mapped_column(StrEnumType(InvariantReviewStatus, 16), nullable=False)
    approval_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    created_by: Mapped[str] = fk("principals.id", index=False)
    approved_by: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    created_at: Mapped[datetime] = created_at_col()


class DiscoveryFinding(Base):
    """Finding grouped by fingerprint per campaign; ``grouping_key`` is the §21.6 candidate grouping key
    (project, revision, oracle/invariant version, normalized signature, profile) -- not proof of root cause."""

    __tablename__ = "discovery_findings"
    __table_args__ = (
        sa.UniqueConstraint("campaign_id", "fingerprint"),
        sa.Index("ix_discovery_findings_grouping", "project_id", "grouping_key"),
    )

    id: Mapped[str] = id_pk()
    campaign_id: Mapped[str] = fk("discovery_campaigns.id", index=False)
    project_id: Mapped[str] = fk("projects.id", index=False)
    fingerprint: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    grouping_key: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    invariant_ref: Mapped[str | None] = mapped_column(sa.String(64), nullable=True)
    invariant_version: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    status: Mapped[FindingStatus] = mapped_column(StrEnumType(FindingStatus, 32), nullable=False)
    expected: Mapped[str] = mapped_column(sa.Text, nullable=False)
    actual: Mapped[str] = mapped_column(sa.Text, nullable=False)
    occurrence_count: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=1)
    first_evidence_ref: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    last_evidence_ref: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    severity: Mapped[str | None] = mapped_column(sa.String(16), nullable=True)
    confidence: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    case_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    capsule_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    duplicate_of: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    first_seen_at: Mapped[datetime] = created_at_col()
    last_seen_at: Mapped[datetime] = updated_at_col()
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}


class FindingOccurrence(Base):
    """Every occurrence context of a finding is preserved (manual split/merge stays possible)."""

    __tablename__ = "finding_occurrences"

    id: Mapped[str] = id_pk()
    finding_id: Mapped[str] = fk("discovery_findings.id")
    episode_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    evidence_ref: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    context: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    occurred_at: Mapped[datetime] = created_at_col()


class CoverageSnapshot(Base):
    __tablename__ = "coverage_snapshots"
    __table_args__ = (sa.Index("ix_coverage_snapshots_campaign", "campaign_id", "metric_kind"),)

    id: Mapped[str] = id_pk()
    campaign_id: Mapped[str] = fk("discovery_campaigns.id", index=False)
    revision: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    profile: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    metric_kind: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    numerator: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    denominator: Mapped[int | None] = mapped_column(sa.Integer, nullable=True)
    source: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    universe_version: Mapped[str] = mapped_column(sa.String(32), nullable=False)
    path_artifact_ref: Mapped[str | None] = mapped_column(sa.String(200), nullable=True)
    exclusions: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    # CoverageReport lists of the snapshot (migration 0003); NULL on rows written before them.
    unvisited: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    unsupported: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    notes: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    created_at: Mapped[datetime] = created_at_col()


class CampaignApproval(Base):
    __tablename__ = "campaign_approvals"

    id: Mapped[str] = id_pk()
    campaign_id: Mapped[str | None] = fk("discovery_campaigns.id", nullable=True)
    project_id: Mapped[str] = fk("projects.id")
    job_class: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    owner_id: Mapped[str] = fk("principals.id", index=False)
    approval_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    audit_ref: Mapped[str | None] = mapped_column(sa.String(100), nullable=True)
    resource_limits: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    created_at: Mapped[datetime] = created_at_col()


class CampaignSchedule(Base):
    __tablename__ = "campaign_schedules"

    id: Mapped[str] = id_pk()
    project_id: Mapped[str] = fk("projects.id")
    cron: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    severity_threshold: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    enabled: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=True)
    owner_id: Mapped[str] = fk("principals.id", index=False)
    approval_id: Mapped[str | None] = mapped_column(id_column_type(), nullable=True)
    approval_status: Mapped[ApprovalStatus] = mapped_column(StrEnumType(ApprovalStatus, 16), nullable=False)
    resource_limits: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = created_at_col()
    version: Mapped[int] = version_col()

    __mapper_args__ = {"version_id_col": version}
