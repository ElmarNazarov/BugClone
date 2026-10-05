# bugclone-api

The BugClone control plane. It is a FastAPI application backed by SQLAlchemy 2.0 (async) metadata storage. It covers:

- projects, RBAC and tokens
- sources, artifacts and cases
- analysis and test plans
- runs, with SSE progress
- typed approvals
- capsules
- a hash-chained audit log
- a transactional outbox, which is the only way work reaches workers

Implementation guide sections 4, 5, 6 and 7 describe this package. Master spec sections 6.1, 19.4 and 21.6 define its schema.

## Layout

| Path | Purpose |
|---|---|
| `src/bugclone_api/settings.py` | `Settings` (pydantic-settings, `BUGCLONE_*` env vars, guide §4) |
| `src/bugclone_api/db/` | ORM models (all tables of Master §6.1/§19.4/§21.6), portable types, `Database`, Alembic helpers |
| `src/bugclone_api/services/` | Transactional services (no web imports). The caller owns the transaction |
| `src/bugclone_api/routers/` | Auto-discovered routers. Every module with `router: APIRouter` is mounted under `/api/v1` |
| `src/bugclone_api/app.py` | `create_app(settings=None, *, ports=None)`: middleware, error envelope, routers, `/metrics` |
| `src/bugclone_api/main.py` | `app = create_app()` for `uvicorn bugclone_api.main:app` |
| `src/bugclone_api/bootstrap.py` | Idempotent local bootstrap |
| `src/bugclone_api/ports.py` | Lazy interfaces to `bugclone_artifacts`, `bugclone_media` and `bugclone_privacy` |
| `../../migrations/` | Alembic environment and the `0001` migration. It is shipped in the wheel as `bugclone_api/_migrations` |

`bugclone_api.db` and `bugclone_api.services` can be imported without FastAPI or Starlette, and a test enforces this. Workers can use them directly.

## Entry points

```bash
python -m bugclone_api bootstrap --home ~/.bugclone   # idempotent: dirs, migrations, signing.key, token
python -m bugclone_api serve --host 127.0.0.1 --port 7460 [--home DIR]
uvicorn bugclone_api.main:app --host 127.0.0.1 --port 7460
```

What `bootstrap` does:
- creates `{home}/{cas,sandboxes,snapshots,demo-repos,logs,tmp}`
- migrates the database to head
- writes `{home}/signing.key` and `{home}/token` (POSIX mode 0600, written atomically)
- prints JSON with: home, redacted database URL, schema revision, principal and token ids, `token_rotated`, expiry

Re-running it keeps a token that is still valid. A missing, expired, revoked or tampered token file is replaced, and older bootstrap tokens are revoked. The database stores only the SHA-256 digest of the token.

## Configuration (selected `BUGCLONE_*` variables)

| Variable | Default | Notes |
|---|---|---|
| `HOME` | `~/.bugclone` | |
| `DATABASE_URL` | `sqlite+aiosqlite:///{home}/bugclone.db` | `postgresql+asyncpg://…` for PostgreSQL |
| `API_URL`, `WEB_URL` | `http://127.0.0.1:7460`, `:7461` | Used for download links and approval review URLs |
| `AUTO_MIGRATE` | `true` | `serve` migrates on startup. If `false`, `/readyz` is 503 until migrated |
| `OIDC_ISSUER`, `OIDC_AUDIENCE`, `OIDC_JWKS_URL` | unset | All three enable OIDC JWT auth (team mode) |
| `OIDC_OPERATOR_SUBJECTS` | empty | CSV of `sub` values that get the `operator` system role |
| `CORS_ORIGINS` | `http://127.0.0.1:7461,http://localhost:7461` | |
| `RATE_LIMIT_PER_SECOND` / `RATE_LIMIT_BURST` | `20` / `120` | Per-principal token bucket |
| `AUTH_FAILURE_BURST` | `30` | Per-client-IP bucket for failed authentication |
| `MAX_UPLOAD_MIB` | `100` | Hard cap. Project policy may only lower it |
| `MAX_JSON_BODY_BYTES` | `1 MiB` | |
| `DOWNLOAD_LINK_TTL_SECONDS` | `300` | Capped at 300 (NFR-25) |
| `BOOTSTRAP_LOOPBACK_ONLY` | `true` | The bootstrap token is accepted only from loopback clients |
| `ALLOW_LOCAL_REPO_PATHS` | `true` | `POST /sources` with `repo_path` (loopback only). Disable in team mode |
| `METRICS_REQUIRE_AUTH` | `true` | `/metrics` requires `workers:admin` |

