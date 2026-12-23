# bugclone-runner (`workers/runner-launcher`)

The Runner Launcher compiles an `AppSpec` into a safe `LaunchManifest`, provisions a disposable
sandbox for it, loads synthetic data, executes the approved test plan and always cleans up. It
implements `bugclone_domain.protocols.Runner` (implementation guide §6, `bugclone_runner`).

It depends only on `bugclone-domain` plus `pydantic`, `httpx` and `pyyaml`. `psycopg[binary]` is
an optional `sandbox` extra installed only in the runner image. The host never imports it:
Windows Application Control blocks its native wheel there. The optional `host` extra
(`bugclone-datastores`, `bugclone-adapter-sdk`) adds seed-plan rendering and `bugclone.app.yaml`
auth declarations on the launcher host; both are imported lazily and their absence is a typed
`UnsupportedError` / `ValidationFailedError` with remediation.

## Public API

| Entry point | Purpose |
|---|---|
| `validate_compose_policy(compose) -> PolicyDecision` | FR-11/T-05 denials with typed `PolicyRule` codes |
| `analyze_compose(compose, *, compose_dir=".", limits=None) -> ComposePolicyReport` | Decision, warnings (missing limits auto-filled, floating tags, fixed container names) and the normalized document |
| `compile_launch_manifest(app, *, project_id, run_id, policy, granted, now=None) -> (LaunchManifest, PolicyDecision)` | Limits from `ProjectPolicy`, isolated network, ownership labels, `expires_at`, build egress only with `ENABLE_DEPENDENCY_EGRESS` |
| `validate_launch_manifest(manifest) -> PolicyDecision` | Re-check before provisioning (manifests may be stored and reloaded) |
| `DockerRunner(*, home, executor_id="local-docker", runner_image=..., browser_image=..., artifact_sink=None, ...)` | Local Docker Compose v2 sandboxes; `artifact_sink` stores verified browser screenshots |
| `artifact_store_sink(store, *, classification=PROJECT_SANITIZED) -> ArtifactSink` (`bugclone_runner.evidence`) | Adapts a `bugclone_artifacts` store (`put_bytes`) to the sink; refs are `artifact:<artifact_id>` |
| `AuthDeclaration` / `TokenVault` / `parse_token_map` (`bugclone_runner.auth`) | App auth declaration (from `bugclone.app.yaml`), in-memory per-sandbox token store, validated issue-command output |
| `LABEL_MANAGED` (`io.bugclone.managed`) (`bugclone_runner.constants`) | Set to `true` on every Docker resource next to the `org.bugclone.*` labels |
| `KubernetesRunner(*, home, executor_id="kubernetes", kubectl=None, context=None, runtime_class=None, node_selector=None, tolerations=None, ...)` | Cluster profile: namespace per sandbox; `node_selector`/`tolerations` pin sandbox pods and executor Jobs to dedicated nodes |
| `python -m bugclone_runner.sandbox_exec --plan --context --out` | In-sandbox executor (runner image entrypoint) |
| `python -m bugclone_runner.probe --spec <json>` | HTTP/TCP health probe run from inside the sandbox network |
| `python -m bugclone_runner images build [--image runner\|fault-proxy] [--tag] [--no-cache] [--dry-run]` | Builds `bugclone/runner:dev` or `bugclone/fault-proxy:dev` from the repository root |
| `DockerRunner.attach_fault_proxy(runtime_id, profile) -> FaultProxyHandle` (`bugclone_runner.fault_proxies`) | FP-14: places the sandbox fault proxy in front of `profile.target_service`; the handle has `begin_attempt(n)`, `async events() -> list[FaultEvent]`, `event_log()` and `async detach() -> FaultEventLog` |
| `DockerRunner.fault_proxy(runtime_id, service)` / `fault_proxies(runtime_id)` | Handles of the proxies attached to a sandbox (also the ones from `LaunchManifest.fault_proxies`) |
| `DockerRunner.browser_engines(refresh=False) -> EngineReport` (`bugclone_runner.browser_engines`) | FP-07: probes the browser-runner image once per image id; per engine `available`, exact `version`, pinned `expected_version` / `version_matches`, `font_profile`, `image_digest`, `blocked_reason()` |
| `DockerRunner.image_present(ref)` / `image_digest(ref)` | Local image lookup (never pulls) and the registry digest of a local image, `None` when the engine has none |
| `python -m bugclone_runner preflight [--backend docker\|kubernetes]` | Capability report as JSON |
| `python -m bugclone_runner reap [--executor-id ID]` | Cleans expired sandboxes of one executor |

