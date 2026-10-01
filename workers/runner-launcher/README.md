# bugclone-runner (`workers/runner-launcher`)

The Runner Launcher compiles an `AppSpec` into a safe `LaunchManifest`, provisions a disposable
sandbox for it, loads synthetic data, executes the approved test plan and always cleans up. It
implements `bugclone_domain.protocols.Runner` (implementation guide §6, `bugclone_runner`).

It depends only on `bugclone-domain` plus `pydantic`, `httpx` and `pyyaml`. `psycopg[binary]` is
an optional `sandbox` extra installed only in the runner image. The host never imports it:
Windows Application Control blocks its native wheel there.

## Public API

| Entry point | Purpose |
|---|---|
| `validate_compose_policy(compose) -> PolicyDecision` | FR-11/T-05 denials with typed `PolicyRule` codes |
| `analyze_compose(compose, *, compose_dir=".", limits=None) -> ComposePolicyReport` | Decision, warnings (missing limits auto-filled, floating tags, fixed container names) and the normalized document |
| `compile_launch_manifest(app, *, project_id, run_id, policy, granted, now=None) -> (LaunchManifest, PolicyDecision)` | Limits from `ProjectPolicy`, isolated network, ownership labels, `expires_at`, build egress only with `ENABLE_DEPENDENCY_EGRESS` |
| `validate_launch_manifest(manifest) -> PolicyDecision` | Re-check before provisioning (manifests may be stored and reloaded) |
| `DockerRunner(*, home, executor_id="local-docker", runner_image=..., browser_image=..., ...)` | Local Docker Compose v2 sandboxes |
| `KubernetesRunner(*, home, executor_id="kubernetes", kubectl=None, context=None, runtime_class=None, ...)` | Cluster profile: namespace per sandbox |
| `python -m bugclone_runner.sandbox_exec --plan --context --out` | In-sandbox executor (runner image entrypoint) |
| `python -m bugclone_runner.probe --spec <json>` | HTTP/TCP health probe run from inside the sandbox network |
| `python -m bugclone_runner images build [--tag] [--no-cache] [--dry-run]` | Builds `bugclone/runner:dev` from the repository root |
| `python -m bugclone_runner preflight [--backend docker\|kubernetes]` | Capability report as JSON |
| `python -m bugclone_runner reap [--executor-id ID]` | Cleans expired sandboxes of one executor |

Runner methods (both backends) follow the guide:

- `preflight`
- `provision(manifest, lease, *, snapshot_dir=None)`
- `reset_database`
- `load_fixture_sql`
- `introspect_postgres`
- `execute`
- `execute_plan`
- `collect_logs`
- `cleanup`
- `reap_expired`
- `renew_lease`
- `runtime_ref`

Configuration: `BUGCLONE_HOME` (default `~/.bugclone`), `BUGCLONE_RUNNER_IMAGE` and
`BUGCLONE_BROWSER_IMAGE`.

## Sandbox model (Docker)

- One compose project `bc-<runtime8>` per sandbox. `runtime8` is the last 8 hex digits of the UUIDv7,
  because the leading digits are a timestamp. The compose file is generated in
  `{BUGCLONE_HOME}/sandboxes/<runtime_id>/compose.yaml` and is itself checked with
  `analyze_compose`.
- Each sandbox has its own network `bc-<runtime8>-net` with `internal: true`, so it has no egress
  and no route to the host.
  - No published ports, no host paths and no Docker socket.
  - Volumes are named, sandbox-scoped, and removed with `down -v`.
- Every container, network, volume and built image carries the labels `org.bugclone.runtime_id`,
  `run_id`, `project_id`, `expires_at` (epoch seconds), `executor_id`, `manifest_id`, `profile`,
  `role` and `service`.
- Target services:
  - `cpus`/`mem_limit`/`memswap_limit`/`pids_limit` come from an even split of the manifest budget.
  - `no-new-privileges:true`, `cap_drop: [NET_RAW, MKNOD, AUDIT_WRITE, SETFCAP]`, `restart: "no"`,
    capped json-file logs.
  - The `runsc` runtime is used for the hardened profile. Without `runsc` provisioning fails with
    `PolicyDeniedError` and never falls back.
- Builds:
  - The service's build context is copied from the snapshot into the sandbox directory.
  - The copy drops `.git`, `.env*`, SSH/cloud/registry credentials, key and keystore files, and
    symlinks that leave the context.
  - Builds run `docker build --network none` unless the manifest has `build_egress_allowed`.
