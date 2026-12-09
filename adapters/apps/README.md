# bugclone-adapters-apps

The built-in **app adapters** (AdapterProtocol v1, kind `app`). They turn an approved, already
snapshotted source into an `AppSpec` v1 (Master spec FR-10, FP-02) by reading files only. Nothing
from the snapshot is imported, executed, installed or followed through a link.

| Adapter | Without a manifest it uses |
|---|---|
| `compose-generic` | a Compose file (`compose.yaml`, `compose.yml`, `docker-compose.yaml`, `docker-compose.yml`) |
| `fastapi-postgres` | Compose, or a FastAPI layout: root `Dockerfile`, health route from `@app.get(...)`, PostgreSQL when a driver is a dependency |
| `node-express-postgres` | Compose, or an Express layout: `Dockerfile`, `app.get('/healthz')`-style routes, `pg`/`postgres` dependency |
| `nestjs` | Compose, or a NestJS layout: `@Controller('health')` / `@Get(...)`, `@nestjs/terminus` |
| `django` | Compose, or a Django layout: `manage.py`, `urls.py` `path(...)`, PostgreSQL backend in settings or a driver dependency |
| `generic-http` | Compose, or a single service from the root `Dockerfile`, probed on its `EXPOSE`d TCP port |

## Public API

```python
from bugclone_adapters_apps import list_app_adapters, get_app_adapter, detect_adapter

list_app_adapters() -> list[AdapterManifest]        # sorted by name
get_app_adapter(name) -> AppAdapter                 # fresh instance; unknown name -> unsupported
detect_adapter(snapshot_dir: Path) -> str           # manifest first, then heuristics

adapter = get_app_adapter("fastapi-postgres")
spec = await adapter.inspect(SourceRefInput(...))   # -> AppSpec
health = await adapter.health_spec(spec)            # -> HealthSpec of the API/UI/worker/db service
plan = await adapter.seed_plan(spec, fixture_ref)   # -> SeedPlan
```

The adapters are also registered as entry points in the `bugclone.adapters` group, so
`bugclone_adapter_sdk.AdapterRegistry().discover()` finds them as trusted built-ins.

### Detection order

1. `bugclone.app.yaml` (or `.yml`): its `adapter` field wins. A symlinked manifest is
   `permission_denied`.
2. `manage.py`, or `django` in the Python dependencies -> `django`
3. `fastapi` in `pyproject.toml` (PEP 621 or Poetry) or in `requirements*.txt` -> `fastapi-postgres`
4. `@nestjs/core` in `package.json` -> `nestjs`
5. `express` in `package.json` -> `node-express-postgres`
6. a Compose file -> `compose-generic`
7. a root `Dockerfile` -> `generic-http`
8. otherwise `unsupported`, with a remediation hint

### Inspection rules

* **Manifest.** If a manifest exists, it is authoritative. All paths it references must exist in
  the snapshot (otherwise `schema_mismatch`). Secrets in it are rejected by the SDK.
* **Confinement.** `SnapshotReader` resolves `snapshot_dir[/subdir]`. Absolute paths, drive
  letters, backslashes, `~` and `..` are `permission_denied`, and a missing snapshot is
  `missing_dependency`. Symlinks and Windows junctions are never followed, text reads are capped
  at 512 KiB, and the source walk skips `node_modules`, `.git`, `.venv`, build output and similar
  directories and stops after 5000 entries.
* **Compose translation.**
  * Secret-looking or `${...}` environment values become `env_keys` (names only), and `env_file`
    contents are never read.
  * Bind mounts (including the Docker socket) are dropped. Named volumes become ephemeral
    volumes, and `tmpfs` entries become tmpfs volumes.
  * `privileged`, `cap_add`, `devices`, `network_mode`, `pid`, `ipc`, `security_opt` and
    `userns_mode` are ignored with a note.
  * `build.args`, `extends`, remote build contexts and image interpolation without a default are
    rejected.
  * Healthchecks become declarative probes (`pg_ready`, `http_ready` from a loopback URL,
    `command` from exec-form arguments). Shell-form tests are never imported.
  * Roles come from known images (databases, caches, brokers, mail and HTTP mocks) and from
    service names (worker, frontend).
* **Framework conventions.** The service port comes from `EXPOSE`, otherwise from the framework
  default, and a note records the default. The health route is the first conventional path
  declared in the code (`/healthz`, `/health`, `/livez`, `/readyz`, ...). FastAPI falls back to
  `/openapi.json`; the other frameworks fall back to a TCP probe.
* **Environment names.** Names the code reads (`os.environ`, `process.env`) are wired as follows:
  database wiring (`DB_HOST`, `PGHOST`, ...) gets literals for the synthesized `db` service,
  secret-looking names become `env_keys`, and any other name is listed in a note.
* **Documents.** `openapi.json`/`.yaml` and `schema.sql` are found at conventional locations.
* **Determinism.** The same snapshot always yields the same `AppSpec`, notes included.
* **Lifecycle.** `inspect` runs its file analysis in a worker thread, so cancelling the caller is
  prompt.

### Seed plans

