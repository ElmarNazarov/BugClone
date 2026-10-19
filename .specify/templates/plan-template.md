---
feature: NNN-short-slug
---

# Implementation plan: Feature title

> Copy to `specs/NNN-short-slug/plan.md`. The plan explains *how*; it never adds requirements.
> Decisions with lasting impact are recorded as ADRs in `docs/adr/` and linked here.

## Architecture

Components touched (repository map, implementation guide §2), data flow, sequence of interactions
and trust boundaries crossed. Name the packages and their public APIs.

## Contracts

Public contracts created or changed (domain models in `packages/domain`, exported schemas in
`schemas/`, REST/MCP/SDK/CLI surfaces). State compatibility (additive / breaking) and the drift check
that protects each one (`just spec-contract-check`).

## Data model

Persistent entities, state machines, retention class and migrations (Alembic revisions), including
upgrade and rollback behaviour.

## Security and privacy

Threats addressed (TH-IDs), approvals required, data classification, redaction points, sandbox and
network policy, secrets handling. Anything that could weaken a boundary requires an ADR.

## Failure handling

Typed errors, exit codes, retries and idempotency keys, cancellation, cleanup and what the user sees
when a host capability is missing (`BLOCKED` with remediation, never simulated success).

## Test strategy

Unit, contract, integration (Docker), end-to-end and security tests; which acceptance groups each
level proves; fixtures (synthetic only); markers (`@pytest.mark.req`, `docker`, `e2e`, ...).

## Checklist

- [ ] Every requirement in the spec front matter has at least one task.
- [ ] Contracts changed first, schemas regenerated, drift check green.
- [ ] Tests written before behavioural code (Constitution IV).
- [ ] Security notes and approvals reviewed.
- [ ] Documentation and CHANGELOG updated.
- [ ] Evidence links recorded for non-test verification methods.
