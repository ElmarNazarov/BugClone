# SPDX-License-Identifier: Apache-2.0
"""Scoped activities (run-less activities share the receipts table) and coverage snapshot lists.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-20

* ``activities`` / ``activity_receipts``: new ``scope`` column (``run:<id>``, ``case:<id>``, ...);
  ``run_id`` becomes nullable; the idempotency unique constraints move from ``run_id`` to ``scope``.
  Existing rows get ``scope = 'run:' || run_id``.
* ``coverage_snapshots``: nullable JSON ``unvisited`` / ``unsupported`` / ``notes`` (the CoverageReport
  lists), so they no longer have to be encoded as a summary row.

Forward-only in production (NFR-21): ``downgrade`` exists for development databases and the upgrade
rehearsal; it removes run-less activities and receipts, which the 0002 schema cannot represent.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BACKFILL = {
    "activities": "UPDATE activities SET scope = 'run:' || run_id WHERE scope IS NULL",
    "activity_receipts": "UPDATE activity_receipts SET scope = 'run:' || run_id WHERE scope IS NULL",
}
_SCOPED_TABLES = (
    ("activities", "uq_activities_run_id_logical_key_attempt", "uq_activities_scope_logical_key_attempt", True),
    ("activity_receipts", "uq_activity_receipts_run_id_logical_key", "uq_activity_receipts_scope_logical_key", False),
)


def upgrade() -> None:
    for table, old_unique, new_unique, with_attempt in _SCOPED_TABLES:
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("scope", sa.String(length=100), nullable=True))
        op.execute(sa.text(_BACKFILL[table]))
        columns = ["scope", "logical_key", "attempt"] if with_attempt else ["scope", "logical_key"]
        with op.batch_alter_table(table) as batch:
            batch.alter_column("scope", existing_type=sa.String(length=100), nullable=False)
            batch.alter_column("run_id", existing_type=sa.String(length=36), nullable=True)
            batch.drop_constraint(old_unique, type_="unique")
            batch.create_unique_constraint(new_unique, columns)
    with op.batch_alter_table("coverage_snapshots") as batch:
        batch.add_column(sa.Column("unvisited", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("unsupported", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("notes", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("coverage_snapshots") as batch:
        batch.drop_column("notes")
        batch.drop_column("unsupported")
        batch.drop_column("unvisited")
    op.execute(sa.text("DELETE FROM activity_receipts WHERE run_id IS NULL"))
    op.execute(sa.text("DELETE FROM activities WHERE run_id IS NULL"))
    for table, old_unique, new_unique, with_attempt in reversed(_SCOPED_TABLES):
        columns = ["run_id", "logical_key", "attempt"] if with_attempt else ["run_id", "logical_key"]
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(new_unique, type_="unique")
            batch.create_unique_constraint(old_unique, columns)
            batch.alter_column("run_id", existing_type=sa.String(length=36), nullable=False)
            batch.drop_column("scope")
