---
feature: 011-operations-llm-admin
---

# Implementation plan: Telemetry, model providers, budgets and worker administration

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

OTel SDK in API and workers exporting OTLP to the collector (compose.observability.yaml) which redacts attributes and exposes Prometheus metrics; `adapters/llm` wraps providers.

## Contracts

Metric names `bugclone_*` (see docs/operator-guide.md), provider configuration schema, budget fields.

## Data model

workers (id, heartbeat, capacity), quotas, budget ledgers.

## Security and privacy

Collector deletes sensitive attributes; API keys referenced by name only.

## Failure handling

Telemetry failures never fail runs; provider failures are typed and bounded.

## Test strategy

Redaction tests on exported spans, budget enforcement tests, contract tests on dashboards and collector config.

Test selectors (traceability): `tests/contract`, `apps/api/tests`, `workers/orchestrator/tests`, `packages/analysis/tests`, `adapters/llm/tests`, `apps/cli/tests`, `mcp/server/tests`, `benchmarks/runner/tests`, `packages/engine-rs`, `packages/engine-bridge/tests`, `adapters/datastores/tests`, `packages/privacy/tests`, `tests/e2e`, `packages/sdk-python/tests`, `workers/runner-launcher/tests`, `adapters/apps/tests`, `packages/capsule/tests`, `packages/adapter-sdk/tests`, `packages/domain/tests`, `workers/media-worker/tests`, `packages/artifact-store/tests`, `packages/sdk-typescript/tests`, `packages/oracle/tests`, `packages/browser-runner`, `adapters/integrations/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
