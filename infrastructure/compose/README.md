# infrastructure/compose — Docker Compose profiles

| File | Purpose |
|---|---|
| `compose.local.yaml` | Single-user stack: `metadata-db` (PostgreSQL 16), `migrate`, `api` (7460), `worker`, `web` (7461), optional `mcp` profile (7462). All ports bind to **127.0.0.1**. |
| `compose.team.yaml` | Overlay: Temporal (`temporal`, `temporal-db`, `temporal-ui` on 127.0.0.1:8233), Caddy TLS reverse proxy on 80/443, OIDC settings, required secrets. |
| `compose.observability.yaml` | Overlay: OpenTelemetry Collector, Prometheus (127.0.0.1:9090), Grafana (127.0.0.1:3000) with provisioned dashboards. |
| `otel-collector.yaml` | Collector pipeline with attribute redaction and local-only exporters. |
| `.env.example`, `team.env.example` | Documented variables; copies with real values must stay out of Git. |

```sh
just build-images                                   # bugclone/{api,worker,web,mcp,runner,browser-runner}:dev
docker compose -f infrastructure/compose/compose.local.yaml up -d
docker compose -f infrastructure/compose/compose.local.yaml -f infrastructure/compose/compose.observability.yaml up -d
docker compose --env-file /etc/bugclone/team.env \
  -f infrastructure/compose/compose.local.yaml -f infrastructure/compose/compose.team.yaml up -d
```

## Trusted-local risk: the Docker socket

The worker creates sandboxes through the Docker daemon, so `compose.local.yaml` mounts
`/var/run/docker.sock` into the **worker service only**. Anyone who can execute code in the worker
container can control the host's Docker daemon, which is equivalent to root on the daemon host.
This is acceptable only for a single user on their own workstation, which is why:

* no other service (API, web, MCP, database, sandboxes) ever receives the socket — enforced by
  `tests/contract/test_infrastructure.py`;
* every published port binds to 127.0.0.1;
* the worker runs as an unprivileged user with all capabilities dropped and `no-new-privileges`,
  with only the socket's group added (`BUGCLONE_DOCKER_GID`).

For shared servers use the team overlay and point the worker at a **dedicated runner host** with
`DOCKER_HOST=tcp://runner-host:2376` and TLS client certificates instead of the local socket
(see `docs/operator-guide.md`).

## File exchange with sandboxes

Inside a container the worker's `BUGCLONE_HOME` is the named volume `bugclone-home`
(`BUGCLONE_HOME_VOLUME`). Host bind paths of the worker container are not valid on the Docker daemon
host, so the runner exchanges plan and receipt files through that named volume or `docker cp`.

## Requirements

Docker Engine 24+ or Docker Desktop 4.30+ with Compose v2.24+ (`!reset` merge tag, `service_completed_successfully`).
