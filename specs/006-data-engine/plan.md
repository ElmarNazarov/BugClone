---
feature: 006-data-engine
---

# Implementation plan: Constraint graph, reduction and synthetic data engine

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`packages/engine-rs` (`bugclone-engine` binary) reads and writes JSONL; `packages/engine-bridge` invokes it with argv lists and validates outputs; `adapters/datastores/postgres` introspects and imports with asyncpg; `workers/orchestrator` drives the candidate loop.

## Contracts

`SchemaGraph`, `ConstraintSet`, `FixtureCandidate`, `DatasetReport` and the engine JSONL protocol version.

## Data model

candidates (content digest, seed, verdict), fixtures (digest, row counts), dataset_reports.

## Security and privacy

Reference data stays in the sandbox database; leakage gates compare candidates with canaries and sensitive values before export.

## Failure handling

Constraint violations reject a candidate; budget exhaustion yields a best-found result labelled as such; engine crashes are typed errors.

## Test strategy

Rust unit and property tests, Python bridge tests with a fake engine, PostgreSQL integration tests (Docker), benchmark for NFR-11.

Test selectors (traceability): `packages/engine-rs`, `packages/engine-bridge/tests`, `adapters/datastores/tests`, `packages/privacy/tests`, `tests/e2e`, `adapters/apps/tests`, `apps/cli/tests`, `packages/domain/tests`, `workers/orchestrator/tests`, `workers/runner-launcher/tests`, `apps/api/tests`, `packages/capsule/tests`, `mcp/server/tests`, `packages/sdk-python/tests`, `packages/sdk-typescript/tests`, `benchmarks/runner/tests`, `tests/contract`, `workers/media-worker/tests`, `packages/artifact-store/tests`, `packages/analysis/tests`, `apps/web`, `apps/capture-extension`, `packages/sdk-typescript`, `adapters/dependencies/tests`, `adapters/integrations/tests`, `adapters/llm/tests`, `packages/oracle/tests`, `packages/browser-runner`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
