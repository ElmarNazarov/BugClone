---
feature: 021-integrations-ecosystem
---

# Implementation plan: Integration and extension ecosystem

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`adapters/integrations` per provider; registry in `packages/adapter-sdk`; SDKs and MCP contracts versioned with the API.

## Contracts

Provider adapter interface, webhook signature scheme, registry index format.

## Data model

integrations, webhook_deliveries (idempotency), registry entries.

## Security and privacy

Least-privilege tokens; HMAC-signed webhooks; provenance and signature checks for plugins.

## Failure handling

Provider errors typed; duplicate deliveries deduplicated.

## Test strategy

Recorded fixtures per provider; registry tamper tests.

Test selectors (traceability): `adapters/integrations/tests`, `packages/adapter-sdk/tests`, `packages/sdk-python/tests`, `mcp/server/tests`, `apps/api/tests`, `packages/domain/tests`, `apps/cli/tests`, `packages/sdk-typescript/tests`, `packages/analysis/tests`, `adapters/llm/tests`, `packages/sdk-typescript`, `adapters/apps/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
