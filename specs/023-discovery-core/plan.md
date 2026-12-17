---
feature: 023-discovery-core
---

# Implementation plan: Autonomous discovery core: campaigns, capabilities and exploration

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`packages/discovery` (campaign model, planner, state graph), orchestrator activities, browser runner for UI exploration.

## Contracts

`DiscoverySpec`, `FindingSpec`, `ActionSpec`, state graph export format.

## Data model

campaigns, states, transitions, findings, checkpoints.

## Security and privacy

Action allowlists per persona; synthetic credentials only.

## Failure handling

Budget exhaustion and cancellation produce truthful partial results.

## Test strategy

Discovery tests against demo apps with seeded defects; negative suite for false positives.

Test selectors (traceability): `packages/discovery/tests`, `apps/api/tests`, `workers/orchestrator/tests`, `tests/e2e`, `apps/cli/tests`, `mcp/server/tests`, `packages/sdk-python/tests`, `packages/sdk-typescript/tests`, `adapters/apps/tests`, `packages/domain/tests`, `workers/runner-launcher/tests`, `benchmarks/runner/tests`, `packages/engine-rs`, `packages/oracle/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
