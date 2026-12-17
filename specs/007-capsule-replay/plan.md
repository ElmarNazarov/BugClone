---
feature: 007-capsule-replay
---

# Implementation plan: Portable Bug Capsule and model-free replay

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`packages/capsule` builds, inspects and verifies capsules; `apps/cli` exposes `capsule inspect`, `replay`; the orchestrator publishes capsules after verification.

## Contracts

`CapsuleManifest`, `CapsuleFile`, replay result JSON and exit codes 0/10-15.

## Data model

capsules (digest, size, source_mode, signature state, run_id).

## Security and privacy

Path traversal and absolute paths are rejected; extraction is size-bounded; manifests are verified before any file is used.

## Failure handling

Typed refusals: TAMPERED, INCOMPATIBLE, SOURCE_UNAVAILABLE, DEPENDENCY_MISMATCH — never simulated success.

## Test strategy

Tamper and traversal fixtures, offline replay end-to-end with the demo capsule.

Test selectors (traceability): `packages/capsule/tests`, `apps/cli/tests`, `workers/orchestrator/tests`, `tests/e2e`, `apps/api/tests`, `mcp/server/tests`, `packages/oracle/tests`, `packages/sdk-python/tests`, `packages/domain/tests`, `packages/sdk-typescript/tests`, `adapters/integrations/tests`, `benchmarks/runner/tests`, `tests/contract`, `workers/runner-launcher/tests`, `adapters/apps/tests`, `packages/privacy/tests`, `adapters/llm/tests`, `packages/analysis/tests`, `packages/browser-runner`, `workers/media-worker/tests`, `packages/artifact-store/tests`, `packages/adapter-sdk/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