Runner methods (both backends) follow the guide:

- `preflight`
- `provision(manifest, lease, *, snapshot_dir=None)`
- `reset_database`
- `load_fixture_sql` (detects seed scripts with their own `BEGIN`/`COMMIT`)
- `load_seed_plan(runtime_id, plan, *, fixture, schema_sql=None, dataset_schema=None, database=None, reset=None, timeout_s=600)`:
  loads an app adapter `SeedPlan` (PostgreSQL, MySQL 8, MongoDB) through `bugclone_datastores`,
  and Redis / Valkey seeds (`redis_commands` or a `bugclone.redis-fixture.v1` document, FP-13)
- `issue_actor_tokens(runtime_id, auth=None) -> list[str]`: runs the app's token-issue command and
  keeps the tokens in memory (returns account ids only). Without `auth` it uses the sandbox
  manifest's `auth` (copied from `AppSpec.auth`)
- `resolve_actor(runtime_id, actor)`: minted token first, then the static `actor_credentials`
- `introspect_postgres`
- `execute`
- `execute_plan`
- `collect_logs`
- `cleanup`
- `reap_expired`
- `renew_lease` (same lease id; extends the sandbox expiry and its labels, see Decision 24)
- `runtime_ref`

Configuration: `BUGCLONE_HOME` (default `~/.bugclone`), `BUGCLONE_RUNNER_IMAGE`,
`BUGCLONE_BROWSER_IMAGE` and `BUGCLONE_FAULT_PROXY_IMAGE` (default `bugclone/fault-proxy:dev`).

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
  `role` and `service`, plus `io.bugclone.managed=true`. Manifests and compose files may not set
  either prefix themselves (`label_reserved`).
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
    - argv: `--plan /in/ui-plan.json --out /out/ui-result.json --timeout-ms <remaining run time>`
    - uid 10001, read-only root FS, private `/tmp` tmpfs (HOME), 512 MiB `/dev/shm`
    - in: `/in/ui-plan.json` (root-owned, read-only for the runner), with an `actors` map of
      synthetic extra HTTP headers; the copy saved in the sandbox exchange directory is redacted
    - out: `/out/ui-result.json` plus `/out/artifacts`; exit `0` or `2` (result written), any other
      exit is `browser_exit:<code>`
    - A screenshot becomes an evidence ref only if its bytes match the declared sha256. With an
      `artifact_sink` the bytes are stored and the returned ref replaces the runner-local
      `screenshot_ref`; without one the ref is `sha256:<digest>`.
    - `infra.timed_out` / `runner_ok` / `blocked_egress_attempts` and `details[].text_truncated`
      are carried into the receipt.
  - `ApprovedCommand` actions run with `docker compose exec -T` in the named service. They are
    wrapped in `timeout -s KILL` when the image provides it.
  - Segments run in plan order: consecutive actions of the same executor kind form one segment, and
    variables flow from segment to segment.
  - All parts are merged into one bounded `ExecutionReceipt`.