## Services (public Python API)

All services take an `AsyncSession` and never commit. `Database.transaction()` gives you a unit of work.

- `runs`:
  - `enqueue` writes the run spec, run, usage counters, the first event and the `run.start` outbox message in one transaction.
  - `claim_next` uses `FOR UPDATE SKIP LOCKED` on PostgreSQL and a single conditional `UPDATE … WHERE id = (subquery) AND claimable` on SQLite. It honours project concurrency caps and expired leases.
  - Other functions: `transition` (only via `bugclone_domain.state`; terminal runs are immutable), `append_event`, `update_progress`, `reserve_usage`/`release_usage` (hard caps via conditional UPDATE), `record_oracle_run`, `record_dataset_spec`, `record_candidate` (accepted candidates never flip back), `set_outcome` (VERIFIED_REPRODUCTION requires ≥3 matched replays plus a passing negative control), `request_cancel`, `retry`.
- `activities`:
  - `begin`, `complete`, `fail`, `get_receipt`, `heartbeat`.
  - Receipts are stored exactly once per logical key, so a worker that resumes after a crash gets the stored receipt back (T-19).
- `approvals`:
  - `request`, `decide`, `validate_and_consume`.
  - The scope hash binds type, project, case, run, spec hash, action, materials and destinations.
  - `decide` is for humans only (service principals always get 403). Approvals are single-use (atomic APPROVED→CONSUMED), expire, and are superseded by newer requests for the same action.
- `artifacts`: `ingest_upload` (validate → quarantine → scan → publish, deduplicated per project and classification), `store_internal`, `get_for_principal`, `complete_validation`, `mark_deleted`.
- `audit.record` appends to a hash chain per project (plus `global`). `audit.verify_chain` detects edits, deletions, insertions and head tampering. Triggers on SQLite and PostgreSQL, plus ORM listeners, reject UPDATE and DELETE.
- `outbox`: `add` (deduplicated), `claim` (SKIP LOCKED on PostgreSQL, conditional UPDATE on SQLite), `mark_done`, `mark_failed` (backoff, then dead letter).
- Also available: `access`, `projects`, `tokens`, `cases`, `sources`, `analysis`, `capsules`, `deletion`, `workers`, `effects`.

## HTTP conventions

- **Errors:** every error body is `{"error": {"code", "message", "request_id", "details"}}`. This includes validation errors (input values are never echoed), unknown routes, 405, rate limits and unhandled exceptions (generic 500). `bugclone_domain.errors` map to their HTTP status.
- **Approval-required responses:** 403 with `APPROVAL_REQUIRED` and `details.approval_id`.
- **Non-disclosure:** an inaccessible project, case, run, artifact, approval, capsule or source returns 404 with the same body as a missing one. The denial is still written to the project audit log.
- **Request ids:** `X-Request-ID` is echoed when it is a safe token, and generated otherwise.
- **Idempotency:**
  - `Idempotency-Key` on POST/PUT/PATCH/DELETE stores the first 2xx response, keyed per credential.
  - A replay returns that response with `Idempotent-Replayed: true`.
  - Reusing a key with a different request returns 409 `IDEMPOTENCY_CONFLICT`. A key whose request is still running returns 409 `CONFLICT`.
  - Run, case and capsule creation are also idempotent through their body `idempotency_key`.
- **Pagination:** `Page[T]` with an opaque `next_cursor` (keyset). A malformed cursor returns 400.
- **Versioning:** PATCH `/projects/{id}` requires `If-Match` (the ETag from GET). PATCH `/cases/{id}` requires `expected_version`. A stale version returns 409 `VERSION_CONFLICT`.
- **Run events:** `GET /runs/{id}/events` returns:
  - SSE with `Accept: text/event-stream`. It resumes from `Last-Event-ID` (or `?after=`), closes after `run_terminal`, and re-checks authorization periodically.
  - JSON polling otherwise.
- **Uploads:** multipart is streamed to `{home}/tmp` (0600) with a running SHA-256. Size is enforced from Content-Length up front and again while streaming (413). Non-multipart requests get 415. Response codes:
  - 201 created
  - 200 duplicate
  - 202 when no validator is installed: the upload stays `QUARANTINED` and an `artifact.validate` job is queued
  - 503 when no artifact store is available
