---
feature: 014-quality-attributes
---

# Implementation plan: Non-functional quality attributes and measurements

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`benchmarks/runner` executes scenario suites and writes JSON evidence; reliability drills live in `tests/reliability`; security tests in `tests/security`.

## Contracts

Benchmark result schema (scenario, environment fingerprint, samples, percentile, verdict) and evidence references.

## Data model

Evidence files stored as CI artifacts with digests referenced in `specs/requirements.yaml`.

## Security and privacy

Benchmarks and drills use synthetic data only and run in isolated environments.

## Failure handling

A missing measurement environment yields BLOCKED with remediation, never an assumed pass.

## Test strategy

Benchmarks (`slow` marker), drills (`reliability`), security suites, axe accessibility gate, license audit.

Test selectors (traceability): `apps/api/tests`, `workers/orchestrator/tests`, `tests/reliability`, `tests/integration`, `benchmarks/runner/tests`, `tests/contract`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task.
- [x] Acceptance groups are mapped in `specs/traceability.yaml`.
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
