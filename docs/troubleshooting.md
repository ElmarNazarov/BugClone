# Troubleshooting

Start with `bugclone doctor --json`: each check reports `ok`, `warning` or `blocked` with a
remediation. When you ask for help, include the `request_id` from error responses and the output
of `doctor` — never tokens, `.env` files or raw evidence.

## Installation and host

### Docker is not running or not reachable

Symptoms: `doctor` reports `docker: blocked`, commands exit with code 13.

* Windows and macOS: start Docker Desktop and wait until `docker version` shows a server.
* Linux: `sudo systemctl start docker`; make sure your user is in the `docker` group and log in
  again.
* If `DOCKER_HOST` is set, check that it points to the intended daemon.

### Ports 7460–7462 are in use

`bugclone up` fails with "port is already allocated". Find the process (`netstat -ano` on Windows,
`lsof -i :7460` on macOS and Linux) and stop it, or set `BUGCLONE_API_PORT`, `BUGCLONE_WEB_PORT`
and `BUGCLONE_MCP_PORT` in the Compose `.env` file and `BUGCLONE_API_URL` for clients.

### The worker cannot access the Docker socket

Symptoms: runs fail in `PROVISIONING` with `INFRA_ERROR`, worker logs mention permission denied on
`/var/run/docker.sock`. `just up` detects the socket's group on Linux. If you start the stack with
plain `docker compose`, set `BUGCLONE_DOCKER_GID` to that group ID
(`stat -c %g /var/run/docker.sock`) in the Compose `.env` file and restart the stack. Docker
Desktop usually works with the default.

### Windows Application Control

On hosts with Windows Application Control (WDAC) policies, Python may fail with
`DLL load failed ... Application Control policy has blocked this file`, or executables in the
virtual environment such as `pytest.exe` are refused (OS error 4551). Known cases and workarounds:

* Run tools as modules: `uv run python -m pytest` instead of `uv run pytest`.
* SQLAlchemy 2.1 Cython extensions are blocked; the workspace pins `sqlalchemy<2.1`.
* `temporalio` (Rust bridge) is blocked; use `BUGCLONE_WORKFLOW_BACKEND=local` on the host — the
  Temporal worker runs inside Linux containers.
* `psycopg[binary]` is blocked; the host uses `asyncpg`.
* `hypothesis>=6.156` native extensions are blocked; the workspace pins an earlier version.

Everything that runs inside containers is unaffected.

### Git Bash rewrites paths in Docker commands

In Git Bash on Windows, arguments like `/charts` are converted to Windows paths. Prefix the
command with `MSYS_NO_PATHCONV=1` and use `$(pwd -W)` for bind mounts.

### Garbled characters in the Windows console

BugClone writes UTF-8. Use Windows Terminal, or run `chcp 65001` in older consoles; `--json`
output is always UTF-8.

## Runs

### The run stays in `WAITING_APPROVAL`

Launching a plan, using reference data, enabling egress and exporting all need a human decision.
Run `bugclone approval list --case <case-id>` and `bugclone approval review <approval-id>`.
Approvals expire; an expired approval must be requested again. Agents and service tokens can never
approve.

### Verdict `NEEDS_INPUT`

BugClone does not guess missing facts. `bugclone status <run-id> --json` lists the questions —
typically the expected behaviour, a source revision, a login for a synthetic actor, or an API
operation it could not identify. Update the case and start a new run.

### `INFRA_ERROR`, `FAILED` or exit code 13

These are environment problems, not evidence about the bug:

* image pull or build failed — check network access to your registry or dependency proxy and
  rebuild with `scripts/dev/build_images.py`;
* the application's health check never passed — check the AppSpec health check and the
  application's logs in the run report;
* not enough memory or disk — see `doctor`, free space with `bugclone gc --dry-run`;
* the engine binary is missing — set `BUGCLONE_ENGINE_BIN` or build it with `just build-engine`.

### Run denied with `POLICY_DENIED` or exit code 14

The launch request violated the sandbox policy (for example a host mount, privileged mode or an
egress destination that is not allowed), or the `hardened` profile was requested and gVisor is not
available. BugClone never falls back to a weaker profile silently. Install and register `runsc`
on the runner host, or approve a profile change (`CHANGE_ISOLATION_PROFILE`).

### `FLAKY` or `CANDIDATE` instead of `VERIFIED_REPRODUCTION`

Strict verification needs 3 of 3 matching fresh runs and a passing negative control. Races,
time-dependent behaviour and shared external state make signatures inconsistent. Use
`bugclone experiment run` to measure the failure rate under controlled variations, or make the
scenario deterministic (fixed clock, seeded data) and run again.

### Export blocked by the privacy gate

The gate found something it could not prove safe (`BLOCKED` or `NEEDS_REVIEW`). The privacy report
lists the files and finding types (never the values). Remove the evidence from the case, replace it
with synthetic material, or have an Owner review it. A verified run keeps its verdict even when
export is blocked.

### Orphaned sandboxes after a crash

Sandboxes carry `org.bugclone.*` labels and a time-to-live; the reaper removes them after the TTL.
`bugclone gc --dry-run` shows what would be removed. Do not delete `bc-*` containers or networks of
running jobs by hand.

## Capsules and replay

### Replay reports an incompatible environment

`SOURCE_REFERENCE` capsules need access to the exact source revision; pinned images must be
available or pullable. `bugclone capsule inspect` lists the requirements before anything runs.

### Checksum or signature mismatch

The capsule was modified or truncated. Do not run it; obtain a fresh copy from the exporting
project. A valid signature only identifies the exporter; BugClone always recomputes the hashes.

## Team deployments

### OIDC tokens are rejected

Check that `BUGCLONE_OIDC_ISSUER` matches the token's `iss` exactly (including trailing slashes),
that the audience matches `BUGCLONE_OIDC_AUDIENCE`, that the API can reach the JWKS URL (Helm:
`networkPolicy.externalEgress`), and that server clocks are synchronized.

### Helm install fails pod admission

The chart targets the restricted Pod Security Standard. Custom values that add capabilities, run
as root or mount host paths are rejected by `values.schema.json` or by the admission controller.
Keep `podSecurityContext` and `containerSecurityContext` at their defaults.

### Worker reports runs as blocked in Kubernetes

`worker.runner.dockerHost` is empty or unreachable. Configure a dedicated runner host with TLS
client certificates (see the [operator guide](operator-guide.md#kubernetes-with-helm)) and allow it
in `networkPolicy.externalEgress`.

### Dashboards are empty

Telemetry is off by default. Set `BUGCLONE_TELEMETRY=local` and the `OTEL_*` exporter variables,
start the observability overlay and check the "Telemetry pipeline" panel and the
`BugCloneTelemetryPipelineDown` alert.