- **Downloads:** `POST /artifacts/{id}/download-link` returns an HMAC-signed link valid for at most 5 minutes. The link is bound to artifact, project, principal and credential. Access is re-checked on use, so revoking the token or removing the membership kills the link. Downloads are always `attachment` with a sandbox CSP and `nosniff`. Active types are served as `application/octet-stream`.
- **Security headers:** nosniff, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, COOP/CORP, Permissions-Policy, CSP, `Cache-Control: no-store`. CORS allows only `BUGCLONE_CORS_ORIGINS`.
- **Metrics:** `/metrics` (Prometheus) uses route-template labels only, so ids and paths never appear in metrics. It exposes run gauges by status, outbox pending/dead, healthy workers, denials and rate-limit counters.

## Routes

These are all guide §7 rows except `integrations/*`, experiments, visual-comparison, fix-proposals, `discovery/*` and `POST /adapters/validate`, which belong to other packages:

- `/healthz`, `/readyz` (also served without the prefix), `/me`, `/tokens`
- `/projects` (+ members, audit, audit-exports, DELETE → `DELETE_PROJECT` approval), `/projects/{id}/sources`, `/sources/{id}`
- `/projects/{id}/artifacts`, `/artifacts/{id}` (+ download-link, download)
- `/projects/{id}/cases`, `/cases/{id}` (+ artifacts, analyze, analysis, observations, hypotheses, plans, runs, approvals, DELETE → `DELETE_CASE` approval)
- `/runs/{id}` (+ events, cancel, retry, datasets, oracle-results, report, capsules), `/approvals/{id}` (+ decide)
- `/capsules/{id}` (+ manifest, replays, verify-fix)
- `/admin/workers`, `/worker-pools`, `/worker-pools/{id}/health`, `/capabilities`, `/adapters`

## Decisions

- **Transactions:** services never commit. Routers commit once per request. Background workers wrap service calls in `Database.transaction()`.
- **SQLite:**
  - Runs with WAL, `foreign_keys=ON` and `busy_timeout`.
  - Concurrency-sensitive writes (claims, usage reservations, approval consumption, audit head advance) are single conditional UPDATEs, so they are atomic without row locks. PostgreSQL uses `SKIP LOCKED` and `FOR UPDATE`.
- **Effective scopes:** token scopes ∩ (role scopes ∪ membership additional scopes), limited to the token's project allow-list.
  - The project-level `operator` role has no content scopes.
  - `workers:admin` comes only from the bootstrap admin or the `operator` system role.
  - Service principals never get `approval:decide`.
- **Service principals** cannot create projects, cannot hold the owner role, and service tokens must be restricted to projects. The exception is the bootstrap admin, which may mint unrestricted worker tokens.
- **Deletion:** `DELETE /cases/{id}` and `DELETE /projects/{id}` only create a typed approval.
  - Approving it (`services/effects.py`) consumes the approval in the same transaction and moves the object to `DELETING`. It also queues a `case.delete`/`project.delete` outbox job, which workers run via `services.deletion`: cancel runs, delete case-only artifacts and capsules, scrub fields, revoke project-restricted tokens.
  - Audit events are never deleted.
- **Capsule export:**
  - `record_built` requests an `EXPORT_CAPSULE` approval bound to the manifest hash. If the privacy gate is `BLOCKED`, no approval is requested and export is denied.
  - Creating a download link needs an APPROVED approval. The download itself consumes it, so each export uses it once.
  - A manifest change after approval returns `APPROVAL_SCOPE_MISMATCH` (T-16/T-29).
