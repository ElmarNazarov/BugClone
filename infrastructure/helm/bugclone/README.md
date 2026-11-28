# BugClone Helm chart

Deploys the BugClone control plane for team mode (FP-25, FP-26): API (7460), workflow worker, Web
UI (7461), MCP server (7462, Streamable HTTP), an Alembic migration job and, optionally, an
evaluation PostgreSQL.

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
  --set ingress.enabled=true --set ingress.host=bugclone.example.internal --set ingress.tlsSecret=bugclone-tls \
  --set 'networkPolicy.externalEgress[0].cidr=10.20.0.0/16' --set 'networkPolicy.externalEgress[0].ports={5432,2376,443}'
```

## Security baseline

* All pods: `runAsNonRoot`, RuntimeDefault seccomp, no privilege escalation, every capability
  dropped, read-only root filesystem (writable `emptyDir` for `/tmp` only), no service-account token.
  `values.schema.json` rejects values that would weaken these settings.
* NetworkPolicies: default deny for ingress and egress; DNS; ingress controller → api/web/mcp;
  web/mcp → api; api/worker/migrate → PostgreSQL; external destinations only from
  `networkPolicy.externalEgress`.
* Ingress requires a TLS secret (FR-47). SSE and MCP streams are not buffered.
* Secrets come from Kubernetes Secrets; the chart never prints them.

## Sandboxes

The worker does **not** start sandboxes inside the cluster. It drives a dedicated Docker runner host
(`worker.runner.dockerHost`, TLS client certificates in `worker.runner.tlsSecret`) that is isolated
from the control plane. Mounting a node's Docker socket or running privileged pods would violate the
restricted baseline, and a Kubernetes-native sandbox executor is not implemented. Without a runner
host the worker reports `BLOCKED` for every run instead of pretending to execute.

Each worker pod uses its pod name as `BUGCLONE_WORKER_ID`. The sandboxes it starts on the runner host
are labelled with that id, so a replacement pod never adopts or reaps another pod's sandboxes.
`worker.concurrency` sets `BUGCLONE_ORCHESTRATOR_CONCURRENCY`. The startup and liveness probes run
`healthcheck.py worker`, which reads the worker's metrics endpoint on 127.0.0.1:9464 inside the
pod. The default-deny network policy keeps that endpoint private.

## Values

See `values.yaml` (documented inline) and `values.schema.json`. Notable settings:

| Key | Default | Notes |
|---|---|---|
| `config.workflowBackend` | `local` | `temporal` requires `config.temporalAddress` (operator-managed Temporal). |
| `artifacts.backend` | `fs` | `fs` needs a ReadWriteMany volume when pods run on several nodes; `s3` uses `artifacts.s3.*` and secret keys `BUGCLONE_S3_ACCESS_KEY_ID`/`BUGCLONE_S3_SECRET_ACCESS_KEY`. |
| `postgresql.enabled` | `false` | Evaluation only; production uses a managed PostgreSQL with PITR (NFR-19). |
| `migrations.enabled` | `true` | Job runs after install and before each upgrade. |

## Verification

`helm lint` and `helm template` run in CI and in the Docker-marked contract tests
(`tests/contract/test_infrastructure.py`) through the pinned `alpine/helm:3.22.2` image.
