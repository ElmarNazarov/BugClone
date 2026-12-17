---
feature: 025-discovery-verification-platform
---

# Implementation plan: Discovery verification, product interfaces and benchmark

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

Bridge activities in the orchestrator, capsule reuse, interface layers in web/cli/mcp, benchmark runner suites.

## Contracts

Finding-to-case mapping, discovery CI policy schema, benchmark result schema.

## Data model

finding_cases, discovery_benchmark_runs.

## Security and privacy

Same scoped access as cases; CI tokens least-privilege.

## Failure handling

Missing control or mismatch keeps the finding unverified.

## Test strategy

End-to-end discovery on demos, negative suite, benchmark gates.

Test selectors (traceability): `packages/discovery/tests`, `apps/api/tests`, `workers/orchestrator/tests`, `tests/e2e`, `apps/cli/tests`, `mcp/server/tests`, `benchmarks/runner/tests`, `packages/sdk-python/tests`, `packages/domain/tests`, `packages/sdk-typescript/tests`, `packages/engine-rs`, `packages/oracle/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
