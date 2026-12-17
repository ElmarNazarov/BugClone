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

Test selectors (traceability): `apps/api/tests`, `apps/cli/tests`, `packages/sdk-python/tests`, `mcp/server/tests`, `apps/web`, `apps/capture-extension`, `packages/sdk-typescript`, `workers/orchestrator/tests`, `benchmarks/runner/tests`, `tests/contract`, `packages/privacy/tests`, `workers/runner-launcher/tests`, `packages/capsule/tests`, `packages/artifact-store/tests`, `workers/media-worker/tests`, `packages/analysis/tests`, `packages/domain/tests`, `packages/oracle/tests`, `packages/browser-runner`, `tests/e2e`, `adapters/integrations/tests`, `adapters/apps/tests`, `packages/engine-bridge/tests`, `adapters/dependencies/tests`, `packages/engine-rs`, `adapters/datastores/tests`, `adapters/llm/tests`, `packages/sdk-typescript/tests`, `packages/adapter-sdk/tests`, `adapters/devices/tests`, `packages/browser-runner/integration`, `apps/capture-extension/integration`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
