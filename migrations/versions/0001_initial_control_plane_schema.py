# SPDX-License-Identifier: Apache-2.0
"""Initial control plane schema: Master §6.1 + §19.4 + §21.6 tables and append-only audit triggers.

Revision ID: 0001
Revises:
Create Date: 2026-12-20

Forward-only in production (NFR-21): ``downgrade`` exists for development databases; take a backup
before running it anywhere else.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Append-only audit log (FR-43): the database itself rejects UPDATE/DELETE on audit_events.
# Kept in sync with bugclone_api.db.ddl (used by metadata.create_all).
SQLITE_AUDIT_TRIGGERS = (
    "CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_update BEFORE UPDATE ON audit_events "
    "BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_delete BEFORE DELETE ON audit_events "
    "BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END",
)
POSTGRES_AUDIT_TRIGGERS = (
    "CREATE OR REPLACE FUNCTION bugclone_audit_append_only() RETURNS trigger AS $$ "
    "BEGIN RAISE EXCEPTION 'audit_events is append-only'; END; $$ LANGUAGE plpgsql",
    "DROP TRIGGER IF EXISTS trg_audit_events_append_only ON audit_events",
    "CREATE TRIGGER trg_audit_events_append_only BEFORE UPDATE OR DELETE ON audit_events "
    "FOR EACH ROW EXECUTE FUNCTION bugclone_audit_append_only()",
)
SQLITE_AUDIT_TRIGGERS_DROP = (
    "DROP TRIGGER IF EXISTS trg_audit_events_no_update",
    "DROP TRIGGER IF EXISTS trg_audit_events_no_delete",
)
POSTGRES_AUDIT_TRIGGERS_DROP = (
    "DROP TRIGGER IF EXISTS trg_audit_events_append_only ON audit_events",
    "DROP FUNCTION IF EXISTS bugclone_audit_append_only()",
)


def _execute_all(statements: Sequence[str]) -> None:
    for statement in statements:
        op.execute(statement)


def _create_audit_triggers() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        _execute_all(SQLITE_AUDIT_TRIGGERS)
    elif dialect == "postgresql":
        _execute_all(POSTGRES_AUDIT_TRIGGERS)


def _drop_audit_triggers() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "sqlite":
        _execute_all(SQLITE_AUDIT_TRIGGERS_DROP)
    elif dialect == "postgresql":
        _execute_all(POSTGRES_AUDIT_TRIGGERS_DROP)


def upgrade() -> None:
    op.create_table(
        "adapter_installations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("digest", sa.String(length=80), nullable=True),
        sa.Column("trusted", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("installed_by", sa.String(length=36), nullable=True),
        sa.Column("approval_id", sa.String(length=36), nullable=True),
        sa.Column("installed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_adapter_installations")),
        sa.UniqueConstraint("kind", "name", "version", name=op.f("uq_adapter_installations_kind_name_version")),
    )
    op.create_table(
        "audit_chain_heads",
        sa.Column("chain_id", sa.String(length=64), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("head_hash", sa.String(length=64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("chain_id", name=op.f("pk_audit_chain_heads")),
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("chain_id", sa.String(length=64), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=True),
        sa.Column("principal_id", sa.String(length=36), nullable=True),
        sa.Column("operation", sa.String(length=100), nullable=False),
        sa.Column("subject_ref", sa.String(length=200), nullable=True),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("metadata_sanitized", sa.JSON(), nullable=False),
        sa.Column("prev_hash", sa.String(length=64), nullable=False),
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_events")),
        sa.UniqueConstraint("chain_id", "seq", name=op.f("uq_audit_events_chain_id_seq")),
    )
    op.create_index("ix_audit_events_project_time", "audit_events", ["project_id", "occurred_at"], unique=False)

    op.create_table(
        "capability_profiles",
        sa.Column("component", sa.String(length=100), nullable=False),
        sa.Column("level", sa.String(length=16), nullable=False),
        sa.Column("detail", sa.String(length=1000), nullable=False),
        sa.Column("remediation", sa.String(length=1000), nullable=True),
        sa.Column("component_version", sa.String(length=64), nullable=True),
        sa.Column("reported_by", sa.String(length=200), nullable=True),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("component", name=op.f("pk_capability_profiles")),
    )
    op.create_table(
        "idempotency_records",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("scope_key", sa.String(length=64), nullable=False),
        sa.Column("idem_key", sa.String(length=200), nullable=False),
        sa.Column("method", sa.String(length=10), nullable=False),
        sa.Column("path", sa.String(length=500), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=True),
        sa.Column("response_headers", sa.JSON(), nullable=True),
        sa.Column("response_body", sa.LargeBinary(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_idempotency_records")),
        sa.UniqueConstraint("scope_key", "idem_key", name=op.f("uq_idempotency_records_scope_key_idem_key")),
    )
    op.create_index(op.f("ix_idempotency_records_expires_at"), "idempotency_records", ["expires_at"], unique=False)

    op.create_table(
        "outbox",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("aggregate_type", sa.String(length=32), nullable=False),
        sa.Column("aggregate_id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=True),
        sa.Column("dedup_key", sa.String(length=300), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claimed_by", sa.String(length=200), nullable=True),
        sa.Column("claim_token", sa.String(length=64), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=1000), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_outbox")),
        sa.UniqueConstraint("dedup_key", name=op.f("uq_outbox_dedup_key")),
    )
    op.create_index(op.f("ix_outbox_aggregate_id"), "outbox", ["aggregate_id"], unique=False)
    op.create_index("ix_outbox_pending", "outbox", ["status", "available_at"], unique=False)

    op.create_table(
        "principals",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("subject", sa.String(length=300), nullable=False),
        sa.Column("display_name", sa.String(length=200), nullable=False),
        sa.Column("system_roles", sa.JSON(), nullable=False),
        sa.Column("is_bootstrap_admin", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_principals")),
        sa.UniqueConstraint("subject", name=op.f("uq_principals_subject")),
    )
    op.create_table(
        "webhook_receipts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("delivery_id", sa.String(length=200), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=True),
        sa.Column("signature_valid", sa.Boolean(), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_receipts")),
        sa.UniqueConstraint("provider", "delivery_id", name=op.f("uq_webhook_receipts_provider_delivery_id")),
    )
    op.create_table(
        "worker_pools",
        sa.Column("id", sa.String(length=100), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("capacity", sa.Integer(), nullable=False),
        sa.Column("labels", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_worker_pools")),
    )
    op.create_table(
        "projects",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("slug", sa.String(length=63), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("profile", sa.String(length=32), nullable=False),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("policy", sa.JSON(), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["principals.id"], name=op.f("fk_projects_owner_id_principals")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_projects")),
        sa.UniqueConstraint("slug", name=op.f("uq_projects_slug")),
    )
    op.create_index(op.f("ix_projects_owner_id"), "projects", ["owner_id"], unique=False)

    op.create_table(
        "service_tokens",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("principal_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("token_digest", sa.String(length=64), nullable=False),
        sa.Column("token_prefix", sa.String(length=16), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("project_ids", sa.JSON(), nullable=False),
        sa.Column("is_bootstrap", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["principal_id"], ["principals.id"], name=op.f("fk_service_tokens_principal_id_principals")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_service_tokens")),
        sa.UniqueConstraint("token_digest", name=op.f("uq_service_tokens_token_digest")),
    )
    op.create_index(op.f("ix_service_tokens_principal_id"), "service_tokens", ["principal_id"], unique=False)

    op.create_table(
        "workers",
        sa.Column("id", sa.String(length=200), nullable=False),
        sa.Column("pool_id", sa.String(length=100), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("capabilities", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("active_sandboxes", sa.Integer(), nullable=False),
        sa.Column("heartbeat_interval_s", sa.Integer(), nullable=False),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["pool_id"], ["worker_pools.id"], name=op.f("fk_workers_pool_id_worker_pools")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workers")),
    )
    op.create_index(op.f("ix_workers_pool_id"), "workers", ["pool_id"], unique=False)

    op.create_table(
        "artifacts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("media_type", sa.String(length=200), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("storage_key", sa.String(length=500), nullable=False),
        sa.Column("store_artifact_id", sa.String(length=36), nullable=False),
        sa.Column("classification", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("uploader_id", sa.String(length=36), nullable=False),
        sa.Column("original_name", sa.String(length=255), nullable=True),
        sa.Column("scan", sa.JSON(), nullable=False),
        sa.Column("validation", sa.JSON(), nullable=False),
        sa.Column("reject_reason", sa.String(length=500), nullable=True),
        sa.Column("sanitized_artifact_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("retention_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name=op.f("fk_artifacts_project_id_projects")),
        sa.ForeignKeyConstraint(["uploader_id"], ["principals.id"], name=op.f("fk_artifacts_uploader_id_principals")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_artifacts")),
        sa.UniqueConstraint(
            "project_id", "sha256", "classification", name=op.f("uq_artifacts_project_id_sha256_classification")
        ),
    )
    op.create_index(op.f("ix_artifacts_project_id"), "artifacts", ["project_id"], unique=False)
    op.create_index(op.f("ix_artifacts_retention_at"), "artifacts", ["retention_at"], unique=False)
    op.create_index(op.f("ix_artifacts_status"), "artifacts", ["status"], unique=False)
    op.create_index(op.f("ix_artifacts_uploader_id"), "artifacts", ["uploader_id"], unique=False)

    op.create_table(
        "audit_exports",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("requested_by", sa.String(length=36), nullable=False),
        sa.Column("since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("artifact_id", sa.String(length=36), nullable=True),
        sa.Column("event_count", sa.Integer(), nullable=False),
        sa.Column("head_hash", sa.String(length=64), nullable=True),
        sa.Column("chain_verified", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name=op.f("fk_audit_exports_project_id_projects")),
        sa.ForeignKeyConstraint(
            ["requested_by"], ["principals.id"], name=op.f("fk_audit_exports_requested_by_principals")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_exports")),
    )
    op.create_index(op.f("ix_audit_exports_project_id"), "audit_exports", ["project_id"], unique=False)

    op.create_table(
        "campaign_schedules",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("cron", sa.String(length=100), nullable=False),
        sa.Column("spec", sa.JSON(), nullable=False),
        sa.Column("severity_threshold", sa.String(length=16), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("approval_id", sa.String(length=36), nullable=True),
        sa.Column("approval_status", sa.String(length=16), nullable=False),
        sa.Column("resource_limits", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["principals.id"], name=op.f("fk_campaign_schedules_owner_id_principals")
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name=op.f("fk_campaign_schedules_project_id_projects")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_campaign_schedules")),
    )
    op.create_index(op.f("ix_campaign_schedules_project_id"), "campaign_schedules", ["project_id"], unique=False)

    op.create_table(
        "device_profiles",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("profile_id", sa.String(length=100), nullable=False),
        sa.Column("platform", sa.String(length=16), nullable=False),
        sa.Column("spec", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name=op.f("fk_device_profiles_project_id_projects")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device_profiles")),
        sa.UniqueConstraint("project_id", "profile_id", name=op.f("uq_device_profiles_project_id_profile_id")),
    )
    op.create_table(
        "discovery_campaigns",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("immutable_revision", sa.String(length=200), nullable=False),
        sa.Column("spec", sa.JSON(), nullable=False),
        sa.Column("spec_hash", sa.String(length=80), nullable=False),
        sa.Column("spec_ref", sa.String(length=200), nullable=True),
        sa.Column("profile", sa.String(length=100), nullable=False),
        sa.Column("scope_ref", sa.String(length=200), nullable=True),
        sa.Column("policy_id", sa.String(length=100), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("budget", sa.JSON(), nullable=False),
        sa.Column("seed", sa.BigInteger(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("request_hash", sa.String(length=80), nullable=False),
        sa.Column("episodes_done", sa.Integer(), nullable=False),
        sa.Column("actions_done", sa.Integer(), nullable=False),
        sa.Column("stop_reason", sa.String(length=500), nullable=True),
        sa.Column("pending_approval_id", sa.String(length=36), nullable=True),
        sa.Column("followup_of", sa.String(length=36), nullable=True),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"], ["principals.id"], name=op.f("fk_discovery_campaigns_created_by_principals")
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name=op.f("fk_discovery_campaigns_project_id_projects")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_discovery_campaigns")),
        sa.UniqueConstraint(
            "project_id", "idempotency_key", name=op.f("uq_discovery_campaigns_project_id_idempotency_key")
        ),
    )
    op.create_index("ix_discovery_campaigns_status", "discovery_campaigns", ["project_id", "status"], unique=False)

    op.create_table(
        "invariant_specs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("invariant_id", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("spec", sa.JSON(), nullable=False),
        sa.Column("provenance", sa.String(length=32), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("review_status", sa.String(length=16), nullable=False),
        sa.Column("approval_id", sa.String(length=36), nullable=True),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("approved_by", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"], ["principals.id"], name=op.f("fk_invariant_specs_created_by_principals")
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name=op.f("fk_invariant_specs_project_id_projects")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invariant_specs")),
        sa.UniqueConstraint(
            "project_id", "invariant_id", "version", name=op.f("uq_invariant_specs_project_id_invariant_id_version")
        ),
    )
    op.create_table(
        "memberships",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("principal_id", sa.String(length=36), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("additional_scopes", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["principal_id"], ["principals.id"], name=op.f("fk_memberships_principal_id_principals")
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name=op.f("fk_memberships_project_id_projects")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memberships")),
        sa.UniqueConstraint("project_id", "principal_id", name=op.f("uq_memberships_project_id_principal_id")),
    )
    op.create_index(op.f("ix_memberships_principal_id"), "memberships", ["principal_id"], unique=False)
    op.create_index(op.f("ix_memberships_project_id"), "memberships", ["project_id"], unique=False)

    op.create_table(
        "project_integrations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("secret_ref", sa.String(length=300), nullable=True),
        sa.Column("webhook_secret_ref", sa.String(length=300), nullable=True),
        sa.Column("last_test_ok", sa.Boolean(), nullable=True),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("live_verified", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name=op.f("fk_project_integrations_project_id_projects")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_project_integrations")),
        sa.UniqueConstraint("project_id", "provider", name=op.f("uq_project_integrations_project_id_provider")),
    )
    op.create_table(
        "worker_leases",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("worker_id", sa.String(length=200), nullable=False),
        sa.Column("resource_type", sa.String(length=32), nullable=False),
        sa.Column("resource_id", sa.String(length=200), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["worker_id"], ["workers.id"], name=op.f("fk_worker_leases_worker_id_workers")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_worker_leases")),
    )
    op.create_index("ix_worker_leases_expiry", "worker_leases", ["released_at", "lease_until"], unique=False)
    op.create_index("ix_worker_leases_resource", "worker_leases", ["resource_type", "resource_id"], unique=False)
    op.create_index(op.f("ix_worker_leases_worker_id"), "worker_leases", ["worker_id"], unique=False)

    op.create_table(
        "campaign_approvals",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("campaign_id", sa.String(length=36), nullable=True),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("job_class", sa.String(length=64), nullable=False),
        sa.Column("owner_id", sa.String(length=36), nullable=False),
        sa.Column("approval_id", sa.String(length=36), nullable=True),
        sa.Column("audit_ref", sa.String(length=100), nullable=True),
        sa.Column("resource_limits", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["campaign_id"],
            ["discovery_campaigns.id"],
            name=op.f("fk_campaign_approvals_campaign_id_discovery_campaigns"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["principals.id"], name=op.f("fk_campaign_approvals_owner_id_principals")
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name=op.f("fk_campaign_approvals_project_id_projects")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_campaign_approvals")),
    )
    op.create_index(op.f("ix_campaign_approvals_campaign_id"), "campaign_approvals", ["campaign_id"], unique=False)
    op.create_index(op.f("ix_campaign_approvals_project_id"), "campaign_approvals", ["project_id"], unique=False)

    op.create_table(
        "coverage_snapshots",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("campaign_id", sa.String(length=36), nullable=False),
        sa.Column("revision", sa.String(length=200), nullable=False),
        sa.Column("profile", sa.String(length=100), nullable=False),
        sa.Column("metric_kind", sa.String(length=16), nullable=False),
        sa.Column("numerator", sa.Integer(), nullable=False),
        sa.Column("denominator", sa.Integer(), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("universe_version", sa.String(length=32), nullable=False),
        sa.Column("path_artifact_ref", sa.String(length=200), nullable=True),
        sa.Column("exclusions", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["campaign_id"],
            ["discovery_campaigns.id"],
            name=op.f("fk_coverage_snapshots_campaign_id_discovery_campaigns"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_coverage_snapshots")),
    )
    op.create_index(
        "ix_coverage_snapshots_campaign", "coverage_snapshots", ["campaign_id", "metric_kind"], unique=False
    )

    op.create_table(
        "discovery_episodes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("campaign_id", sa.String(length=36), nullable=False),
        sa.Column("episode_key", sa.String(length=200), nullable=False),
        sa.Column("actor_profile", sa.String(length=64), nullable=False),
        sa.Column("checkpoint_ref", sa.String(length=200), nullable=True),
        sa.Column("seed", sa.BigInteger(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("runtime_id", sa.String(length=200), nullable=True),
        sa.Column("action_count", sa.Integer(), nullable=False),
        sa.Column("scope_status", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["campaign_id"],
            ["discovery_campaigns.id"],
            name=op.f("fk_discovery_episodes_campaign_id_discovery_campaigns"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_discovery_episodes")),
        sa.UniqueConstraint(
            "campaign_id", "episode_key", "attempt", name=op.f("uq_discovery_episodes_campaign_id_episode_key_attempt")
        ),
    )
    op.create_table(
        "discovery_findings",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("campaign_id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("fingerprint", sa.String(length=80), nullable=False),
        sa.Column("grouping_key", sa.String(length=80), nullable=False),
        sa.Column("invariant_ref", sa.String(length=64), nullable=True),
        sa.Column("invariant_version", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("expected", sa.Text(), nullable=False),
        sa.Column("actual", sa.Text(), nullable=False),
        sa.Column("occurrence_count", sa.Integer(), nullable=False),
        sa.Column("first_evidence_ref", sa.String(length=200), nullable=True),
        sa.Column("last_evidence_ref", sa.String(length=200), nullable=True),
        sa.Column("severity", sa.String(length=16), nullable=True),
        sa.Column("confidence", sa.String(length=16), nullable=False),
        sa.Column("case_id", sa.String(length=36), nullable=True),
        sa.Column("capsule_id", sa.String(length=36), nullable=True),
        sa.Column("duplicate_of", sa.String(length=36), nullable=True),
        sa.Column("spec", sa.JSON(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["campaign_id"],
            ["discovery_campaigns.id"],
            name=op.f("fk_discovery_findings_campaign_id_discovery_campaigns"),
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name=op.f("fk_discovery_findings_project_id_projects")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_discovery_findings")),
        sa.UniqueConstraint("campaign_id", "fingerprint", name=op.f("uq_discovery_findings_campaign_id_fingerprint")),
    )
    op.create_index(
        "ix_discovery_findings_grouping", "discovery_findings", ["project_id", "grouping_key"], unique=False
    )

    op.create_table(
        "discovery_states",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("campaign_id", sa.String(length=36), nullable=False),
        sa.Column("state_hash", sa.String(length=80), nullable=False),
        sa.Column("role", sa.String(length=64), nullable=True),
        sa.Column("route", sa.String(length=300), nullable=True),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("visits", sa.Integer(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["campaign_id"],
            ["discovery_campaigns.id"],
            name=op.f("fk_discovery_states_campaign_id_discovery_campaigns"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_discovery_states")),
        sa.UniqueConstraint("campaign_id", "state_hash", name=op.f("uq_discovery_states_campaign_id_state_hash")),
    )
    op.create_table(
        "discovery_transitions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("campaign_id", sa.String(length=36), nullable=False),
        sa.Column("from_state", sa.String(length=80), nullable=False),
        sa.Column("to_state", sa.String(length=80), nullable=False),
        sa.Column("role", sa.String(length=64), nullable=True),
        sa.Column("action_kind", sa.String(length=16), nullable=False),
        sa.Column("action_handle", sa.String(length=200), nullable=False),
        sa.Column("actor_id", sa.String(length=64), nullable=False),
        sa.Column("coverage_key", sa.String(length=200), nullable=True),
        sa.Column("observed", sa.Boolean(), nullable=False),
        sa.Column("before_ref", sa.String(length=200), nullable=True),
        sa.Column("after_ref", sa.String(length=200), nullable=True),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["campaign_id"],
            ["discovery_campaigns.id"],
            name=op.f("fk_discovery_transitions_campaign_id_discovery_campaigns"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_discovery_transitions")),
        sa.UniqueConstraint(
            "campaign_id", "from_state", "to_state", "action_handle", "actor_id", name="uq_discovery_transitions_edge"
        ),
    )
    op.create_table(
        "sources",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("repo_uri_redacted", sa.String(length=500), nullable=True),
        sa.Column("commit_sha", sa.String(length=64), nullable=True),
        sa.Column("ref_name", sa.String(length=200), nullable=True),
        sa.Column("subdir", sa.String(length=300), nullable=True),
        sa.Column("snapshot_artifact_id", sa.String(length=36), nullable=True),
        sa.Column("snapshot_sha256", sa.String(length=64), nullable=True),
        sa.Column("adapter_id", sa.String(length=100), nullable=True),
        sa.Column("license_note", sa.String(length=500), nullable=True),
        sa.Column("file_count", sa.Integer(), nullable=True),
        sa.Column("skipped_entries", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["principals.id"], name=op.f("fk_sources_created_by_principals")),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name=op.f("fk_sources_project_id_projects")),
        sa.ForeignKeyConstraint(
            ["snapshot_artifact_id"], ["artifacts.id"], name=op.f("fk_sources_snapshot_artifact_id_artifacts")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sources")),
    )
    op.create_index(op.f("ix_sources_created_by"), "sources", ["created_by"], unique=False)
    op.create_index(op.f("ix_sources_project_id"), "sources", ["project_id"], unique=False)
    op.create_index(op.f("ix_sources_snapshot_artifact_id"), "sources", ["snapshot_artifact_id"], unique=False)

    op.create_table(
        "cases",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("description_sanitized", sa.Text(), nullable=True),
        sa.Column("redaction_count", sa.Integer(), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("expected", sa.JSON(), nullable=True),
        sa.Column("observed", sa.JSON(), nullable=True),
        sa.Column("source_id", sa.String(length=36), nullable=True),
        sa.Column("run_profile", sa.String(length=32), nullable=False),
        sa.Column("data_mode", sa.String(length=40), nullable=False),
        sa.Column("budgets", sa.JSON(), nullable=False),
        sa.Column("external_provider_allowed", sa.Boolean(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=True),
        sa.Column("request_hash", sa.String(length=80), nullable=True),
        sa.Column("latest_run_id", sa.String(length=36), nullable=True),
        sa.Column("latest_verdict", sa.String(length=32), nullable=True),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["principals.id"], name=op.f("fk_cases_created_by_principals")),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name=op.f("fk_cases_project_id_projects")),
        sa.ForeignKeyConstraint(["source_id"], ["sources.id"], name=op.f("fk_cases_source_id_sources")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cases")),
        sa.UniqueConstraint("project_id", "idempotency_key", name=op.f("uq_cases_project_id_idempotency_key")),
    )
    op.create_index(op.f("ix_cases_created_by"), "cases", ["created_by"], unique=False)
    op.create_index("ix_cases_project_state_created", "cases", ["project_id", "state", "created_at"], unique=False)
    op.create_index(op.f("ix_cases_source_id"), "cases", ["source_id"], unique=False)

    op.create_table(
        "discovery_actions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("campaign_id", sa.String(length=36), nullable=False),
        sa.Column("episode_id", sa.String(length=36), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("action", sa.JSON(), nullable=False),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["campaign_id"],
            ["discovery_campaigns.id"],
            name=op.f("fk_discovery_actions_campaign_id_discovery_campaigns"),
        ),
        sa.ForeignKeyConstraint(
            ["episode_id"], ["discovery_episodes.id"], name=op.f("fk_discovery_actions_episode_id_discovery_episodes")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_discovery_actions")),
        sa.UniqueConstraint("episode_id", "seq", name=op.f("uq_discovery_actions_episode_id_seq")),
    )
    op.create_index(op.f("ix_discovery_actions_campaign_id"), "discovery_actions", ["campaign_id"], unique=False)

    op.create_table(
        "finding_occurrences",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("finding_id", sa.String(length=36), nullable=False),
        sa.Column("episode_id", sa.String(length=36), nullable=True),
        sa.Column("evidence_ref", sa.String(length=200), nullable=True),
        sa.Column("context", sa.JSON(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["finding_id"], ["discovery_findings.id"], name=op.f("fk_finding_occurrences_finding_id_discovery_findings")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_finding_occurrences")),
    )
    op.create_index(op.f("ix_finding_occurrences_finding_id"), "finding_occurrences", ["finding_id"], unique=False)

    op.create_table(
        "analyses",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("case_id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("verdict_hint", sa.String(length=32), nullable=False),
        sa.Column("missing_inputs", sa.JSON(), nullable=False),
        sa.Column("code_refs", sa.JSON(), nullable=False),
        sa.Column("warnings", sa.JSON(), nullable=False),
        sa.Column("plan_id", sa.String(length=36), nullable=True),
        sa.Column("requested_by", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], name=op.f("fk_analyses_case_id_cases")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_analyses")),
    )
    op.create_index(op.f("ix_analyses_case_id"), "analyses", ["case_id"], unique=False)

    op.create_table(
        "approvals",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("case_id", sa.String(length=36), nullable=True),
        sa.Column("run_id", sa.String(length=36), nullable=True),
        sa.Column("approval_type", sa.String(length=40), nullable=False),
        sa.Column("scope", sa.JSON(), nullable=False),
        sa.Column("scope_hash", sa.String(length=80), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("single_use", sa.Boolean(), nullable=False),
        sa.Column("requested_by", sa.String(length=36), nullable=False),
        sa.Column("approved_by", sa.String(length=36), nullable=True),
        sa.Column("reason", sa.String(length=1000), nullable=False),
        sa.Column("comment", sa.String(length=2000), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], name=op.f("fk_approvals_case_id_cases")),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name=op.f("fk_approvals_project_id_projects")),
        sa.ForeignKeyConstraint(["requested_by"], ["principals.id"], name=op.f("fk_approvals_requested_by_principals")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_approvals")),
    )
    op.create_index(op.f("ix_approvals_case_id"), "approvals", ["case_id"], unique=False)
    op.create_index("ix_approvals_lookup", "approvals", ["project_id", "approval_type", "status"], unique=False)
    op.create_index(op.f("ix_approvals_run_id"), "approvals", ["run_id"], unique=False)
    op.create_index(op.f("ix_approvals_scope_hash"), "approvals", ["scope_hash"], unique=False)

    op.create_table(
        "case_artifacts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("case_id", sa.String(length=36), nullable=False),
        sa.Column("artifact_id", sa.String(length=36), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("locator", sa.JSON(), nullable=True),
        sa.Column("attached_by", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["artifact_id"], ["artifacts.id"], name=op.f("fk_case_artifacts_artifact_id_artifacts")
        ),
        sa.ForeignKeyConstraint(
            ["attached_by"], ["principals.id"], name=op.f("fk_case_artifacts_attached_by_principals")
        ),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], name=op.f("fk_case_artifacts_case_id_cases")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_case_artifacts")),
        sa.UniqueConstraint("case_id", "artifact_id", "role", name=op.f("uq_case_artifacts_case_id_artifact_id_role")),
    )
    op.create_index(op.f("ix_case_artifacts_artifact_id"), "case_artifacts", ["artifact_id"], unique=False)
    op.create_index(op.f("ix_case_artifacts_case_id"), "case_artifacts", ["case_id"], unique=False)

    op.create_table(
        "experiments",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("case_id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("spec", sa.JSON(), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("request_hash", sa.String(length=80), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], name=op.f("fk_experiments_case_id_cases")),
        sa.ForeignKeyConstraint(["created_by"], ["principals.id"], name=op.f("fk_experiments_created_by_principals")),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name=op.f("fk_experiments_project_id_projects")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_experiments")),
        sa.UniqueConstraint("project_id", "idempotency_key", name=op.f("uq_experiments_project_id_idempotency_key")),
    )
    op.create_index(op.f("ix_experiments_case_id"), "experiments", ["case_id"], unique=False)

    op.create_table(
        "hypotheses",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("case_id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=True),
        sa.Column("statement", sa.Text(), nullable=False),
        sa.Column("evidence_refs", sa.JSON(), nullable=False),
        sa.Column("predicted_signal", sa.Text(), nullable=False),
        sa.Column("test_plan_ref", sa.String(length=100), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], name=op.f("fk_hypotheses_case_id_cases")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_hypotheses")),
    )
    op.create_index(op.f("ix_hypotheses_case_id"), "hypotheses", ["case_id"], unique=False)

    op.create_table(
        "observations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("case_id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=True),
        sa.Column("source_artifact_id", sa.String(length=36), nullable=True),
        sa.Column("locator", sa.JSON(), nullable=True),
        sa.Column("fact_kind", sa.String(length=16), nullable=False),
        sa.Column("text_sanitized", sa.Text(), nullable=False),
        sa.Column("confidence_class", sa.String(length=16), nullable=False),
        sa.Column("extractor", sa.String(length=100), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], name=op.f("fk_observations_case_id_cases")),
        sa.ForeignKeyConstraint(
            ["source_artifact_id"], ["artifacts.id"], name=op.f("fk_observations_source_artifact_id_artifacts")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_observations")),
    )
    op.create_index(op.f("ix_observations_case_id"), "observations", ["case_id"], unique=False)

    op.create_table(
        "run_specs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("case_id", sa.String(length=36), nullable=False),
        sa.Column("source_id", sa.String(length=36), nullable=True),
        sa.Column("plan_id", sa.String(length=36), nullable=True),
        sa.Column("app_spec_artifact_id", sa.String(length=36), nullable=True),
        sa.Column("oracle_spec_artifact_id", sa.String(length=36), nullable=True),
        sa.Column("policy_artifact_id", sa.String(length=36), nullable=True),
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("spec_hash", sa.String(length=80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], name=op.f("fk_run_specs_case_id_cases")),
        sa.ForeignKeyConstraint(["source_id"], ["sources.id"], name=op.f("fk_run_specs_source_id_sources")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_run_specs")),
    )
    op.create_index(op.f("ix_run_specs_case_id"), "run_specs", ["case_id"], unique=False)

    op.create_table(
        "test_plans",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("case_id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("plan_key", sa.String(length=200), nullable=False),
        sa.Column("plan", sa.JSON(), nullable=False),
        sa.Column("spec_hash", sa.String(length=80), nullable=False),
        sa.Column("app_spec_hash", sa.String(length=80), nullable=True),
        sa.Column("planner", sa.String(length=32), nullable=False),
        sa.Column("approval_id", sa.String(length=36), nullable=True),
        sa.Column("created_by", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], name=op.f("fk_test_plans_case_id_cases")),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name=op.f("fk_test_plans_project_id_projects")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_test_plans")),
        sa.UniqueConstraint("case_id", "plan_key", name=op.f("uq_test_plans_case_id_plan_key")),
    )
    op.create_index(op.f("ix_test_plans_case_id"), "test_plans", ["case_id"], unique=False)
    op.create_index(op.f("ix_test_plans_project_id"), "test_plans", ["project_id"], unique=False)

    op.create_table(
        "experiment_attempts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("experiment_id", sa.String(length=36), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=True),
        sa.Column("seed", sa.BigInteger(), nullable=True),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("evidence_refs", sa.JSON(), nullable=False),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["experiment_id"], ["experiments.id"], name=op.f("fk_experiment_attempts_experiment_id_experiments")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_experiment_attempts")),
        sa.UniqueConstraint("experiment_id", "attempt", name=op.f("uq_experiment_attempts_experiment_id_attempt")),
    )
    op.create_table(
        "runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("case_id", sa.String(length=36), nullable=False),
        sa.Column("run_spec_id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("profile", sa.String(length=32), nullable=False),
        sa.Column("data_mode", sa.String(length=40), nullable=False),
        sa.Column("workflow_id", sa.String(length=100), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("verdict", sa.String(length=32), nullable=True),
        sa.Column("root_cause", sa.String(length=32), nullable=False),
        sa.Column("fix_verdict", sa.String(length=32), nullable=False),
        sa.Column("export_gate", sa.String(length=16), nullable=False),
        sa.Column("parent_run_id", sa.String(length=36), nullable=True),
        sa.Column("capsule_id", sa.String(length=36), nullable=True),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("request_hash", sa.String(length=80), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("progress_stage", sa.String(length=32), nullable=True),
        sa.Column("progress_done", sa.Integer(), nullable=False),
        sa.Column("progress_total", sa.Integer(), nullable=True),
        sa.Column("progress_message", sa.String(length=500), nullable=True),
        sa.Column("waiting_reason", sa.String(length=500), nullable=True),
        sa.Column("pending_approval_id", sa.String(length=36), nullable=True),
        sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("event_seq", sa.Integer(), nullable=False),
        sa.Column("lease_owner", sa.String(length=200), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claim_token", sa.String(length=64), nullable=True),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verification", sa.JSON(), nullable=True),
        sa.Column("report", sa.JSON(), nullable=True),
        sa.Column("reference_signature", sa.JSON(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], name=op.f("fk_runs_case_id_cases")),
        sa.ForeignKeyConstraint(["created_by"], ["principals.id"], name=op.f("fk_runs_created_by_principals")),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name=op.f("fk_runs_project_id_projects")),
        sa.ForeignKeyConstraint(["run_spec_id"], ["run_specs.id"], name=op.f("fk_runs_run_spec_id_run_specs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_runs")),
        sa.UniqueConstraint("project_id", "idempotency_key", name=op.f("uq_runs_project_id_idempotency_key")),
        sa.UniqueConstraint("workflow_id", name=op.f("uq_runs_workflow_id")),
    )
    op.create_index("ix_runs_case_created", "runs", ["case_id", "created_at"], unique=False)
    op.create_index("ix_runs_claim", "runs", ["status", "lease_until", "available_at"], unique=False)
    op.create_index(op.f("ix_runs_project_id"), "runs", ["project_id"], unique=False)
    op.create_index(op.f("ix_runs_run_spec_id"), "runs", ["run_spec_id"], unique=False)

    op.create_table(
        "activities",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("logical_key", sa.String(length=300), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("worker_id", sa.String(length=200), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("receipt_artifact_id", sa.String(length=36), nullable=True),
        sa.Column("error", sa.String(length=1000), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_activities_run_id_runs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_activities")),
        sa.UniqueConstraint("run_id", "logical_key", "attempt", name=op.f("uq_activities_run_id_logical_key_attempt")),
    )
    op.create_index("ix_activities_reaper", "activities", ["state", "lease_until"], unique=False)
    op.create_index(op.f("ix_activities_run_id"), "activities", ["run_id"], unique=False)

    op.create_table(
        "capsules",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("case_id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("variant", sa.String(length=32), nullable=False),
        sa.Column("include_source", sa.Boolean(), nullable=False),
        sa.Column("manifest_hash", sa.String(length=80), nullable=True),
        sa.Column("manifest", sa.JSON(), nullable=True),
        sa.Column("capsule_artifact_id", sa.String(length=36), nullable=True),
        sa.Column("verification_state", sa.String(length=16), nullable=False),
        sa.Column("export_gate", sa.String(length=16), nullable=False),
        sa.Column("pending_approval_id", sa.String(length=36), nullable=True),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("request_hash", sa.String(length=80), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], name=op.f("fk_capsules_case_id_cases")),
        sa.ForeignKeyConstraint(["created_by"], ["principals.id"], name=op.f("fk_capsules_created_by_principals")),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name=op.f("fk_capsules_project_id_projects")),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_capsules_run_id_runs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_capsules")),
        sa.UniqueConstraint("project_id", "idempotency_key", name=op.f("uq_capsules_project_id_idempotency_key")),
    )
    op.create_index(op.f("ix_capsules_case_id"), "capsules", ["case_id"], unique=False)
    op.create_index(op.f("ix_capsules_run_id"), "capsules", ["run_id"], unique=False)

    op.create_table(
        "dataset_reports",
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("report", sa.JSON(), nullable=False),
        sa.Column("graph", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_dataset_reports_run_id_runs")),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_dataset_reports")),
    )
    op.create_table(
        "dataset_specs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("schema_artifact_id", sa.String(length=36), nullable=True),
        sa.Column("constraints_artifact_id", sa.String(length=36), nullable=True),
        sa.Column("schema_hash", sa.String(length=80), nullable=False),
        sa.Column("seed", sa.BigInteger(), nullable=False),
        sa.Column("generation_mode", sa.String(length=40), nullable=False),
        sa.Column("generator_version", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_dataset_specs_run_id_runs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dataset_specs")),
    )
    op.create_index(op.f("ix_dataset_specs_run_id"), "dataset_specs", ["run_id"], unique=False)

    op.create_table(
        "dependency_plans",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("dependency_id", sa.String(length=100), nullable=False),
        sa.Column("spec", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_dependency_plans_run_id_runs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dependency_plans")),
        sa.UniqueConstraint("run_id", "dependency_id", name=op.f("uq_dependency_plans_run_id_dependency_id")),
    )
    op.create_table(
        "fix_proposals",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("case_id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("diff_artifact_id", sa.String(length=36), nullable=True),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("evidence_refs", sa.JSON(), nullable=False),
        sa.Column("requires_approval_for_pr", sa.Boolean(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], name=op.f("fk_fix_proposals_case_id_cases")),
        sa.ForeignKeyConstraint(["created_by"], ["principals.id"], name=op.f("fk_fix_proposals_created_by_principals")),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], name=op.f("fk_fix_proposals_project_id_projects")),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_fix_proposals_run_id_runs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_fix_proposals")),
        sa.UniqueConstraint("project_id", "idempotency_key", name=op.f("uq_fix_proposals_project_id_idempotency_key")),
    )
    op.create_index(op.f("ix_fix_proposals_case_id"), "fix_proposals", ["case_id"], unique=False)

    op.create_table(
        "oracle_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("candidate_id", sa.String(length=36), nullable=True),
        sa.Column("logical_key", sa.String(length=300), nullable=False),
        sa.Column("replay_idx", sa.Integer(), nullable=False),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("is_negative_control", sa.Boolean(), nullable=False),
        sa.Column("signature", sa.JSON(), nullable=True),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("result_ref", sa.String(length=200), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_oracle_runs_run_id_runs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_oracle_runs")),
        sa.UniqueConstraint("run_id", "logical_key", name=op.f("uq_oracle_runs_run_id_logical_key")),
    )
    op.create_table(
        "run_events",
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("seq", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("event_type", sa.String(length=32), nullable=False),
        sa.Column("stage", sa.String(length=32), nullable=True),
        sa.Column("state", sa.String(length=32), nullable=True),
        sa.Column("payload_sanitized", sa.JSON(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_run_events_run_id_runs")),
        sa.PrimaryKeyConstraint("run_id", "seq", name=op.f("pk_run_events")),
    )
    op.create_table(
        "sandboxes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("executor_id", sa.String(length=200), nullable=False),
        sa.Column("runtime_handle", sa.String(length=200), nullable=False),
        sa.Column("network_handle", sa.String(length=200), nullable=True),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("cleanup_state", sa.String(length=16), nullable=False),
        sa.Column("cleanup_errors", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_sandboxes_run_id_runs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sandboxes")),
    )
    op.create_index("ix_sandboxes_cleanup", "sandboxes", ["cleanup_state", "expires_at"], unique=False)
    op.create_index(op.f("ix_sandboxes_run_id"), "sandboxes", ["run_id"], unique=False)

    op.create_table(
        "store_plans",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("store_id", sa.String(length=100), nullable=False),
        sa.Column("engine", sa.String(length=32), nullable=False),
        sa.Column("payload_ref", sa.String(length=200), nullable=False),
        sa.Column("format", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_store_plans_run_id_runs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_store_plans")),
        sa.UniqueConstraint("run_id", "store_id", name=op.f("uq_store_plans_run_id_store_id")),
    )
    op.create_table(
        "usage_counters",
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("metric", sa.String(length=32), nullable=False),
        sa.Column("used", sa.Float(), nullable=False),
        sa.Column("limit_value", sa.Float(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_usage_counters_run_id_runs")),
        sa.PrimaryKeyConstraint("run_id", "metric", name=op.f("pk_usage_counters")),
    )
    op.create_table(
        "activity_receipts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("activity_id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("logical_key", sa.String(length=300), nullable=False),
        sa.Column("receipt", sa.JSON(), nullable=False),
        sa.Column("receipt_hash", sa.String(length=80), nullable=False),
        sa.Column("receipt_artifact_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["activity_id"], ["activities.id"], name=op.f("fk_activity_receipts_activity_id_activities")
        ),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_activity_receipts_run_id_runs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_activity_receipts")),
        sa.UniqueConstraint("run_id", "logical_key", name=op.f("uq_activity_receipts_run_id_logical_key")),
    )
    op.create_index(op.f("ix_activity_receipts_activity_id"), "activity_receipts", ["activity_id"], unique=False)

    op.create_table(
        "candidates",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("dataset_spec_id", sa.String(length=36), nullable=False),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("parent_id", sa.String(length=36), nullable=True),
        sa.Column("candidate_hash", sa.String(length=80), nullable=False),
        sa.Column("parent_hash", sa.String(length=80), nullable=True),
        sa.Column("fixture_ref", sa.String(length=200), nullable=True),
        sa.Column("origin", sa.String(length=32), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("objective", sa.Float(), nullable=True),
        sa.Column("constraint_state", sa.String(length=16), nullable=False),
        sa.Column("oracle_state", sa.String(length=32), nullable=True),
        sa.Column("accepted", sa.Boolean(), nullable=False),
        sa.Column("cache_hit", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["dataset_spec_id"], ["dataset_specs.id"], name=op.f("fk_candidates_dataset_spec_id_dataset_specs")
        ),
        sa.ForeignKeyConstraint(["run_id"], ["runs.id"], name=op.f("fk_candidates_run_id_runs")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_candidates")),
        sa.UniqueConstraint(
            "dataset_spec_id", "candidate_hash", name=op.f("uq_candidates_dataset_spec_id_candidate_hash")
        ),
    )
    op.create_index(op.f("ix_candidates_run_id"), "candidates", ["run_id"], unique=False)
    _create_audit_triggers()


def downgrade() -> None:
    _drop_audit_triggers()
    op.drop_index(op.f("ix_candidates_run_id"), table_name="candidates")

    op.drop_table("candidates")
    op.drop_index(op.f("ix_activity_receipts_activity_id"), table_name="activity_receipts")

    op.drop_table("activity_receipts")
    op.drop_table("usage_counters")
    op.drop_table("store_plans")
    op.drop_index(op.f("ix_sandboxes_run_id"), table_name="sandboxes")
    op.drop_index("ix_sandboxes_cleanup", table_name="sandboxes")

    op.drop_table("sandboxes")
    op.drop_table("run_events")
    op.drop_table("oracle_runs")
    op.drop_index(op.f("ix_fix_proposals_case_id"), table_name="fix_proposals")

    op.drop_table("fix_proposals")
    op.drop_table("dependency_plans")
    op.drop_index(op.f("ix_dataset_specs_run_id"), table_name="dataset_specs")

    op.drop_table("dataset_specs")
    op.drop_table("dataset_reports")
    op.drop_index(op.f("ix_capsules_run_id"), table_name="capsules")
    op.drop_index(op.f("ix_capsules_case_id"), table_name="capsules")

    op.drop_table("capsules")
    op.drop_index(op.f("ix_activities_run_id"), table_name="activities")
    op.drop_index("ix_activities_reaper", table_name="activities")

    op.drop_table("activities")
    op.drop_index(op.f("ix_runs_run_spec_id"), table_name="runs")
    op.drop_index(op.f("ix_runs_project_id"), table_name="runs")
    op.drop_index("ix_runs_claim", table_name="runs")
    op.drop_index("ix_runs_case_created", table_name="runs")

    op.drop_table("runs")
    op.drop_table("experiment_attempts")
    op.drop_index(op.f("ix_test_plans_project_id"), table_name="test_plans")
    op.drop_index(op.f("ix_test_plans_case_id"), table_name="test_plans")

    op.drop_table("test_plans")
    op.drop_index(op.f("ix_run_specs_case_id"), table_name="run_specs")

    op.drop_table("run_specs")
    op.drop_index(op.f("ix_observations_case_id"), table_name="observations")

    op.drop_table("observations")
    op.drop_index(op.f("ix_hypotheses_case_id"), table_name="hypotheses")

    op.drop_table("hypotheses")
    op.drop_index(op.f("ix_experiments_case_id"), table_name="experiments")

    op.drop_table("experiments")
    op.drop_index(op.f("ix_case_artifacts_case_id"), table_name="case_artifacts")
    op.drop_index(op.f("ix_case_artifacts_artifact_id"), table_name="case_artifacts")

    op.drop_table("case_artifacts")
    op.drop_index(op.f("ix_approvals_scope_hash"), table_name="approvals")
    op.drop_index(op.f("ix_approvals_run_id"), table_name="approvals")
    op.drop_index("ix_approvals_lookup", table_name="approvals")
    op.drop_index(op.f("ix_approvals_case_id"), table_name="approvals")

    op.drop_table("approvals")
    op.drop_index(op.f("ix_analyses_case_id"), table_name="analyses")

    op.drop_table("analyses")
    op.drop_index(op.f("ix_finding_occurrences_finding_id"), table_name="finding_occurrences")

    op.drop_table("finding_occurrences")
    op.drop_index(op.f("ix_discovery_actions_campaign_id"), table_name="discovery_actions")

    op.drop_table("discovery_actions")
    op.drop_index(op.f("ix_cases_source_id"), table_name="cases")
    op.drop_index("ix_cases_project_state_created", table_name="cases")
    op.drop_index(op.f("ix_cases_created_by"), table_name="cases")

    op.drop_table("cases")
    op.drop_index(op.f("ix_sources_snapshot_artifact_id"), table_name="sources")
    op.drop_index(op.f("ix_sources_project_id"), table_name="sources")
    op.drop_index(op.f("ix_sources_created_by"), table_name="sources")

    op.drop_table("sources")
    op.drop_table("discovery_transitions")
    op.drop_table("discovery_states")
    op.drop_index("ix_discovery_findings_grouping", table_name="discovery_findings")

    op.drop_table("discovery_findings")
    op.drop_table("discovery_episodes")
    op.drop_index("ix_coverage_snapshots_campaign", table_name="coverage_snapshots")

    op.drop_table("coverage_snapshots")
    op.drop_index(op.f("ix_campaign_approvals_project_id"), table_name="campaign_approvals")
    op.drop_index(op.f("ix_campaign_approvals_campaign_id"), table_name="campaign_approvals")

    op.drop_table("campaign_approvals")
    op.drop_index(op.f("ix_worker_leases_worker_id"), table_name="worker_leases")
    op.drop_index("ix_worker_leases_resource", table_name="worker_leases")
    op.drop_index("ix_worker_leases_expiry", table_name="worker_leases")

    op.drop_table("worker_leases")
    op.drop_table("project_integrations")
    op.drop_index(op.f("ix_memberships_project_id"), table_name="memberships")
    op.drop_index(op.f("ix_memberships_principal_id"), table_name="memberships")

    op.drop_table("memberships")
    op.drop_table("invariant_specs")
    op.drop_index("ix_discovery_campaigns_status", table_name="discovery_campaigns")

    op.drop_table("discovery_campaigns")
    op.drop_table("device_profiles")
    op.drop_index(op.f("ix_campaign_schedules_project_id"), table_name="campaign_schedules")

    op.drop_table("campaign_schedules")
    op.drop_index(op.f("ix_audit_exports_project_id"), table_name="audit_exports")

    op.drop_table("audit_exports")
    op.drop_index(op.f("ix_artifacts_uploader_id"), table_name="artifacts")
    op.drop_index(op.f("ix_artifacts_status"), table_name="artifacts")
    op.drop_index(op.f("ix_artifacts_retention_at"), table_name="artifacts")
    op.drop_index(op.f("ix_artifacts_project_id"), table_name="artifacts")

    op.drop_table("artifacts")
    op.drop_index(op.f("ix_workers_pool_id"), table_name="workers")

    op.drop_table("workers")
    op.drop_index(op.f("ix_service_tokens_principal_id"), table_name="service_tokens")

    op.drop_table("service_tokens")
    op.drop_index(op.f("ix_projects_owner_id"), table_name="projects")

    op.drop_table("projects")
    op.drop_table("worker_pools")
    op.drop_table("webhook_receipts")
    op.drop_table("principals")
    op.drop_index("ix_outbox_pending", table_name="outbox")
    op.drop_index(op.f("ix_outbox_aggregate_id"), table_name="outbox")

    op.drop_table("outbox")
    op.drop_index(op.f("ix_idempotency_records_expires_at"), table_name="idempotency_records")

    op.drop_table("idempotency_records")
    op.drop_table("capability_profiles")
    op.drop_index("ix_audit_events_project_time", table_name="audit_events")

    op.drop_table("audit_events")
    op.drop_table("audit_chain_heads")
    op.drop_table("adapter_installations")
