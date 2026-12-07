"""Discovery campaign model-call counter.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-20

* ``discovery_campaigns.llm_calls``: nullable integer, the model calls a campaign made
  (``CampaignOut.llm_calls``, contracts 0.11). NULL = not counted (the campaign never started).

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


def downgrade() -> None:
    with op.batch_alter_table("discovery_campaigns") as batch:
        batch.drop_column("llm_calls")
