---
feature: 015-threat-model
---

# Implementation plan: Threat model mitigations and security negative tests

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

Mitigations live in the owning packages; this feature supplies the cross-cutting negative tests in `tests/security` and the review checklist.

## Contracts

Typed denial reasons (`POLICY_DENIED`, `EGRESS_DENIED`, `APPROVAL_EXPIRED`, ...) shared through `packages/domain`.

## Data model

Security events in the audit log (digests only).

## Security and privacy

This feature is the security baseline; changes require an ADR (Constitution II).

## Failure handling

Any mitigation failure is a release blocker.

## Test strategy

Negative tests per TH-ID, canary leak tests, supply-chain checks in CI (CodeQL, dependency review, pip-audit).

Test selectors (traceability): `tests/security`, `packages/privacy/tests`, `workers/runner-launcher/tests`, `packages/capsule/tests`, `mcp/server/tests`, `tests/contract`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task.
- [x] Acceptance groups are mapped in `specs/traceability.yaml`.
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
