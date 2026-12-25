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

## The local Compose stack

`infrastructure/compose/compose.local.yaml` is the single-user stack that `bugclone up` and
`just up` start. Every published port binds to 127.0.0.1:

| Service | Image | Role |
|---|---|---|
| `metadata-db` | `postgres:16.16-alpine`, pinned by index digest | metadata database (volume-backed) |
| `migrate` | `bugclone/api:<version>` | one-shot `python -m bugclone_api bootstrap`: migrations, signing key, bootstrap token in the `bugclone-home` volume (never printed) |
| `api` | `bugclone/api:<version>` | control-plane API on 127.0.0.1:7460 (`/healthz`) |
| `worker` | `bugclone/worker:<version>` | orchestrator worker; the only service with the Docker socket (local trusted profile) |
| `web` | `bugclone/web:<version>` | Web UI on 127.0.0.1:7461 |
| `mcp` | `bugclone/mcp:<version>` | MCP server on 127.0.0.1:7462 (`/mcp`) |

PostgreSQL, Caddy, Temporal, Grafana, Prometheus and the OpenTelemetry Collector are unmodified
upstream images, pinned by tag and index digest and scanned weekly; if you replace one of them you
take over its patching ([third-party images](operations/third-party-images.md)).

```sh
just build-images      # or: uv run python scripts/dev/build_images.py --tag <version>
just up                # compose up -d --wait, then a revocable personal CLI token in $BUGCLONE_HOME/token
just down              # stop; `just down --volumes` also deletes the data
```