| Database engine | Fixture media type | `format` | `deferred` |
|---|---|---|---|
| postgresql, mysql | `application/sql` (and aliases) | `sql` | false |
| postgresql, mysql | `application/json` | `fixture_json` (Fixture IR) | true: the datastore orders tables by FK |
| mongodb | JSON / NDJSON | `json_documents` | true |

`load_order` lists ordered phases: `schema_sql:<path>` when the app has a schema file, then
`fixture:<artifact_id>`. Fixtures that are not `VALIDATED`/`PUBLISHED` are `permission_denied`. An
app without a database service is `unsupported`, as is an unknown engine. Any other media type is
`schema_mismatch`. The adapter never opens the fixture.

## Tests

* `tests/` holds unit tests: detection, confinement, Compose translation, inspection of the demos
  and of synthetic Django/NestJS/generic snapshots, seed plans, and entry-point registry
  discovery. The SDK contract kit runs on every built-in adapter (`test_contract.py`).
* `tests/demos/test_demo_static.py` checks the demos without Docker: manifests, oracles (validated
  and compiled), invariants, reference datasets (PK/FK/NOT NULL/CHECK, exactly one trigger),
  generator determinism, `git apply` of the patches, pinned non-root images and locked
  dependencies.
* `tests/demos/test_demo_docker.py` (`docker`, `slow`) builds each demo, seeds the reference data,
  reproduces the bug over plain HTTP/SQL, applies the patch to a temporary copy, rebuilds and
  proves the fix. Resources are prefixed `bctest-apps-`, use ephemeral loopback ports, and are
  removed afterwards. The tests skip when no Linux Docker engine is reachable.
* `tests/test_setup_demo_repos.py` covers `scripts/demo/setup_demo_repos.py` in a temporary
  `BUGCLONE_HOME`.

```sh
uv run pytest adapters/apps                 # everything (Docker tests skip without an engine)
uv run pytest adapters/apps -m "not docker"
```

## Decisions

* A manifest that names a different adapter is still honoured by the adapter you call, and a note
  records the declared adapter. Choosing the adapter is the caller's job (`detect_adapter`).
* Framework adapters require a root `Dockerfile`. BugClone never synthesizes build recipes.
* A synthesized database is `postgres:17.5-alpine` with database and user `app` and a
  runtime-injected `POSTGRES_PASSWORD`, wired to the app through the conventional variables it
  reads.
* Unknown environment variables are not injected: the runtime cannot invent values for them, so
  they are listed in a note.
* Literal environment keys that are not upper-case are kept when non-secret. Secret keys must
  match `^[A-Z][A-Z0-9_]{0,63}$` (the `AppSpec` rule) and are otherwise dropped with a note.
* For an app without an API, `health_spec` probes the worker before the database, so data-only
  apps report readiness through their tool container (`command` probe).
* `AppSpec.auth` is filled from the validated `bugclone.app.yaml` auth block
  (`bugclone_adapters_apps.auth.with_auth`), not by parsing the SDK's note:
  * `scheme`, `header` and the issue command are copied.
  * `accounts` always lists the synthetic accounts with a `bearer_token` credential, even when
    that is every account, so the launcher checks each of them in the command's output.
  * `token_table` is inferred statically and read-only. It is the table the issue command's
    Python module inserts into, when the schema DDL creates exactly one such table. Nothing from
    the snapshot is imported or executed. When the match is ambiguous or missing, the field stays
    unset and a note says so.
* The SDK's `auth: bearer tokens minted ...` note looks like a key/value credential to the leak
  gate. It is replaced by a neutral note that names only the issuing service. The orchestrator
  keeps its note-based fallback for specs from older adapters.

## Contract gaps

* Resolved in wave 4: `AppSpec.auth` (`AuthSpec`, `TokenIssueCommand`) carries the token-issue
  declaration. The adapter SDK's `app_spec_from_manifest` still only writes a note, so these
  adapters add the typed field (see Cross-package requests).
* `AppSpec` cannot say that `DATABASE_URL` is derived from the database service. Such keys are
  runtime-injected, and a note asks the launcher to derive them.
* `SeedPlan` has no field for the seed-time token command or other fixture hooks, so the launcher
  reads them from the manifest.

## Cross-package requests

* `packages/adapter-sdk`: `app_spec_from_manifest` should fill `AppSpec.auth` itself and stop
  writing the credential-like `auth: ...` note. `with_auth` would then only infer `token_table`.
* The `bugclone.app.yaml` schema could declare `auth.token_table` explicitly. Static inference is
  the fallback until then.

## Known limitations

* Route discovery is lexical (regular expressions over source text), so routes built
  dynamically, mounted under prefixes or registered by plugins are not seen. The fallbacks are
  `/openapi.json` (FastAPI) and a TCP probe for the other frameworks.
* Compose `profiles`, `include`, `extends`, multiple Compose files and `.env` interpolation are
  not evaluated.
* On hosts where unprivileged users cannot create file symlinks (Windows without Developer Mode),
  the two symlinked-manifest tests skip. Junction-based confinement tests still run.
