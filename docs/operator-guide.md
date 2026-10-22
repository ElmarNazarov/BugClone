# Operator guide

This guide is for people who run BugClone for a team: deployment options, the workflow backend,
sandbox runners, authentication, backups, retention and monitoring. Read the
[security model](security-model.md) first; most operational choices are security choices.

## Deployment options

| Option | Use for | Workflow backend | Sandboxes |
|---|---|---|---|
| Local stack (`bugclone up`, `infrastructure/compose/compose.local.yaml`) | One person, own code, own workstation | `local` (durable executor in the worker) | Local Docker daemon (`local_trusted`) |
| Team Compose (`compose.local.yaml` + `compose.team.yaml`) | Small teams on one server | Temporal | Dedicated runner host over Docker TLS (recommended) |
| Helm (`infrastructure/helm/bugclone`) | Kubernetes clusters | Temporal (operator-managed) or `local` | Dedicated runner host over Docker TLS |
| Replay only (`bugclone replay`) | CI and capsule consumers | none | Local Docker daemon |

Ports: API 7460, Web UI 7461, MCP 7462 (`/mcp`), Temporal 7233 and its UI 8233, Prometheus 9090,
Grafana 3000. Only the reverse proxy should be reachable from other machines.

All images are pinned (`bugclone/{api,worker,web,mcp}:<version>`, third-party images by exact
tag); never deploy `latest`. Build images from source with
`uv run python scripts/dev/build_images.py --tag <version>`.

## Team mode with Docker Compose

1. Copy `infrastructure/compose/team.env.example` to a location outside the repository (for
   example `/etc/bugclone/team.env`, mode 0600) and fill every required value: domain and TLS
   mode, database passwords, OIDC issuer, audience and JWKS URL.
2. Start the stack:

   ```sh
   docker compose --env-file /etc/bugclone/team.env \
     -f infrastructure/compose/compose.local.yaml \
     -f infrastructure/compose/compose.team.yaml up -d
   ```

3. Caddy terminates TLS on 443 (HTTP/1.1, HTTP/2 and HTTP/3) and routes `/api/*`, `/mcp` and the
   Web UI. `BUGCLONE_TLS=internal` uses Caddy's local CA (distribute its root certificate to
   clients); an e-mail address enables ACME certificates. `/readyz` and `/metrics` are not exposed
   through the proxy, and access logs drop tokens, cookies and `Authorization` headers.
4. The Temporal UI is bound to 127.0.0.1:8233; reach it through an SSH tunnel.

Compose refuses to start while a required variable is missing.

### Dedicated runner host

The team overlay inherits the local stack's Docker socket mount for convenience. On a shared server
point the worker at a dedicated runner host instead, with an extra override file that removes the
socket and configures Docker TLS client authentication:

```yaml
# /etc/bugclone/compose.runner.yaml
services:
  worker:
    volumes: !reset
      - bugclone-home:/var/lib/bugclone
      - /etc/bugclone/docker-tls:/etc/bugclone/docker-tls:ro
    group_add: !reset []
    environment:
      DOCKER_HOST: tcp://runner.example.internal:2376
      DOCKER_TLS_VERIFY: "1"
      DOCKER_CERT_PATH: /etc/bugclone/docker-tls
```

The runner host runs only sandboxes: no control-plane services, no shared volumes with the
control plane, firewall access to its Docker port only from the worker, and gVisor installed for
the `hardened` profile. The worker exchanges plan and receipt files with sandboxes through Docker
volumes or `docker cp`, never through host paths of the worker container.

## Temporal

With `BUGCLONE_WORKFLOW_BACKEND=temporal` the worker runs
`python -m bugclone_orchestrator temporal-worker` against `BUGCLONE_TEMPORAL_ADDRESS`.

* The team Compose overlay uses `temporalio/auto-setup` with its own PostgreSQL database on an
  internal network — suitable for small teams.
* For production clusters run Temporal with its official Helm chart or a managed service, and set
  `config.workflowBackend=temporal` and `config.temporalAddress` in the BugClone chart.
* Workflows are idempotent and survive worker restarts; activities record receipts, so a retried
  activity does not repeat side effects. Losing the Temporal database loses in-flight workflows
  only: run status, verdicts and artifacts live in the BugClone metadata database and artifact
  store.

## Kubernetes with Helm

The chart in `infrastructure/helm/bugclone` deploys the API, worker, Web UI, MCP server and a
migration job; an evaluation PostgreSQL is optional. It enforces the Kubernetes **restricted** Pod
Security Standard (non-root, RuntimeDefault seccomp, no privilege escalation, all capabilities
dropped, read-only root filesystems) and ships default-deny NetworkPolicies.