`up --wait` returns once `api`, `worker`, `web` and `mcp` report healthy. The bootstrap token is
accepted only from loopback clients of the API, so `just up` mints a separate personal operator
token for the CLI, SDK and demo. A project name (`docker compose -p <name>`) gives a second stack on
the same host its own database, home volume and network; set `BUGCLONE_API_PORT`,
`BUGCLONE_WEB_PORT` and `BUGCLONE_MCP_PORT` to move its ports. `compose.observability.yaml` adds the
OpenTelemetry Collector, Prometheus and Grafana (see [Observability](#observability)).

### Media tools image

Video keyframes and OCR need `ffmpeg`/`ffprobe` and `tesseract`. The worker image installs them; on
hosts or images without them, the media worker runs each call in a short-lived container of a
pinned media tools image instead:

```sh
docker build -f infrastructure/docker/media-tools.Dockerfile -t bugclone/media-tools:dev .
# or: uv run python -m bugclone_media image-build --tag bugclone/media-tools:dev
export BUGCLONE_MEDIA_IMAGE=bugclone/media-tools:dev
```

The Compose stack passes `BUGCLONE_MEDIA_IMAGE` (default `bugclone/media-tools:dev`) to the
worker. Resolution per tool is native binary first (`BUGCLONE_FFMPEG_BIN`, `BUGCLONE_FFPROBE_BIN`,
`BUGCLONE_TESSERACT_BIN`, then `PATH`), then the container when `BUGCLONE_MEDIA_IMAGE` names a pinned
image (a tag other than `latest`, or a digest) that exists locally; otherwise the media step is
`BLOCKED` with a remediation. `BUGCLONE_MEDIA_TOOLS=auto|native|container` forces a mode. The
containers run without network, read-only, with all capabilities dropped and bounded memory, CPU
and PIDs, and see only a staged read-only copy of the one input file.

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

Behaviour of the `hardened` (gVisor) profile that operators see:

* Docker's embedded DNS (127.0.0.11) does not work under `runsc`, so every hardened sandbox gets
  its own /24 subnet from `BUGCLONE_HARDENED_SUBNET_POOL` (default `10.213.0.0/16`; keep it clear
  of other networks on the runner host) and resolves service names through `/etc/hosts` entries.
  Fault proxies (FP-14) need DNS aliases and are refused on this profile with a typed error.
* `--pids-limit` bounds the sandbox's host tasks (the gVisor Sentry and gofer), so a tenant cannot
  exhaust host PIDs; threads inside the sandbox are Sentry tasks and are bounded by the memory
  limit, not by the pids budget.
* Before a source build the runner pulls the `FROM` images through the daemon. BuildKit fetches
  registry tokens on the client side, which a worker that reaches only the runner host cannot do.

## Temporal

With `BUGCLONE_WORKFLOW_BACKEND=temporal` the worker runs
`python -m bugclone_orchestrator temporal-worker` against `BUGCLONE_TEMPORAL_ADDRESS`.

* The team Compose overlay runs a single-node `temporalio/server` with its own PostgreSQL database
  on an internal network — suitable for small teams. Two one-shot `temporalio/admin-tools` jobs of
  the same release create and upgrade the schemas (`temporal-schema`) and register the namespace
  (`temporal-namespace`) on every start. Both images are pinned to Temporal 1.31.7 by tag and
  index digest. When you raise the pinned Temporal version of an existing installation, move one
  minor release at a time (for example 1.30 to 1.31); the schema job applies the versioned schema
  updates of the pinned release (1.31 brings core schema 1.19 and visibility schema 1.14). No
  BugClone release shipped a Temporal 1.29 database; a database created from an unreleased checkout
  with `temporalio/auto-setup:1.29.7` must run once with the 1.30.10 images before 1.31.7.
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
| `worker.runner.mode` | `remoteDocker` (default) or `kubernetes` (cluster and hardened sandboxes inside the cluster, see below). |
| `worker.runner.dockerHost`, `worker.runner.tlsSecret` | Dedicated runner host. Without it every run in `remoteDocker` mode, and every `local_trusted` run in `kubernetes` mode, is reported as blocked. |
| `bootstrap.operatorToken.*` | First operator token generated into a Secret and registered by the migration job (default on). |
| `worker.concurrency` | Concurrent runs per worker (default 2). |
| `networkPolicy.externalEgress` | CIDRs and ports the pods may reach outside the cluster (database, S3, OIDC, Temporal, runner host, model provider). |
| `postgresql.enabled` | Evaluation database inside the cluster; use a managed PostgreSQL with point-in-time recovery in production. |

**First operator token.** With `bootstrap.operatorToken.enabled` (the default), the chart creates
the Secret `<release>-operator-token` with a random `bct_` token. Helm keeps the Secret on
uninstall and reuses it on upgrade. After the schema migration (an init container), the migration
job runs `python -m bugclone_api operator-token --from-env BUGCLONE_INITIAL_OPERATOR_TOKEN`. It
registers only the token's SHA-256 digest, as a revocable personal token of the local owner
(`bootstrap.operatorToken.days`, default 30). It prints ids, never the token. Read the token once
from the Secret, then rotate or revoke it:

```sh
kubectl -n bugclone get secret bugclone-operator-token -o jsonpath='{.data.token}' | base64 -d
```

The job never revives a revoked or expired token. To issue a new one, delete the Secret (or set a
new `token` value in it) and run `helm upgrade`. If you set `bootstrap.operatorToken.enabled=false`,
issue the first credential manually inside one API pod. `python -m bugclone_api bootstrap` writes
the owner token into that pod's home (it prints ids and paths, never the token). Then
`python /usr/local/lib/bugclone/operator_token.py --name <name> --days <n>`, run in the same pod,
prints a revocable personal token as JSON. The API accepts the owner token only from loopback, so
that token never leaves the pod.

### Kubernetes sandbox mode (`worker.runner.mode=kubernetes`)

By default the chart does not run sandboxes inside Kubernetes. With `worker.runner.mode=kubernetes`
(ADR 0015, proposed, DEC-015), the worker runs cluster- and hardened-profile sandboxes through
`KubernetesRunner` (one `bc-<runtime8>` namespace per sandbox). It uses no privileged pods and no
node socket. `local_trusted` runs still need `worker.runner.dockerHost`; without it they are refused.

* **Identity.** The worker gets its own ServiceAccount (`<release>-worker`) with a projected token
  that expires (`worker.runner.kubernetes.tokenExpirationSeconds`, default 3600). No other pod has
  an API token.
* **Cluster-wide rights.** Namespaces, RuntimeClass get, RoleBinding create, and `bind` on the
  sandbox ClusterRole `<namespace>-<release>-sandbox` only.
* **Rights inside a sandbox namespace.** Everything else comes from a RoleBinding of that role,
  which the worker creates together with the namespace.
* **Admission policy.** With `worker.runner.kubernetes.admissionPolicy` (default on, Kubernetes
  ≥ 1.30), a ValidatingAdmissionPolicy limits the identity further:
  * only `bc-*` namespaces labelled `io.bugclone.managed=true` and
    `org.bugclone.executor_id=<release>-worker`;
  * Pod Security `baseline` or `restricted`;
  * no adopting existing namespaces;
  * RoleBindings only of the sandbox role to itself.

  Keep it on: without it the identity could bind the sandbox role in any namespace.
* **Node pool.** Put sandboxes on a dedicated, tainted pool with
  `worker.runner.kubernetes.nodeSelector` and `worker.runner.kubernetes.tolerations`.
* **gVisor.** `worker.runner.kubernetes.hardenedRuntimeClassName` names the gVisor RuntimeClass of
  the hardened profile. If it is empty, hardened runs are refused (no runc fallback).
  `runtimeClassName` applies to cluster-profile sandboxes.
* **Network.** Allow the API server in `worker.runner.kubernetes.apiServerEgress`: the endpoints from
  `kubectl get endpoints kubernetes -n default`, port 6443, plus the service IP on 443.
* **Cleanup.** The executor id of sandbox namespaces is stable per release, so any worker replica
  reaps the expired namespaces of a crashed one.
* **Concurrency.** Raise `worker.replicaCount` × `worker.concurrency` and the project's
  `max_concurrent_runs` policy (default 2) together.

### Cluster sandbox profile (KubernetesRunner)

The same runner can also be used directly against a dedicated execution cluster
(`bugclone_runner.KubernetesRunner`, one namespace per sandbox). In either case:

* Pin sandboxes to a dedicated node pool and keep them away from the control plane:
  `KubernetesRunner(..., node_selector={"bugclone.dev/pool": "sandbox"}, tolerations=[{"key":
  "bugclone.dev/sandbox", "operator": "Equal", "value": "true", "effect": "NoSchedule"}])`, and taint
  those nodes so that nothing without the toleration is scheduled there.
* For gVisor, install `runsc` and its containerd shim on the sandbox nodes only, create a
  RuntimeClass whose `scheduling` block selects the same pool and pass `runtime_class=<name>`.
* Kubernetes has no per-pod process limit field: set the kubelet `podPidsLimit` on the sandbox
  nodes, otherwise the manifest's `pids` budget is not enforced in this profile. Under gVisor it
  bounds the pod's node tasks, not the threads inside the sandbox (as for the hardened profile).
* Run the gVisor sandbox nodes without swap (the kubelet default). Under `runsc` only the pod
  cgroup carries the memory limit and the kubelet sets no swap limit there, so with swap a gVisor
  pod could exceed its memory limit.
* NetworkPolicies only isolate tenants when the CNI enforces them; verify it with the egress test.

`.github/workflows/cluster-live.yml` exercises exactly this topology on a disposable 3-node kind
cluster (`infrastructure/kind/`), together with the chart-installed product.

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

### Backup and restore commands

The API package provides a consistent backup of a whole BugClone home and a verified restore:

```sh
python -m bugclone_api backup --home DIR --out FILE [--exclude-restricted]
python -m bugclone_api restore --from FILE --home NEW_DIR [--database-url URL]
```

* `backup` writes one tar archive (`bugclone.backup.v1`) and never overwrites an existing file. It
  contains the metadata database (the SQLite online backup API, or `pg_dump --format=custom` from
  `PATH`, otherwise from the pinned `BUGCLONE_PG_TOOLS_IMAGE` through Docker), the filesystem
  artifact store, `signing.key` and `keys/`, and a `MANIFEST.json` with the SHA-256 and size of every
  member. The plaintext owner token is never included. `--exclude-restricted` leaves out restricted
  and secret-reference objects and the quarantine; such a backup restores those artifacts without
  bytes.
* `restore` accepts only an empty or missing home and an empty database. It verifies every member
  hash while extracting, refuses unlisted, unsafe or missing members, checks the schema revision and
  verifies every audit hash chain. Run `python -m bugclone_api bootstrap --home NEW_DIR` afterwards
  to issue a new owner token.
* Backups contain restricted artifacts and private keys: store them like the home itself (they are
  written with mode 0600 on POSIX). There is no built-in schedule; run `backup` from cron or a
  scheduler, and the RPO equals that interval (NFR-19 asks for 24 h).

For the Compose stack, run the commands inside the API container against the `bugclone-home`
volume, or take a database dump directly:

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
