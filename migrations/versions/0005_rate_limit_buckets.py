# SPDX-License-Identifier: Apache-2.0
"""Shared rate-limit buckets for several API worker processes or replicas (FP-27, TH-15).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-22

* ``rate_limit_buckets``: one row per token bucket of ``BUGCLONE_RATE_LIMIT_BACKEND=database``
  (``bugclone_api.ratelimit.DatabaseRequestLimits``). The key is a SHA-256 digest, never a client address
  or a principal id. On PostgreSQL the table is ``UNLOGGED``: buckets are transient, so they skip the WAL;
  after a crash the table is empty and every bucket starts full.

Forward-only in production (NFR-21); ``downgrade`` drops the table.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    prefixes = ["UNLOGGED"] if op.get_bind().dialect.name == "postgresql" else []
    op.create_table(
        "rate_limit_buckets",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("tokens", sa.Float(), nullable=False),
        sa.Column("updated", sa.Float(), nullable=False),
        sa.Column("allowed", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_rate_limit_buckets")),
        prefixes=prefixes,
    )


def downgrade() -> None:
    op.drop_table("rate_limit_buckets")
