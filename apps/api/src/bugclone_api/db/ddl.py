# SPDX-License-Identifier: Apache-2.0
"""Dialect-specific DDL that the ORM metadata cannot express (append-only audit triggers).

The same statements are executed by the initial Alembic migration and by ``Base.metadata.create_all``
(via an ``after_create`` listener), so both bootstrap paths produce identical databases.
"""

from __future__ import annotations

SQLITE_AUDIT_TRIGGERS: tuple[str, ...] = (
    "CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_update BEFORE UPDATE ON audit_events "
    "BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_audit_events_no_delete BEFORE DELETE ON audit_events "
    "BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END",
)

POSTGRES_AUDIT_TRIGGERS: tuple[str, ...] = (
    "CREATE OR REPLACE FUNCTION bugclone_audit_append_only() RETURNS trigger AS $$ "
    "BEGIN RAISE EXCEPTION 'audit_events is append-only'; END; $$ LANGUAGE plpgsql",
    "DROP TRIGGER IF EXISTS trg_audit_events_append_only ON audit_events",
    "CREATE TRIGGER trg_audit_events_append_only BEFORE UPDATE OR DELETE ON audit_events "
    "FOR EACH ROW EXECUTE FUNCTION bugclone_audit_append_only()",
)

SQLITE_AUDIT_TRIGGERS_DROP: tuple[str, ...] = (
    "DROP TRIGGER IF EXISTS trg_audit_events_no_update",
    "DROP TRIGGER IF EXISTS trg_audit_events_no_delete",
)

POSTGRES_AUDIT_TRIGGERS_DROP: tuple[str, ...] = (
    "DROP TRIGGER IF EXISTS trg_audit_events_append_only ON audit_events",
    "DROP FUNCTION IF EXISTS bugclone_audit_append_only()",
)


def audit_trigger_statements(dialect_name: str) -> tuple[str, ...]:
    if dialect_name == "sqlite":
        return SQLITE_AUDIT_TRIGGERS
    if dialect_name == "postgresql":
        return POSTGRES_AUDIT_TRIGGERS
    return ()


def audit_trigger_drop_statements(dialect_name: str) -> tuple[str, ...]:
    if dialect_name == "sqlite":
        return SQLITE_AUDIT_TRIGGERS_DROP
    if dialect_name == "postgresql":
        return POSTGRES_AUDIT_TRIGGERS_DROP
    return ()
