# infrastructure/compose — Docker Compose profiles

| File | Purpose |
|---|---|
| `compose.local.yaml` | Single-user stack: `metadata-db` (PostgreSQL 16), `migrate` (one-shot bootstrap), `api` (7460), `worker`, `web` (7461), `mcp` (7462). All ports bind to **127.0.0.1**. |
| `compose.team.yaml` | Overlay: Temporal (`temporal`, `temporal-db`, `temporal-ui` on 127.0.0.1:8233), Caddy TLS reverse proxy on 80/443, OIDC settings, required secrets. |
| `compose.observability.yaml` | Overlay: OpenTelemetry Collector, Prometheus (127.0.0.1:9090) scraping the worker's GAP-03 metrics (`worker:9464`), Grafana (127.0.0.1:3000) with provisioned dashboards. |
| `otel-collector.yaml` | Collector pipeline with attribute redaction and local-only exporters. |
| `.env.example`, `team.env.example` | Documented variables; copies with real values must stay out of Git. |

```sh
just build-images                 # bugclone/{engine,runner,browser-runner,api,worker,web,mcp}:dev
just up                           # compose up -d --wait, then a personal CLI token in {BUGCLONE_HOME}/token
just demo --yes                   # the Demo Order System from report to verified fix
just down                         # stop; `just down --volumes` also deletes the data
GF_ADMIN_PASSWORD=... just up --observability
docker compose --env-file /etc/bugclone/team.env \
  -f infrastructure/compose/compose.local.yaml -f infrastructure/compose/compose.team.yaml up -d --wait
```

`up --wait` returns once every long-running service is healthy:

* `api`: `/healthz` answers 200;
* `worker`: its metrics registry answers on 127.0.0.1:9464 inside the container;
* `mcp`: `/mcp` answers below 500;
* `web`: `/` answers below 500.

`migrate` runs `python -m bugclone_api bootstrap` once. It applies the migrations, creates the
signing key and writes the bootstrap token to the `bugclone-home` volume. It never prints the
token.

The bootstrap token is accepted only from loopback clients of the API. `just up` therefore mints a
revocable personal operator token inside the API container (`scripts/dev/stack.py`) for the CLI,
the SDK and the demo.

## Several stacks on one host

Networks and volumes have no fixed names, so a project name (`--project-name`, or `-p` with
`docker compose`) gives each stack its own database, home volume and network. The published ports
come from `BUGCLONE_API_PORT`, `BUGCLONE_WEB_PORT`, `BUGCLONE_MCP_PORT`, `BUGCLONE_PROMETHEUS_PORT`
and `BUGCLONE_GRAFANA_PORT`, which default to 7460, 7461, 7462, 9090 and 3000. Set a variable to an
empty value to get an ephemeral loopback port (`stack.py --ephemeral-ports` sets all of them), then
read the real port with `docker compose port`. `BUGCLONE_WORKER_ID` labels the worker's sandboxes,
so `stack.py down` removes exactly the sandboxes of that stack. The end-to-end tests
(`tests/e2e`) run as `bctest-stack-<random>` next to a developer stack.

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

Inside a container the worker's `BUGCLONE_HOME` is the named volume `bugclone-home`, which it shares
with `api` and `migrate`. Host bind paths of the worker container are not valid on the Docker daemon
host, so the runner copies plan and receipt files into and out of sandboxes with `docker cp`.

## Metrics

The worker serves the GAP-03 metrics (`bugclone_runs_total`, `bugclone_queue_depth`,
`bugclone_worker_heartbeat_age_seconds`, ...) on port 9464. Without the observability overlay it
binds to 127.0.0.1 inside its container, so only the healthcheck reads it. The overlay binds it to
the compose network and Prometheus scrapes `worker:9464`. The API's `/metrics` requires a token
with the `workers:admin` scope and is not scraped, so that the overlay does not weaken API
authentication.

## Requirements

Docker Engine 24+ or Docker Desktop 4.30+ with Compose v2.24+ (`!reset` merge tag, `service_completed_successfully`).
