---
feature: 022-team-scalable-deployment
---

# Implementation plan: Team security and scalable deployment

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`infrastructure/helm/bugclone` (api, worker, web, mcp, optional postgres), `infrastructure/compose/compose.team.yaml` (Temporal, Caddy, OIDC), observability stack.

## Contracts

Helm values schema (`values.schema.json`), team environment variables, metrics names.

## Data model

PostgreSQL metadata, object storage artifacts, Temporal persistence.

## Security and privacy

NetworkPolicies default deny, restricted pod security, TLS at the edge, secrets from Kubernetes Secrets only.

## Failure handling

Probes, PodDisruptionBudgets and documented recovery procedures.

## Test strategy

Contract tests parse and validate compose/Helm/observability configs; docker-marked tests run `helm lint/template`, `promtool` and `caddy validate`; drills for FT-21/22.

Test selectors (traceability): `apps/api/tests`, `workers/orchestrator/tests`, `benchmarks/runner/tests`, `tests/contract`, `packages/domain/tests`, `packages/sdk-python/tests`, `tests/e2e`, `apps/cli/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