- Database access goes through `docker compose exec -T db psql -X -f - --single-transaction` with
  `ON_ERROR_STOP`, and the SQL is sent on stdin.
  - Fixture loads run in one transaction with `SET CONSTRAINTS ALL DEFERRED` and report exact
    per-table row counts. A script that manages its own transaction (`BEGIN ... setval ...
    COMMIT`, as the demos' `seed.sql` and the datastore-rendered fixtures) runs unwrapped and the
    rows are counted in a separate read-only session.
  - Errors are reported as SQLSTATE and line only (`VERBOSITY sqlstate`), never values.
- Seed plans (`load_seed_plan`):
  - PostgreSQL: reset with the approved `schema_sql`, then `sql` plans run as-is and
    `fixture_json` plans are rendered by `PostgresAdapter.render_fixture` (FK-ordered inserts,
    deferred cyclic groups, identity/sequence advancement) against the given dataset schema or the
    one introspected with `PostgresAdapter.introspection_query()`.
  - MySQL 8: `MySQLAdapter.reset_sql(schema)` then the rendered or given SQL through the `mysql`
    client in the service; the password comes from the container env (`MYSQL_PWD`).
  - MongoDB: always reset first (`reset_script`), then the rendered `mongosh` script; credentials
    from the container env.
- Synthetic auth: `issue_actor_tokens` runs the manifest's `auth.issue_command` in its service
  (for warehouse-crm `python -m app.issue_tokens <accounts>`, `APP_TEST_MODE=1` is in the service
  env). The `{account: token}` output is validated, kept only in memory per sandbox, injected as
  `<header>: Bearer <token>` for `HttpRequestSpec.actor` / `UiAction.actor` and redacted from logs
  and receipts. Re-issue after every load: a reset drops the app's token table.
- Cleanup, on every terminal path including failed provisioning:
  1. Remove the executor containers by label.
  2. Run `compose down --volumes --remove-orphans`.
  3. Remove the networks, volumes and images by label.
  4. Verify that nothing is left.
  5. Remove local state; a `cleanup.json` tombstone and the bounded logs are kept for 7 days.
  - If the engine is unreachable, the `CleanupReceipt` says `manual_cleanup_required`.
- The reaper cleans resources whose `org.bugclone.expires_at` has passed, but only those of its own
  `executor_id`.

## Fault proxies (FP-14)

`attach_fault_proxy(runtime_id, profile)` takes a domain `FaultProfile` (or its dict). It compiles
the profile with `bugclone_dependencies.faults.compile_fault_profile` and places the stdlib proxy
of `bugclone_dependencies.sandbox_proxy` in front of exactly `profile.target_service`:

1. The target container is reconnected to the sandbox network under the origin alias
   `bc-origin-<service>`, without its service-name alias. Existing connections survive when the
   engine re-assigns the same address. When it does not, `FaultProxyState.readdressed` records it.
2. A proxy container `<project>-faultproxy-<service>-<hex4>` joins the network with the alias
   `<service>` and listens on the profile's port. It forwards to `bc-origin-<service>:<port>`.
   Every other service therefore reaches the target through the proxy, and nothing else changes.
3. The proxy runs from the locally built, pinned `bugclone/fault-proxy:dev` image
   (`infrastructure/runner-images/fault-proxy`). It is hardened like every executor:
   - no egress (sandbox network only), uid 10001, read-only root FS, a `noexec` tmpfs at `/tmp`
   - `--cap-drop ALL`, `no-new-privileges`, 128 MiB / 0.5 CPU / 64 pids
   - ownership labels with role `fault-proxy`, so `cleanup` and the reaper remove it with the
     sandbox
4. `handle.begin_attempt(n)` marks the attempt that later events belong to. `events()` reads the
   bounded `FaultEventLog` over the proxy's unix control socket (`docker exec`). `detach()` fetches
   the final log, removes the proxy and restores the original aliases. A missing image is an
   `UnsupportedError` with the build command as remediation.

`LaunchManifest.fault_proxies` (approved at compile time) are attached by `provision` after a
healthy start.

## Runner image

`infrastructure/runner-images/runner/Dockerfile` builds with the repository root as context.
`Dockerfile.dockerignore` admits only the domain and runner sources and `constraints.txt`.
- Base image: pinned `python:3.12.16-slim-trixie` (tag and digest), multi-stage, with a venv and pinned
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

- Docker tests are marked `docker` and `integration` (the demo tests also `slow`). Each test uses
  a unique `bctest-` executor id and force-removes everything carrying that label.
- `tests/test_demo_integration.py` runs all four demos of `examples/` end to end: provision from
  `bugclone.app.yaml` through `bugclone_adapters_apps` and `compile_launch_manifest`, load the
  reference fixture through the adapter's `SeedPlan` (datastore-rendered `fixture.json` with and
  without a dataset schema, and `seed.sql`), mint warehouse-crm tokens, execute the compiled
  oracle plans (HTTP, SQL, commands, and the demo-order-system UI oracle in the real
  browser-runner image) and judge them with `DefaultOracleEvaluator`: `MATCHED_FAILURE` on the
  bugged tree, `PASS` on a patched copy. A role-guard plan checks buyer/operator/anonymous access.
  Cleanup is verified by runtime, compose-project and executor labels.