- Executors are separate containers that join the sandbox network:
  - Runner image hardening: `--cap-drop ALL`, `no-new-privileges`, read-only root FS, `noexec`
    tmpfs `/tmp`, uid 10001, memory/cpu/pids limits.
  - Input delivery: the plan and context are copied with `docker cp` (a tar on stdin) into the
    *created, not yet started* container's anonymous `/in` volume.
  - Output: the receipt is copied back out of `/out`. Nothing is bind-mounted.
  - UI items go to the browser-runner container under the same file contract:
    - in: `/in/ui-plan.json`
    - out: `/out/ui-result.json` plus `/out/artifacts`
    - A screenshot becomes an evidence ref only if its bytes match the declared sha256.
  - `ApprovedCommand` actions run with `docker compose exec -T` in the named service. They are
    wrapped in `timeout -s KILL` when the image provides it.
  - Segments run in plan order: consecutive actions of the same executor kind form one segment, and
    variables flow from segment to segment.
  - All parts are merged into one bounded `ExecutionReceipt`.
- Database access goes through `docker compose exec -T db psql -X -f - --single-transaction` with
  `ON_ERROR_STOP`, and the SQL is sent on stdin.
  - Fixture loads run in one transaction with `SET CONSTRAINTS ALL DEFERRED` and report exact
    per-table row counts.
  - Errors are reported as SQLSTATE and line only (`VERBOSITY sqlstate`), never values.
- Cleanup, on every terminal path including failed provisioning:
  1. Remove the executor containers by label.
  2. Run `compose down --volumes --remove-orphans`.
  3. Remove the networks, volumes and images by label.
  4. Verify that nothing is left.
  5. Remove local state; a `cleanup.json` tombstone and the bounded logs are kept for 7 days.
  - If the engine is unreachable, the `CleanupReceipt` says `manual_cleanup_required`.
- The reaper cleans resources whose `org.bugclone.expires_at` has passed, but only those of its own
  `executor_id`.

## Runner image

`infrastructure/runner-images/runner/Dockerfile` builds with the repository root as context.
`Dockerfile.dockerignore` admits only the domain and runner sources and `constraints.txt`.
- Base image: pinned `python:3.12.12-slim-bookworm`, multi-stage, with a venv and pinned
  dependencies.
- Runs as uid/gid 10001. `/in` and `/out` are pre-owned by 10001, so anonymous volumes inherit
  that ownership.
- Entrypoint: `python -m bugclone_runner.sandbox_exec`.

Build it with `uv run python -m bugclone_runner images build` (tag `bugclone/runner:dev`). The Docker
tests rebuild it once per session from the current sources.

## Tests

```
uv run pytest workers/runner-launcher                 # everything (Docker tests skip without an engine)
uv run pytest workers/runner-launcher -m "not docker" # unit tests only
```

- Docker tests are marked `docker` and `integration`. Each test uses a unique `bctest-` executor id
  and force-removes everything carrying that label.
- They cover:
  - provisioning `postgres:16.16-alpine` plus a stdlib HTTP service built from
    `tests/fixtures/app` (build context sanitization asserted in its Dockerfile, T-31)
  - no egress: a sink on the default bridge sees zero sandbox requests (T-06, NFR-23)
  - health checks
  - database reset, load and introspection
  - plan execution covering HTTP, SQL, commands (including timeout) and UI, with a merged receipt
  - the browser I/O contract, via a stand-in image
  - two-sandbox isolation (FR-12)
  - cleanup leaves nothing behind (NFR-13)
  - the reaper
  - a crashing service reports UNHEALTHY (FR-14)
  - a malicious build has no network
  - hardened without runsc is denied
- The live Kubernetes test is marked `integration` and skips without a reachable cluster.

## Decisions

1. `validate_compose_policy` returns only the `PolicyDecision` (the guide signature). Warnings and the
   normalized document (auto-filled `mem_limit`/`cpus`/`pids_limit`, `container_name` removed)
   come from `analyze_compose`.
2. Floating tags (`latest` or untagged) only *warn* in compose analysis but are *denied* in
   launch manifests (FR-17 reproducibility: manifests need pinned tags or digests).
3. `network_mode: bridge|default` and unknown modes are denied (the default bridge has egress).
   `none` and `service:<name>` are allowed.
4. Denied as credential propagation:
   - environment pass-through (`KEY` without value) and `${VAR}` interpolation in `environment`,
     build args, `secrets`/`configs` sourced from the host environment
   - build `ssh`/`secrets`
5. The manifest's resource budget is split evenly between services: Compose has no per-project
   cgroup.
6. Execution egress (`runtime.allow_egress`) is refused by `DockerRunner` with `PolicyDeniedError`
   instead of being silently granted: no egress proxy exists to enforce an allowlist.
7. Approved build egress (`ENABLE_DEPENDENCY_EGRESS`) uses the default build network for that
   build only.
8. Injected env values (`env_keys`):
   - They are derived per runtime by HMAC from a launcher key (`sandboxes/.launcher.key`, created
     0600) and written to per-service env files (`env/<svc>.env`, 0600, `format: raw`). They are
     never stored in state.
   - `DATABASE_URL` is derived from the database service's credentials.
   - A trusted `env_values` provider can supply explicit values.
   - All injected values are redacted from collected logs.
