---
feature: 024-discovery-strategies
---

# Implementation plan: Discovery strategies, invariants and coverage

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

Strategy plug-ins in `packages/discovery`, shrinking in the Rust engine, invariant registry, oracle integration.

## Contracts

`InvariantSpec`, strategy configuration, finding classification enum.

## Data model

invariants (version, provenance, approval), strategy runs.

## Security and privacy

Fuzzing bounded by budget and allowlist; no destructive operations.

## Exploration order

Walk episodes alternate a plain score order and a sibling-first order per strategy; transitions target
the newest resource they were not yet applied to; a rejected step with rotating inputs is retried once
with the next value (see the clarification in [spec.md](spec.md)). `OrderSystemReplica` (in-process
`examples/demo-order-system`) joins `WarehouseReplica` for Docker-free strategy tests.

## Failure handling

Unsupported strategy per profile → explicit unsupported result.

## Test strategy

Seeded strategy tests, dedup/classification tests, conformance matrix.

Test selectors (traceability): `packages/discovery/tests`, `packages/engine-rs`, `packages/oracle/tests`, `adapters/apps/tests`, `apps/api/tests`, `benchmarks/runner/tests`, `packages/domain/tests`, `apps/cli/tests`, `mcp/server/tests`, `packages/sdk-python/tests`, `packages/sdk-typescript/tests`, `workers/orchestrator/tests`, `tests/e2e`, `workers/runner-launcher/tests`, `apps/web`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