- **Test plans:** `POST /cases/{id}/plans` compiles the plan (`compile_executable_plan`) and requests a `LAUNCH_PLAN` approval bound to `plan.spec_hash()`. Re-submitting the same `plan_id` with different content returns 409.
- **Run request hash:** includes kind, params, profile, data mode and budgets. The same key with a different budget conflicts (NFR-15).
- **Bootstrap token:** accepted from loopback clients only, by default. `last_used_at` is updated with 5-minute resolution to avoid a write per request.
- **OIDC:** users are provisioned as principal `oidc:{sub}` with no memberships. Access comes only from memberships that an owner grants. The JWKS is cached (TTL) and refreshed early for an unknown `kid` at most every 30 s. Algorithms default to `RS256`/`ES256`. `BUGCLONE_OIDC_ALGORITHMS` accepts asymmetric JWS algorithms only: `none` and HMAC are rejected at settings validation.
- **Local git sources:** snapshotted from git objects (`git ls-tree` + `git cat-file --batch`) into a deterministic tar.
  - Repository code is never run. `GIT_*` environment variables are stripped. Secret-like paths (`.env*`, keys, credentials) and submodules are skipped.
  - `include_uncommitted` is rejected: register a scanned workspace snapshot instead.
  - `github`/`gitlab` kinds are rejected here because they belong to the integrations package.
- **Application state** initializes lazily (`AppState.ensure_ready`). This lets ASGI transports without lifespan support (tests, embedded use) work, and importing `bugclone_api.main` has no side effects.
- **Middleware order**, outermost first: request context, security headers and metrics → CORS → JSON body limit → idempotency.
- **Failed responses:** non-2xx responses are never stored under an idempotency key, because the work was rolled back.
- **Streaming errors:** an unhandled error after the response has started is re-raised so the server aborts the connection. A truncated body is never presented as complete.

## Contract gaps

These local models or assumptions stand in for shared contracts that do not exist yet.

- `views.MeOut` extends `PrincipalOut` with `system_roles`, `project_roles`, `token_scopes`, `token_project_ids`, `is_bootstrap_admin` and `auth_method`. The guide says "PrincipalOut + roles" but `bugclone_domain` has no DTO for it.
- `views.AuditExportOut` (`id`, `project_id`, `status`, `artifact_id`, `event_count`, `head_hash`, `chain_verified`, `since`, `until`, `created_at`) has no domain DTO.
- `ports.ValidationOutcome` mirrors `bugclone_media.ValidationReport` and adds `code` (`invalid` / `unsupported_media` / `too_large`) so the API can map 422/415/413.
- `ports.ScanOutcome` summarizes `bugclone_privacy.ScanResult`.
- `ports.ArtifactStorePort` = `bugclone_domain.protocols.ArtifactStore` plus `put_bytes`, `read_bytes`, `local_path` and `delete` (the `FilesystemCAS` surface described in guide §6). The domain protocol does not yet declare them.
- `ports.load_default_ports` assumes:
  - `bugclone_artifacts.make_store(settings)`
  - `bugclone_media.validate_upload(path, *, declared_media_type, role, limits)`
  - `bugclone_privacy.scan_text` / `scan_json`

## Known limitations

- Rate limiting (per-principal and per-IP token buckets) is held in process memory. Multiple API replicas each enforce their own budget. Put a shared limiter (gateway or Redis) in front for multi-replica deployments.
- `bugclone_artifacts`, `bugclone_media` and `bugclone_privacy` are imported lazily and are **not** dependencies of this package. Without them:
  - uploads return 503 (no store), or stay `QUARANTINED` with an `artifact.validate` job (no validator)
  - unscanned artifacts are flagged `blocked_external`
  - `/capabilities` reports each missing component as `blocked` with remediation text
- Text redaction falls back to a built-in regex redactor (reported as `experimental`) when `bugclone_privacy` is absent.
- The API only queues `run.*`, `case.analyze`, `capsule.build`, `artifact.validate` and `*.delete` jobs in the outbox. The orchestrator and workers (other packages) execute them.
- SSE fan-out polls the database (default 0.5 s), with no LISTEN/NOTIFY.

## Host notes

No Windows Application Control problems were observed:
- SQLAlchemy 2.0.59, aiosqlite, asyncpg, cryptography (via `pyjwt[crypto]`) and uvicorn all load.
- `temporalio` is never imported by this package.
- psycopg is not used.

## Tests

```bash
uv run pytest apps/api                 # SQLite + docker-marked PostgreSQL variant (skipped without Docker)
uv run pytest apps/api -m "not docker"
uv run ruff check apps/api migrations && uv run ruff format --check apps/api migrations
```

How the tests run:
- **SQLite:** a temporary copy of a migrated template database per test, httpx `AsyncClient` over `ASGITransport`, and in-memory fakes for the sibling ports.
- **PostgreSQL:** starts `postgres:16-alpine` as `bctest-api-pg-*` on an ephemeral loopback port and always removes it.
