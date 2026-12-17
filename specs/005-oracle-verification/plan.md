---
feature: 005-oracle-verification
---

# Implementation plan: Failure oracle, reference reproduction and verification gate

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`packages/analysis` produces symptoms and plans; `packages/oracle` evaluates observations against an OracleSpec; `packages/browser-runner` (TypeScript, Playwright) and the command runner execute steps in the sandbox; `workers/orchestrator` runs the gate activities.

## Contracts

`OracleSpec`, `TestPlan`, `Observation`, `RunResult`, `Verdict` enum and verdict report schema.

## Data model

runs (attempt, environment digest, verdict), observations (signature, evidence refs), verdict_reports.

## Security and privacy

Generated plans are validated against schema and tool policy; tests cannot reach the network outside the sandbox; evidence is stored redacted.

## Failure handling

Ambiguous or partial results map to CANDIDATE, FLAKY, NEEDS_INPUT or HYPOTHESIS_ONLY; infrastructure failures never count as matches.

## Test strategy

Property tests over the verdict lattice, golden oracle fixtures, Playwright end-to-end tests against the demo apps.

Test selectors (traceability): `packages/oracle/tests`, `packages/browser-runner`, `packages/analysis/tests`, `workers/orchestrator/tests`, `tests/e2e`, `apps/cli/tests`, `adapters/llm/tests`, `apps/api/tests`, `packages/domain/tests`, `packages/capsule/tests`, `packages/sdk-python/tests`, `tests/contract`, `workers/runner-launcher/tests`, `benchmarks/runner/tests`, `adapters/integrations/tests`, `workers/media-worker/tests`, `packages/privacy/tests`, `packages/artifact-store/tests`, `mcp/server/tests`, `adapters/apps/tests`, `adapters/dependencies/tests`, `packages/engine-bridge/tests`, `packages/engine-rs`, `adapters/datastores/tests`, `packages/adapter-sdk/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
