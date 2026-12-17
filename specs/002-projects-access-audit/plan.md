---
feature: 002-projects-access-audit
---

# Implementation plan: Projects, roles, cases, sources, interface parity and audit

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`apps/api` (FastAPI) owns authentication middleware, the authorization service, project/case/source routers and the audit writer; persistence via SQLAlchemy 2 async with SQLite (lite) or PostgreSQL (team). `apps/cli` and `packages/sdk-python` are clients of the REST API; `migrations/` holds Alembic revisions.

## Contracts

REST resources under `/api/v1`: `/projects`, `/projects/{id}/members`, `/projects/{id}/sources`, `/projects/{id}/cases`, `/projects/{id}/audit`, `/tokens`, with cursor pagination, the `ErrorEnvelope` error model and `Idempotency-Key`; DTOs exported to `schemas/api/`.

## Data model

projects, memberships, cases, sources (repo identity, commit, digest), tokens (hashed, scope, expires_at, revoked_at), audit_events (actor, action, object, outcome, digests only), deletion_receipts.

## Security and privacy

Object lookups are always scoped by project; unknown and forbidden objects are indistinguishable. Tokens are stored as hashes and never logged. TLS is mandatory for remote binds; OIDC validates issuer, audience and JWKS.

## Failure handling

401 for missing/expired/revoked tokens, 404 for inaccessible resources (never revealing cross-project existence), 403 `APPROVAL_REQUIRED` for pending approvals, 409 for idempotency conflicts, 422 for validation; deletion failures leave a resumable deletion job and a partial receipt.

## Test strategy

API unit tests with an in-memory SQLite database, PostgreSQL integration tests (Docker), security tests for cross-project access through every channel, CLI/SDK parity tests against a live test server.

Test selectors (traceability): `apps/api/tests`, `apps/cli/tests`, `packages/sdk-python/tests`, `mcp/server/tests`, `apps/web`, `apps/capture-extension`, `packages/sdk-typescript`, `workers/runner-launcher/tests`, `adapters/apps/tests`, `workers/orchestrator/tests`, `packages/artifact-store/tests`, `packages/domain/tests`, `workers/media-worker/tests`, `packages/privacy/tests`, `packages/analysis/tests`, `tests/contract`, `benchmarks/runner/tests`, `packages/sdk-typescript/tests`, `packages/capsule/tests`, `packages/oracle/tests`, `packages/browser-runner`, `tests/e2e`, `adapters/integrations/tests`, `adapters/llm/tests`, `packages/adapter-sdk/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
