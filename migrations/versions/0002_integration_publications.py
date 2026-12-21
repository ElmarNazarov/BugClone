# SPDX-License-Identifier: Apache-2.0
"""Integration publications (approval-gated outbound publishing) and fix-proposal request tracking.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-20

* ``integration_publications``: sanitized publish previews bound to an approval by ``spec_hash`` and the
  provider receipts of delivered publishes (the API's ``PublishReceiptStore``).
* ``fix_proposals``: ``request_hash`` / ``parameters`` (idempotency conflict detection, worker input) and
  ``finished_at``.

Forward-only in production (NFR-21): ``downgrade`` exists for development databases.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "integration_publications",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("case_id", sa.String(length=36), nullable=True),
        sa.Column("run_id", sa.String(length=36), nullable=True),
        sa.Column("subject_ref", sa.String(length=100), nullable=True),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("destination", sa.String(length=300), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("marker", sa.String(length=64), nullable=False),
        sa.Column("spec_hash", sa.String(length=80), nullable=False),
        sa.Column("approval_type", sa.String(length=32), nullable=False),
        sa.Column("approval_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("preview", sa.JSON(), nullable=False),
        sa.Column("receipt", sa.JSON(), nullable=True),
        sa.Column("error", sa.String(length=500), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"], ["principals.id"], name=op.f("fk_integration_publications_created_by_principals")
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], name=op.f("fk_integration_publications_project_id_projects")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_integration_publications")),
        sa.UniqueConstraint(
            "project_id",
            "destination",
            "idempotency_key",
            name=op.f("uq_integration_publications_project_id_destination_idempotency_key"),
        ),
    )
    op.create_index(
        "ix_integration_publications_marker",
        "integration_publications",
        ["project_id", "destination", "marker"],
        unique=False,
    )
    op.create_index(
        op.f("ix_integration_publications_approval_id"), "integration_publications", ["approval_id"], unique=False
    )
    op.create_index(
        op.f("ix_integration_publications_subject_ref"), "integration_publications", ["subject_ref"], unique=False
    )
    with op.batch_alter_table("fix_proposals") as batch:
        batch.add_column(sa.Column("request_hash", sa.String(length=80), nullable=True))
        batch.add_column(sa.Column("parameters", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("fix_proposals") as batch:
        batch.drop_column("finished_at")
        batch.drop_column("parameters")
        batch.drop_column("request_hash")
    op.drop_index(op.f("ix_integration_publications_subject_ref"), table_name="integration_publications")
    op.drop_index(op.f("ix_integration_publications_approval_id"), table_name="integration_publications")
    op.drop_index("ix_integration_publications_marker", table_name="integration_publications")
    op.drop_table("integration_publications")
