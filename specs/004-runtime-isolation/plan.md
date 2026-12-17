---
feature: 004-runtime-isolation
---

# Implementation plan: App runtime, launch policy and sandbox isolation

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`workers/runner-launcher` compiles AppSpec + policy into a launch manifest, creates the internal network, starts services through the Docker API, monitors readiness and tears everything down. `adapters/apps` detects stacks; `adapters/dependencies` provides mocks.

## Contracts

`AppSpec`, `ServiceSpec`, `LaunchManifest`, `PolicyDecision`, `ReadySnapshot` in `packages/domain`.

## Data model

sandboxes (id, case_id, network, volumes, ttl, state), launch_manifests (digest), ready_snapshots (pinned digests).

## Security and privacy

Default deny: internal network, no host mounts, read-only root where possible, dropped capabilities, pids/memory/CPU limits, labelled resources for the reaper.

## Failure handling

Startup failures are INFRA_ERROR with logs; limit breaches terminate with TIMEOUT/RESOURCE_LIMIT; the reaper removes orphans every 5 minutes.

## Test strategy

Policy compiler unit tests over hostile compose fixtures; Docker-marked integration tests for egress denial, limits and cleanup.

Test selectors (traceability): `workers/runner-launcher/tests`, `adapters/apps/tests`, `apps/api/tests`, `apps/cli/tests`, `packages/sdk-python/tests`, `workers/orchestrator/tests`, `packages/adapter-sdk/tests`, `packages/domain/tests`, `packages/capsule/tests`, `mcp/server/tests`, `packages/sdk-typescript/tests`, `benchmarks/runner/tests`, `tests/contract`, `tests/e2e`, `packages/privacy/tests`, `packages/engine-bridge/tests`, `adapters/dependencies/tests`, `packages/oracle/tests`, `packages/browser-runner`, `packages/analysis/tests`, `adapters/integrations/tests`, `adapters/llm/tests`, `workers/media-worker/tests`, `packages/artifact-store/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