```sh
kubectl create namespace bugclone
kubectl label namespace bugclone pod-security.kubernetes.io/enforce=restricted
kubectl -n bugclone create secret generic bugclone-secrets \
  --from-literal=BUGCLONE_DATABASE_URL='postgresql+asyncpg://bugclone:<password>@db.example.internal:5432/bugclone'
kubectl -n bugclone create secret generic bugclone-docker-tls \
  --from-file=ca.pem --from-file=cert.pem --from-file=key.pem
helm install bugclone infrastructure/helm/bugclone -n bugclone \
  --set secrets.existingSecret=bugclone-secrets \
  --set worker.runner.dockerHost=tcp://runner.example.internal:2376 \
  --set worker.runner.tlsSecret=bugclone-docker-tls \
  --set ingress.enabled=true --set ingress.host=bugclone.example.internal \
  --set ingress.tlsSecret=bugclone-tls
```

Key values (all documented in `values.yaml` and validated by `values.schema.json`):

| Value | Purpose |
|---|---|
| `image.tag` | Version of all BugClone images (never `latest`). |
| `config.workflowBackend`, `config.temporalAddress` | `local` or `temporal`. |
| `config.oidc.*` | Issuer, audience and JWKS URL for team authentication. |
| `secrets.existingSecret` | Secret with `BUGCLONE_DATABASE_URL` and optional S3 keys. |
| `artifacts.backend` | `fs` (needs a ReadWriteMany volume across nodes) or `s3`. |
| `worker.runner.dockerHost`, `worker.runner.tlsSecret` | Dedicated runner host. Without it the worker reports runs as blocked. |
| `worker.concurrency` | Concurrent runs per worker (default 2). |
| `networkPolicy.externalEgress` | CIDRs and ports the pods may reach outside the cluster (database, S3, OIDC, Temporal, runner host, model provider). |
| `postgresql.enabled` | Evaluation database inside the cluster; use a managed PostgreSQL with point-in-time recovery in production. |

The chart does not run sandboxes inside Kubernetes: mounting a node's Docker socket or running
privileged pods would break the restricted baseline, and a Kubernetes-native sandbox executor is
not part of this release.

## Authentication and access

* Team deployments require OIDC (`BUGCLONE_OIDC_ISSUER`, `BUGCLONE_OIDC_AUDIENCE`,
  `BUGCLONE_OIDC_JWKS_URL`). Tokens are validated for issuer, audience, expiry and signature.
* Service tokens for CI and agents are created per project with the narrowest scopes and an
  expiry (`POST /api/v1/tokens`). Revoke them when a member leaves; removing a member revokes their
  project tokens and download links.
* Approval decisions are reserved for human principals with `approval:decide`.

### MCP over HTTP

The MCP server listens on 7462 with the Streamable HTTP endpoint `/mcp`, behind the same TLS proxy.
It accepts OIDC or service tokens, validates `Origin` against `BUGCLONE_MCP_ALLOWED_ORIGINS`,
applies rate limits and never allows anonymous access. Agents get only the scopes of their token
and can never decide approvals.

## Storage, backups and restore

| Data | Where | Backup |
|---|---|---|
| Metadata (projects, cases, runs, approvals, audit) | PostgreSQL (`BUGCLONE_DATABASE_URL`) | Continuous archiving or `pg_dump`; point-in-time recovery recommended. |
| Artifacts and capsules | `fs` artifact store (`BUGCLONE_HOME/cas`, volume `bugclone-home`) or S3 | Volume snapshots or bucket versioning; back up together with the database. |
| Workflow history | Temporal database | Optional; in-flight workflows only. |
| Signing key | `BUGCLONE_SIGNING_KEY_FILE` | Back up securely; rotating it invalidates outstanding download links. |

Restore order: database, then artifact store, then start the API (migrations run first) and the
workers. Artifacts are content-addressed, so a store restored from an older snapshot reports
missing objects instead of serving wrong data. Schema migrations are forward-only; take a backup
before every upgrade.

Example for the Compose stack:

```sh
docker compose -f infrastructure/compose/compose.local.yaml exec -T metadata-db \
  pg_dump -U bugclone -Fc bugclone > bugclone-$(date +%F).dump
```

## Retention and deletion

Defaults, configurable per project by the Owner: restricted material 7 days, sanitized material 30
days, metadata and audit 90 days. Expired data is removed by retention jobs; `bugclone gc` (dry-run
by default) shows what would be deleted locally. Deleting a case or project is an approved,
asynchronous workflow that removes artifacts, revokes tokens and links and reports what was
cleaned. Backups and external providers follow your organization's policy.