9. Actor credentials come from an `actor_credentials` provider (mapping or callable). A missing
   credential makes the request an observation error (`actor_credentials_missing`); no request is
   sent.
10. Fixture and schema SQL must be plain SQL statements. psql meta-commands (backslash),
    `COPY ... PROGRAM` and transaction control are rejected before anything runs, because psql
    would otherwise interpret them.
11. `load_fixture_sql` returns `{loaded, row_counts, total_rows, duration_ms, sqlstate, error_class,
    line}`. A constraint failure is a normal result (an invalid candidate), not an exception.
12. `introspect_postgres(..., query=None)`:
    - It accepts the datastore adapter's own read-only SELECT. That query runs in
      `BEGIN READ ONLY` with `statement_timeout`, and its rows are returned.
    - Without a query, a built-in catalog query returns rows with a `kind` of column | constraint |
      index | enum | sequence | trigger | extension.
    - An invalid query raises `ValidationFailedError`; an unreachable database raises
      `BackendUnavailableError`.
13. `execute_plan` takes the extra keyword arguments `bodies` (for `body_ref`) and `event_plans`
    (`EventPlanBinding`).
    - Event actions are supported over an HTTP webhook transport: publish, redeliver, delay and
      expect with polling.
    - Other protocols and steps (drop, reorder, restart_consumer) are honest infra errors.
14. `execute(runtime_id, ApprovedTestPlan, limits)` refuses a plan approved for a different
    `app_spec_hash` (`PolicyDeniedError`).
15. An unhealthy start returns `RuntimeRef(status=UNHEALTHY)` and keeps the sandbox for log
    collection. Execution then yields an infra receipt (`sandbox_not_ready`), never a result.
    Startup failures (build or `compose up`) clean up and raise typed errors.
16. HTTP/TCP health checks run inside the sandbox network from a short-lived runner-image probe
    container. Engine-specific checks (`pg_isready` over TCP, `redis-cli`, `mysqladmin`, `mongosh`,
    custom argv) run via `compose exec`. Service exits are detected while waiting.
17. The browser container is not read-only, because Chromium needs a writable profile. It still
    runs with `--cap-drop ALL`, `no-new-privileges`, limits and a 512 MiB `/dev/shm`.
18. The reaper scope is restricted to the runner's own `executor_id`, so foreign sandboxes and
    unlabelled resources are never touched.
19. The cluster profile:
    - runs prebuilt pinned images only (builds are a policy violation there)
    - delivers plan and context through a per-execution Secret mounted at `/in`
    - reads the receipt from Job logs (`--out -`, marker-delimited)
    - reports UI items as unavailable, because Job file outputs cannot be retrieved

## Contract gaps

- `PolicyViolation` has no severity. Compose warnings therefore come from `analyze_compose` as a
  separate list (`ComposePolicyReport.warnings`) and reuse `PolicyViolation`.
- The `Runner` protocol has no `snapshot_dir`. `DockerRunner.provision` accepts it as a keyword, as
  the guide says, and requires it for manifests with `build_context_ref`.
- No domain model exists for introspection rows. The built-in rows use the `kind` discriminator
  documented above until `bugclone_datastores` defines its row contract (its `introspection_query()`
  can be passed as `query`).
- No domain contract exists for execution-time env values or actor credentials. Local equivalents
  are `EnvValueSource` / `ActorCredentialSource` (`bugclone_runner.envs`) and `SandboxContext`
  (`bugclone_runner.context`, the `/in/context.json` schema).
- `EventPlan` has no transport binding. `EventPlanBinding` / `HttpEventTransport` are local models.
- The load-result shape of `load_fixture_sql` is a plain dict (see Decision 11); there is no domain
  model.

## Known limitations

- On Windows hosts:
  - The `0600` mode on the launcher key and env files is only advisory; NTFS ACLs of the user
    profile apply.
  - Symlink tests run only where symlinks can be created.
- `disk_mib` is not enforced by local Docker (`resource_usage.disk_enforced = False`); the
  Kubernetes profile enforces it via `ephemeral-storage`.
- No egress allowlist proxy exists:
  - Execution egress is refused rather than allowlisted.
  - Approved build egress is not restricted to `ProjectPolicy.build_egress_allowlist`.
- A rootful Docker engine is reported as `experimental` for untrusted code. The hardened profile
  needs `runsc`, which this host does not have (preflight reports BLOCKED with remediation).
- Kubernetes:
  - NetworkPolicy isolation depends on the cluster CNI (reported as `experimental`).
  - The live test was skipped here: no cluster was reachable.
  - The cluster profile does not support UI items.
- The `bugclone/browser-runner:dev` image is owned by another package. Without it, UI items yield
  `browser_image_missing` observations and infra errors. The contract is tested with a stand-in
  image.
- `timeout -s KILL` is used only when the service image provides `timeout`. Otherwise a timed-out
  `compose exec` client is killed, and the receipt notes `command_may_still_run:<id>`.
