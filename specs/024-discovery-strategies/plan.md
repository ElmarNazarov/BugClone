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

## Failure handling

Unsupported strategy per profile → explicit unsupported result.

## Test strategy

Seeded strategy tests, dedup/classification tests, conformance matrix.

Test selectors (traceability): `packages/discovery/tests`, `packages/engine-rs`, `packages/oracle/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task.
- [x] Acceptance groups are mapped in `specs/traceability.yaml`.
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