## Upgrades

1. Read the changelog for breaking changes and migration notes.
2. Back up the database and the artifact store.
3. Pull or build the new images with an explicit version tag.
4. Compose: `docker compose … up -d` runs the `migrate` service before the API starts. Helm: the
   migration job runs as a pre-upgrade hook.
5. Workers drain: running activities finish or are retried idempotently on the new version.

## Observability

Telemetry is off by default. With `BUGCLONE_TELEMETRY=local` services export OpenTelemetry traces,
metrics and logs to the collector configured through the standard `OTEL_*` variables. The
observability overlay starts the collector, Prometheus and Grafana with provisioned dashboards
("BugClone / Overview" and "BugClone / Operations"):

```sh
GF_ADMIN_PASSWORD='<strong password>' docker compose \
  -f infrastructure/compose/compose.local.yaml \
  -f infrastructure/compose/compose.observability.yaml up -d
```

The collector deletes credential-like attributes (passwords, tokens, API keys, cookies,
authorization) before any exporter, and exports only to the local Prometheus endpoint.

### Metrics

| Metric | Type | Labels |
|---|---|---|
| `bugclone_runs_total` | counter | `outcome`, `profile` |
| `bugclone_run_duration_seconds` | histogram | — |
| `bugclone_oracle_runs_total` | counter | `outcome` |
| `bugclone_candidate_accept_ratio` | gauge | — |
| `bugclone_candidate_size_bytes` | histogram | — |
| `bugclone_fixture_rows_before`, `bugclone_fixture_rows_after` | histogram | — |
| `bugclone_queue_depth` | gauge | — |
| `bugclone_active_sandboxes` | gauge | — |
| `bugclone_cleanup_failures_total` | counter | — |
| `bugclone_sandbox_denials_total` | counter | `rule` |
| `bugclone_model_calls_total` | counter | `provider`, `outcome` |
| `bugclone_model_tokens_total` | counter | `direction` |
| `bugclone_model_cost_estimate` | counter | — (estimate, only where a price mapping exists) |
| `bugclone_redaction_findings_total` | counter | `type` |
| `bugclone_artifact_storage_bytes` | gauge | — |
| `bugclone_worker_heartbeat_age_seconds` | gauge | `worker_id` |

API request duration and errors use the OpenTelemetry HTTP semantic conventions. Case, run and
project IDs are never metric labels; they appear in traces and structured logs, which follow
project access control.

Trace span names: `bugclone.ingest`, `bugclone.sanitize`, `bugclone.plan`, `bugclone.provision`,
`bugclone.baseline`, `bugclone.dataset.reduce`, `bugclone.dataset.generate`,
`bugclone.oracle.execute`, `bugclone.verify`, `bugclone.package`, `bugclone.cleanup`,
`gen_ai.client.inference`, `mcp.tool.execute`.

### Alerts

`infrastructure/prometheus/alerts.yml` contains starting points; tune thresholds to your load.
Alerts are suggestions to the operator — BugClone performs no automatic remediation.

| Alert | Condition |
|---|---|
| `BugCloneTelemetryPipelineDown` | The collector cannot be scraped for 5 minutes. |
| `BugCloneWorkerHeartbeatStale` | A worker heartbeat is older than 60 seconds for 5 minutes. |
| `BugCloneNoWorkerMetrics` | No worker reports heartbeats for 10 minutes. |
| `BugCloneQueueBacklog` | More than 20 queued runs for 15 minutes. |
| `BugCloneHighInfraErrorRate` | More than 25% of runs end with `INFRA_ERROR` over 30 minutes. |
| `BugCloneSlowRuns` | p95 run duration above the 30-minute budget for an hour. |
| `BugCloneCleanupFailures` | Any sandbox cleanup failure in the last hour. |
| `BugCloneSandboxesWithoutRuns` | Sandboxes exist for 2 hours while no run finished or waited. |
| `BugCloneSandboxDenialsSpike` | More than 20 policy denials in 15 minutes. |

Also monitor host disk usage (alert above 85%) and database and Temporal health with your
existing infrastructure monitoring.

## Capacity

The reference profile runs 2 concurrent runs per worker (`worker.concurrency`) with a 30-minute
default budget per run. Verification starts three fresh sandboxes and a negative control for each
candidate, so size the runner host for `workers × concurrency` application stacks plus browser
runners, using the memory your own applications need under test. Queue depth and heartbeat age are
the first signals that more workers or runner capacity are needed.
