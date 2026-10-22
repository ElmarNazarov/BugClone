# 0003. Local durable executor by default, Temporal optional

* **Status:** accepted
* **Date:** 2026-12-20
* **Decision level:** D1
* **Requirements:** FR-39, NFR-03, NFR-12, NFR-15, NFR-17, T-19, T-28, G-06

## Context

Reproduce, replay and verify-fix runs are long, multi-step and must survive process crashes, database
outages and worker loss without duplicating results (FR-39, NFR-12, NFR-17). Temporal provides these
properties, but the single-user mode must not require extra services (G-06), and the `temporalio`
Python package loads a Rust native bridge that Windows Application Control blocks on the reference
host (ADR 0010).

## Decision

* The **default** workflow backend is a **local durable executor** in `workers/orchestrator`: runs and
  an outbox row are written in one transaction by the API; the worker claims outbox entries, executes
  activities with idempotent logical keys and persists activity receipts in the metadata database.
  A reconciler links exactly one workflow per logical run (T-28).
* **Temporal is optional** (`BUGCLONE_WORKFLOW_BACKEND=temporal`, `BUGCLONE_TEMPORAL_ADDRESS`). The
  same activities are registered with a Temporal worker (`python -m bugclone_orchestrator
  temporal-worker`), which runs **only inside Linux containers** (team compose overlay, Helm).
* `temporalio` is imported lazily, only by the Temporal worker entry point.
* The team compose overlay ships `temporalio/auto-setup` (pinned) with its own PostgreSQL for small
  teams; production operators may point the worker at a managed Temporal cluster.

## Alternatives considered

| Option | Why not chosen |
|---|---|
| Temporal mandatory | Extra services for single users; native bridge blocked on the reference host. |
| Celery/RQ | Not durable workflows; resumption semantics would still need to be built. |
| In-memory asyncio tasks | Lose state on crash; violates NFR-12 and NFR-17. |

## Consequences

* Two executors must be kept behaviourally equivalent; activity code is shared and tested once, and
  workflow-level tests run against both where Docker is available.
* Local mode works with SQLite or PostgreSQL metadata only.

## Verification

Reliability tests (`tests/reliability`, marker `reliability`) for crash-after-acceptance (T-19),
outbox gap (T-28) and idempotent start (T-20).
