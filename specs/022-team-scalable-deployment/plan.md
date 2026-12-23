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

* **Lost worker (FT-21, §19.7 lease recovery).** A worker that dies keeps its sandboxes on the host. The
  worker that takes over a run removes the previous executor's sandboxes once that executor's heartbeat
  lease has expired (three heartbeat intervals); the reaper removes the remaining recorded sandboxes of
  lost executors whose run lease has expired. Sandboxes of a live executor are never touched.
* **Backups (FP-27, NFR-19, §19.7).** NFR-19 sets RPO 24 h for every installation; §19.7 sets RPO ≤ 15 min
  and RTO ≤ 2 h for the configured production-grade backup profile. For the Compose stack that profile is
  `infrastructure/compose/compose.backup.yaml`: a backup service takes a `pg_dump` snapshot and a home
  tar at start and every `BUGCLONE_BACKUP_INTERVAL_SECONDS` (default 300 s), checksummed and written
  atomically, with a one-off restore service. Helm deployments use the database's continuous archiving.

## Scaling

Several API processes or replicas share one rate-limit budget: `BUGCLONE_RATE_LIMIT_BACKEND=database` keeps
the token buckets in an unlogged PostgreSQL table updated by one statement per request; more than one
worker process with the in-process backend is refused at start-up. The Compose stack runs two API worker
processes so the read API meets p95 ≤ 500 ms at 50 concurrent clients (§19.7).

## Test strategy

Contract tests parse and validate compose/Helm/observability configs; docker-marked tests run `helm lint/template`, `promtool` and `caddy validate`; drills for FT-21/22. The `ops-targets` workflow measures the §19.7 targets on the Compose stack: read p95 at 50 concurrent clients, lease recovery with orphan cleanup after SIGKILL, and the backup-profile RPO/RTO drill.

Test selectors (traceability): `apps/api/tests`, `workers/orchestrator/tests`, `benchmarks/runner/tests`, `tests/contract`, `packages/domain/tests`, `packages/sdk-python/tests`, `tests/e2e`, `apps/cli/tests`, `mcp/server/tests`, `packages/sdk-typescript/tests`, `workers/runner-launcher/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
