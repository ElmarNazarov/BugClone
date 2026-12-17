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

Test selectors (traceability): `apps/api/tests`, `workers/orchestrator/tests`, `benchmarks/runner/tests`, `tests/contract`, `apps/cli/tests`, `packages/sdk-python/tests`, `packages/sdk-typescript/tests`, `adapters/llm/tests`, `workers/runner-launcher/tests`, `adapters/apps/tests`, `packages/analysis/tests`, `workers/media-worker/tests`, `packages/privacy/tests`, `packages/artifact-store/tests`, `packages/capsule/tests`, `packages/domain/tests`, `packages/engine-rs`, `packages/engine-bridge/tests`, `adapters/datastores/tests`, `tests/e2e`, `adapters/integrations/tests`, `packages/oracle/tests`, `packages/browser-runner`, `mcp/server/tests`, `packages/adapter-sdk/tests`, `apps/web`, `apps/capture-extension`, `packages/sdk-typescript`, `adapters/dependencies/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