- They cover:
  - provisioning `postgres:16.16-alpine` plus a stdlib HTTP service built from
    `tests/fixtures/app` (build context sanitization asserted in its Dockerfile, T-31)
  - no egress: a sink on the default bridge sees zero sandbox requests (T-06, NFR-23)
  - health checks
  - database reset, load and introspection
  - plan execution covering HTTP, SQL, commands (including timeout) and UI, with a merged receipt
  - the hardened browser I/O contract (uid 10001, read-only rootfs, `--timeout-ms`, redacted actor
    headers, artifact sink), via a stand-in image
  - MySQL 8 and MongoDB seed plans in real `mysql:8.4` / `mongo:7.0` containers, and Redis seed
    plans in `redis:7.4-alpine` (`tests/test_docker_seeding.py`)
  - fault proxies (`tests/test_fault_proxy_docker.py`): an attached proxy delays and fails callers
    under its seed, logs FaultEvents per attempt and detaches cleanly; manifest proxies are placed at
    provision and removed with the sandbox; the real browser-runner image probe reports exact
    engine versions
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
17. The browser container runs like the other executors: uid 10001 (both images use the same
    user), read-only root FS, `--cap-drop ALL`, `no-new-privileges`, limits, a 512 MiB `/dev/shm`
    and a private `nosuid` tmpfs at `/tmp`, where the image puts HOME and the Chromium policy
    directory. The tmpfs is not `noexec` because browsers map executable memory from their
    profile directory. The run deadline is passed as `--timeout-ms` (clamped to 1 s .. 1 h).
18. The reaper scope is restricted to the runner's own `executor_id`, so foreign sandboxes and
    unlabelled resources are never touched.
19. The cluster profile:
    - runs prebuilt pinned images only (builds are a policy violation there)
    - delivers plan and context through a per-execution Secret mounted at `/in`
    - reads the receipt from Job logs (`--out -`, marker-delimited)
    - reports UI items as unavailable, because Job file outputs cannot be retrieved
20. Error codes follow `bugclone_oracle.classify_error`: a request or SQL observation naming a
    service outside the sandbox is never attempted and reports `policy_denied` (with
    `infra.policy_denied` and `blocked_egress_attempts`); statement/lock timeouts (SQLSTATE
    57014, 55P03, 25P03, 25P04) report `sql_timeout:<state>`; refused connections, including those
    behind anyio exception groups, report `connection_refused`.
21. Minted tokens take precedence over the static `actor_credentials` provider for the same actor,
    and `cleanup` forgets them. They never leave the launcher process except as the request
    header (HTTP executor context, browser plan).
22. PostgreSQL seed plans reset with the runner's own `reset_database` (drops every user schema)
    rather than `PostgresAdapter.reset_sql`, so extensions and extra schemas from an earlier load
    cannot survive.
23. MySQL/Mongo client commands read credentials from the service's environment through a
    constant `sh -c` script (argv list, no host shell); passwords never appear in argv or logs.
24. `renew_lease` keeps the holder's lease id. The new expiry is the lease's `expires_at`, capped
    at `now + runtime.ttl_seconds` and at `created_at + 24 h` (`MAX_SANDBOX_LIFETIME_SECONDS`). It
    never moves backwards. Docker container labels are immutable, so the new expiry is written as
    a labelled lease-marker volume (role `lease`) first, and the reaper reads the latest marker.
    The state record is updated afterwards, so a crash in between can only make the reaper wait
    longer. Kubernetes relabels the namespace.
25. `image_digest(ref)` is the registry content digest from `RepoDigests`: the ref's own digest
    for `name@sha256:...` refs, otherwise the entry of the ref's repository. A locally built
    image on the classic image store has none and yields `None`. The local image id is not a
    portable pin. `image_present` never pulls.
26. Auth for `issue_actor_tokens` comes from `AppSpec.auth` (copied into the manifest). The
    `bugclone.app.yaml` declaration is the fallback. Issued accounts must be declared:
    `parse_token_map` drops undeclared accounts and fails on missing ones. `token_table`, when
    declared, names the table the command writes, so the oracle can exclude it.
27. Fault proxies are placed by alias swap (above) rather than by rewriting the compose project,
    so the application, its environment and its health state stay untouched, and a proxy can be
    attached to and detached from a running sandbox between experiment attempts.
28. Compose services get the container hostname `<service>-host` (more `-host` suffixes on a
    collision). Since Docker 26 the embedded DNS also answers a container's hostname, so a
    hostname equal to the service name would keep resolving to the target after the alias swap.
