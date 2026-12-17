---
feature: 008-durable-workflow
---

# Implementation plan: Durable reproduce workflow, run lifecycle and recovery

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`workers/orchestrator` provides a local executor (SQLite/PostgreSQL-backed activity log) and a Temporal worker with the same activity set; `apps/api` writes runs and the outbox.

## Contracts

`RunStatus`, `RunEvent` (SSE), `ActivityReceipt`, problem types for idempotency conflicts.

## Data model

runs, run_events (sequence), outbox, activity_receipts, budgets.

## Security and privacy

Workflow inputs contain references, not raw data; approvals are re-validated before privileged activities.

## Failure handling

Retries with backoff for transient errors; non-retryable typed errors end the run; budget exhaustion is a terminal state with a partial report.

## Test strategy

Reliability tests killing processes and databases (Docker), SSE reconnect tests, idempotency tests.

Test selectors (traceability): `apps/api/tests`, `apps/cli/tests`, `packages/sdk-python/tests`, `workers/runner-launcher/tests`, `adapters/apps/tests`, `workers/orchestrator/tests`, `packages/domain/tests`, `benchmarks/runner/tests`, `packages/sdk-typescript/tests`, `tests/contract`, `adapters/llm/tests`, `packages/analysis/tests`, `packages/artifact-store/tests`, `packages/engine-rs`, `packages/engine-bridge/tests`, `adapters/datastores/tests`, `packages/privacy/tests`, `tests/e2e`, `apps/web`, `apps/capture-extension`, `packages/sdk-typescript`, `adapters/integrations/tests`, `mcp/server/tests`, `packages/capsule/tests`, `packages/adapter-sdk/tests`, `workers/media-worker/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
