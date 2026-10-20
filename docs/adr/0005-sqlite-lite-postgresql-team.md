# 0005. SQLite for lite mode, PostgreSQL for team mode

* **Status:** accepted
* **Date:** 2026-12-20
* **Decision level:** D1
* **Requirements:** G-06, FR-39, NFR-19, NFR-21, FP-26

## Context

Single users need a zero-service installation; teams need concurrent access, backups and
point-in-time recovery (NFR-19). The metadata model is shared by both. On the reference Windows host
`psycopg[binary]` and SQLAlchemy 2.1 Cython extensions are blocked by Application Control.

## Decision

* SQLAlchemy 2.0 async (`sqlalchemy>=2.0.36,<2.1`) with Alembic migrations in `migrations/`.
* **Lite**: `sqlite+aiosqlite:///{BUGCLONE_HOME}/bugclone.db` (default of `BUGCLONE_DATABASE_URL`).
* **Team / compose**: PostgreSQL 16 through **asyncpg**
  (`postgresql+asyncpg://…@metadata-db:5432/bugclone`). psycopg is allowed inside Linux images only.
* Schema features are restricted to the common subset; PostgreSQL-only features (e.g. `SKIP LOCKED`
  for outbox claims) have tested SQLite fallbacks with single-writer semantics.
* The datastore under test (the user's PostgreSQL inside the sandbox) is unrelated to the metadata
  database.

## Alternatives considered

| Option | Why not chosen |
|---|---|
| PostgreSQL everywhere | Forces a service for single users. |
| SQLite everywhere | No concurrent writers, no operational backup tooling for teams. |

## Consequences

* Migrations run on both engines in CI; the PostgreSQL suite is Docker-marked.
* Backups: `pg_dump`/PITR in team mode (operator guide), file copy of the SQLite database in lite mode
  while the stack is stopped.

## Verification

Migration tests on SQLite (unit) and PostgreSQL (integration), backup/restore drill (NFR-19, FT-22).