29. The proxy profile is compiled and validated on the host (`compile_fault_profile`), passed to
    the proxy as JSON argv and fingerprinted. The proxy's decisions depend only on the profile
    seed, the request order and the attempt number, so a rerun under the same profile makes the
    same decisions for the same traffic.
30. Browser engines are probed once per browser-runner image id (`--probe`, no network,
    hardened) and cached. A missing image or engine is reported per engine with the exact image
    and remediation; nothing is simulated. The probe also reports the engine build pinned by the
    Playwright version and the image's font profile, and both are recorded in the engine profile.
31. Redis seeds (FP-13) run `redis-cli` inside the Redis container. The password, if any, comes
    from the container's own `REDIS_PASSWORD` environment variable via `REDISCLI_AUTH`. Only `SET`,
    `HSET`, `RPUSH`, `SADD`, `ZADD` and `PEXPIRE` are accepted. The sandbox's own instance is
    flushed (`FLUSHALL`) before every load, because Redis has no transactional bulk load that
    reports per-command errors. A failing command is reported by line and error class, never by
    key or value.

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
- Resolved in wave 4: `AppSpec.auth` / `LaunchManifest.auth` carry the token-issue declaration.
  `bugclone.app.yaml` (`AppManifest.auth`) remains the fallback for older specs.
- `FaultProxyHandle`, `FaultProxyState` and the per-attempt marker (`begin_attempt`) are local. The
  domain has `FaultProfile` / `FaultEvent` / `FaultEventLog`, but no runner hook in the `Runner`
  protocol, so experiments look the hook up with `getattr` and report its absence.
- `EngineReport` / `BrowserEngine` (browser probe) are local models. The domain has no
  browser-engine profile; the experiment records `BrowserEngine.profile()` as a dict.
- `SeedPlan.format` allows `redis_commands`, but there is no domain Redis fixture model. The
  `bugclone.redis-fixture.v1` document is `bugclone_dependencies.redis_adapter.RedisFixture`.
- `SeedPlan` names its fixture only by artifact id (`statements_ref`) and its schema by path
  (`schema_sql:<path>`); there is no resolver contract, so `load_seed_plan` takes the content
  (`fixture`, `schema_sql`, `dataset_schema`) from the caller.
- `UiObservation.screenshot_ref` has no defined namespace: the launcher writes the stored ref
  (`artifact:<id>` with an artifact sink, else `sha256:<digest>`). `ExecutionReceipt` has no field
  for per-step `details[]`; only `text_truncated` is reflected (`truncated`).
- The UI plan has no domain field for actor credentials; the browser runner's local `actors` map
  is used.

## Cross-package requests

- `scripts/dev/build_images.py`: also build `bugclone/fault-proxy:dev`
  (`python -m bugclone_runner images build --image fault-proxy` works today).
- Root `pyproject.toml` / `uv.lock`: add `bugclone-dependencies` to the `host` extra. The fault-proxy
  profile compiler and Redis fixture documents are imported lazily from it, and without it they
  raise `UnsupportedError` with remediation.
- `bugclone_orchestrator.workflow.target.auth_declaration`: prefer `AppSpec.auth`
  (`AuthDeclaration.from_app_spec`) over the manifest file.
- `workers/orchestrator/tests/orch_testkit.FakeRunner`: add `attach_fault_proxy` and
  `browser_engines` doubles. The experiment unit tests subclass it for now.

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
- Without the `bugclone/browser-runner:dev` image, UI items yield `browser_image_missing`
  observations and infra errors. The demo tests build it from the current sources; the file
  contract is also tested with a stand-in image.
- The demo tests need dependency egress for the demo image builds (`pip`/`npm` with hash-locked
  requirements) and take several minutes; they are marked `slow`.
- Approved artifacts are not uploaded by the runner itself: without an `artifact_sink` the
  screenshots stay in the sandbox directory until cleanup and the receipt carries content digests.
- Fault proxies exist only on the Docker backend. The Kubernetes profile refuses manifest
  `fault_proxies`, and experiments report the missing hook. UDP and TLS interception are not
  supported. HTTP scenarios need plain HTTP/1.x between the services.
- A fault proxy is attached per service and port. Traffic to another port of the same service
  bypasses it.
- A failed Redis load can leave a partial keyspace until the next load flushes it.
- `timeout -s KILL` is used only when the service image provides `timeout`. Otherwise a timed-out
  `compose exec` client is killed, and the receipt notes `command_may_still_run:<id>`.
