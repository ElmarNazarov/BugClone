# infrastructure/compose — Docker Compose profiles

| File | Purpose |
|---|---|
| `compose.local.yaml` | Single-user stack: `metadata-db` (PostgreSQL 16), `migrate` (one-shot bootstrap), `api` (7460), `worker`, `web` (7461), `mcp` (7462). All ports bind to **127.0.0.1**. |
| `compose.release.yaml` | Quick install: the `compose.local.yaml` stack from the published images, every BugClone image pinned by version tag and digest in `x-bugclone-images`; no build contexts and no file of the repository (only the worker's Docker socket is mounted). Downloaded and verified by `scripts/install/install.sh`; re-pinned after every release by `scripts/dev/pin_release_compose.py`. See [Install from the released images](../../docs/getting-started.md#install-from-the-released-images). |
| `compose.team.yaml` | Overlay: Temporal (`temporal`, `temporal-db`, `temporal-ui` on 127.0.0.1:8233), Caddy TLS reverse proxy on 80/443, OIDC settings, required secrets. |
| `compose.observability.yaml` | Overlay: OpenTelemetry Collector, Prometheus (127.0.0.1:9090) scraping the worker's GAP-03 metrics (`worker:9464`) and the API's `/metrics` with a dedicated token, Grafana (127.0.0.1:3000) with provisioned dashboards. |
| `compose.backup.yaml` | Overlay: the production-grade backup profile (Master §19.7 RPO ≤ 15 min). A `backup` service in the stack's own `postgres:16.16-alpine` image writes a `pg_dump` snapshot and a tar of the home volume at start and every `BUGCLONE_BACKUP_INTERVAL_SECONDS` (default 300) to the `bugclone-backups` volume; a one-off `restore` service (profile `restore`). See [docs/operations/backup-restore.md](../../docs/operations/backup-restore.md#production-grade-backup-profile). |
| `compose.small.yaml` | Overlay for the NFR-01 small host profile: every service on four CPU threads (`BUGCLONE_SMALL_CPUSET`, default `0-3`), memory limits that add up to 5.25 GiB, one job at a time. `just up --small`. |
| `otel-collector.yaml` | Collector pipeline with attribute redaction and local-only exporters. |
| `.env.example`, `team.env.example` | Documented variables; copies with real values must stay out of Git. |

```sh
just build-images                 # bugclone/{engine,runner,browser-runner,api,worker,web,mcp}:dev
just up                           # compose up -d --wait, then a personal CLI token in {BUGCLONE_HOME}/token
just demo --yes                   # the Demo Order System from report to verified fix
just down                         # stop; `just down --volumes` also deletes the data
GF_ADMIN_PASSWORD=... just up --observability
just up --small                   # four CPU threads and memory limits (just small-profile measures it)
docker compose --env-file /etc/bugclone/team.env \
  -f infrastructure/compose/compose.local.yaml -f infrastructure/compose/compose.team.yaml up -d --wait
```

The API container runs two uvicorn worker processes (`BUGCLONE_API_WORKERS`, default 2) that share
their rate-limit buckets through the metadata database (`BUGCLONE_RATE_LIMIT_BACKEND=database`);
`BUGCLONE_API_WORKERS=1` gives one process.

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
the compose network and Prometheus scrapes `worker:9464`.

The API's `/metrics` is scraped by the job `bugclone-api` (`infrastructure/prometheus/api-scrape.yml`,
loaded through `scrape_config_files`) with a dedicated bearer token: `stack.py up --observability`
creates a random token in `{BUGCLONE_HOME}/stack/<project>/metrics-scrape-token` (mode 0600, never
printed) and passes its value to the API and Prometheus as `BUGCLONE_METRICS_TOKEN`. Prometheus
writes it to a private tmpfs file and uses it as `credentials_file`. The token grants nothing but
`GET /metrics`. Without the variable Prometheus presents an empty credential and the target reports
down with 401, so the overlay never weakens API authentication. Started with `docker compose`
directly, set the variable yourself. The API accepts the token once wave4/api implements
INTERFACES 8; until then the target reports down with 401 (`tests/e2e/test_observability_e2e.py`
skips that check with this reason).

## Team overlay

`compose.team.yaml` needs an env file with the values `team.env.example` lists. The worker runs
`temporal-worker` and polls the namespace `bugclone` (`BUGCLONE_TEMPORAL_NAMESPACE`). Temporal runs as
`temporalio/server` 1.31.7 (pinned by tag and index digest); the one-shot `temporalio/admin-tools` jobs of the same release `temporal-schema` (schemas) and
`temporal-namespace` (namespace registration) replace the discontinued `temporalio/auto-setup` image,
and the server reads its empty dynamic configuration from `temporal-dynamicconfig.yaml`. `stack.py`'s `Stack(team=True, env_file=..., extra_files=...)`
drives it from tests: `tests/e2e/test_team_e2e.py` runs the overlay live with a test-only override
(ephemeral loopback ports for Caddy and the Temporal UI, a pinned Dex as OIDC provider).

## Third-party images

Every image that BugClone does not build (`postgres`, `caddy`, `temporalio/*`, `grafana/grafana`,
`prom/prometheus`, `otel/opentelemetry-collector-contrib`) is pinned by tag and index digest, one pin
per image across the Compose files; the Helm chart's `postgresql.image` and the Docker-marked tests use
the same pins (`tests/contract/test_image_contents.py`). Re-pin with
`docker buildx imagetools inspect <image>:<tag>`; the policy and the current pins are in
[docs/operations/third-party-images.md](../../docs/operations/third-party-images.md).

## Decisions

1. **Small profile as an overlay.** NFR-01's small host (4 threads, 16 GiB) is emulated with
   `cpuset` and `mem_limit` on every service instead of a separate stack file, so the services stay
   identical to the local stack. Sandboxes are created by the worker, not by compose; the
   measurement script (`scripts/dev/small_profile.py`) pins them to the same threads with
   `docker update --cpuset-cpus`. Image builds run inside the daemon (BuildKit) and cannot be pinned.
2. **One job at a time on the small profile** (`BUGCLONE_ORCHESTRATOR_CONCURRENCY=1`), as the
   getting-started guide promises for that profile.
3. **Dedicated metrics scrape token** instead of an admin token in Prometheus: Prometheus' config is
   readable by anyone with access to the observability network, so the credential it holds must not
   authorize anything else (INTERFACES 8).
4. **MCP command is explicit** (`serve --transport streamable-http --host 0.0.0.0 --port 7462`), as
   `mcp/server/README.md` documents for Compose, so an image default change cannot silently switch
   the transport.
5. **Grafana has a healthcheck** so `up --wait` returns only after its database migration; before,
   the first API call could see a connection reset.

## Requirements

Docker Engine 24+ or Docker Desktop 4.30+ with Compose v2.24+ (`!reset` merge tag, `service_completed_successfully`).
