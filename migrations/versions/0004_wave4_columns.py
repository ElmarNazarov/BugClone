# SPDX-License-Identifier: Apache-2.0
"""Wave 4 (contracts 0.11): campaign model-call counter, typed evidence conflicts, visual timelines.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-20

* ``discovery_campaigns.llm_calls``: nullable integer, the model calls a campaign made
  (``CampaignOut.llm_calls``). NULL = not counted (the campaign never started).
* ``analyses.conflicts``: nullable JSON list of ``EvidenceConflict`` dumps (``AnalysisOut.conflicts``,
  FT-06). NULL = recorded before this revision; readers then decode the ``CONFLICT`` observations.
* ``visual_timelines``: one row per case with the FP-09 visual laboratory timeline document, its build
  status and the fingerprint of the visual evidence it was built from.

Forward-only in production (NFR-21): ``downgrade`` exists for development databases and the upgrade
rehearsal; it drops the counter.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("discovery_campaigns") as batch:
        batch.add_column(sa.Column("llm_calls", sa.Integer(), nullable=True))
    with op.batch_alter_table("analyses") as batch:
        batch.add_column(sa.Column("conflicts", sa.JSON(), nullable=True))
    op.create_table(
        "visual_timelines",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("case_id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("evidence_key", sa.String(length=80), nullable=True),
        sa.Column("timeline", sa.JSON(), nullable=True),
        sa.Column("timeline_artifact_id", sa.String(length=36), nullable=True),
        sa.Column("reason", sa.String(length=1000), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("requests", sa.JSON(), nullable=False),
        sa.Column("requested_by", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["case_id"], ["cases.id"], name=op.f("fk_visual_timelines_case_id_cases")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_visual_timelines")),
        sa.UniqueConstraint("case_id", name=op.f("uq_visual_timelines_case_id")),
    )


def downgrade() -> None:
    op.drop_table("visual_timelines")
    with op.batch_alter_table("analyses") as batch:
        batch.drop_column("conflicts")
    with op.batch_alter_table("discovery_campaigns") as batch:
        batch.drop_column("llm_calls")
