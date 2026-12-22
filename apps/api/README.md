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
- integrations (secret references only, approval-gated publishing, signed webhooks)
- experiments, visual comparison, fix proposals and adapter validation
- wave 4 (contracts 0.11): the discovery reproduction hand-off, dependency-egress approvals, typed evidence
  conflicts with human resolutions, the visual laboratory (FP-09), the capsule signing key and the
  Prometheus scrape token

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
| `src/bugclone_api/ports.py` | Lazily built adapters over `bugclone_artifacts`, `bugclone_media` and `bugclone_privacy` |
| `src/bugclone_api/worker_handlers.py` | Outbox handlers this package owns (entry point `bugclone.worker_handlers` → `api`) |
| `src/bugclone_api/backup.py` | `create_backup` / `restore_backup` (FT-22, NFR-19), used by the `backup` / `restore` commands |
| `src/bugclone_api/services/governance.py` | Data governance (FP-32/FT-23): masked views, download approvals, secret findings |
| `src/bugclone_api/services/retention.py` | Retention job (`run_retention`, `prune_global`) |
| `src/bugclone_api/services/visual_lab.py` | Visual laboratory (FP-09): timeline build job, grounding, corrections, overlays |
| `src/bugclone_api/services/conflicts.py` | Typed evidence conflicts (FT-06) and their human resolutions |
| `src/bugclone_api/services/signing_key.py` | Reads the public half of the capsule signing key for `GET /capsules/signing-key` |
| `../../migrations/` | Alembic environment and migrations `0001` to `0004`. Shipped in the wheel as `bugclone_api/_migrations` |

`bugclone_api.db` and `bugclone_api.services` can be imported without FastAPI or Starlette, and a test enforces this. Workers can use them directly.

## Entry points

```bash
python -m bugclone_api bootstrap --home ~/.bugclone   # idempotent: dirs, migrations, signing.key, token
python -m bugclone_api serve --host 127.0.0.1 --port 7460 [--home DIR]
uvicorn bugclone_api.main:app --host 127.0.0.1 --port 7460
python -m bugclone_api retention [--home DIR] [--project ID] [--dry-run]   # cron-able retention job
python -m bugclone_api verify-audit-export FILE                            # offline audit export check
python -m bugclone_api backup --home DIR --out FILE [--exclude-restricted]
python -m bugclone_api restore --from FILE --home NEW_DIR [--database-url URL]
```

- `retention` applies each active project's retention policy (or one project's), prunes expired idempotency
  records and old outbox/webhook/run-event rows, and prints JSON. It exits 2 when the home or project is not
  found or the database is not migrated.
- `verify-audit-export` checks a `bugclone.audit-export.v1` JSONL export without a database: the hash chain,
  sequence continuity and the head hash. Exit 0 = valid, 1 = invalid (`first_broken_seq`, `reason`), 2 = unreadable.
- `backup` writes one tar archive (`bugclone.backup.v1`) and never overwrites one:
  - the metadata DB: the SQLite online backup API, or `pg_dump --format=custom` (from `PATH`, otherwise from the
    pinned `BUGCLONE_PG_TOOLS_IMAGE` through Docker)
  - the filesystem CAS
  - `signing.key` and `keys/`
  - `MANIFEST.json` with the sha256 and size of every member
  - The plaintext owner token is never included. `--exclude-restricted` leaves out the `PROJECT_RESTRICTED` /
    `SECRET_REF` object trees and the quarantine (NFR-19: the operator decides).
- `restore` accepts only an empty or missing home and an empty database. It verifies every member hash while
  extracting, refuses unlisted, unsafe or missing members, checks the schema revision and verifies every audit
  hash chain. Afterwards run `bootstrap` to issue a new owner token.
- Measured drill: `docs/evidence/api-governance-backup-restore-drill.md`.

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
| `METRICS_REQUIRE_AUTH` | `true` | `/metrics` requires `workers:admin` (or the scrape token below) |
| `METRICS_TOKEN` / `METRICS_TOKEN_FILE` | unset | Scrape-only bearer token for `/metrics` (at least 32 characters). The file is re-read on every scrape, so it can be rotated without a restart; a shorter or unreadable value disables the token |
| `CAPSULE_SIGNING_KEY_FILE` | `{home}/keys/capsule-ed25519.pem` | The orchestrator's Ed25519 capsule key. The API reads only its public half, `<stem>.pub.pem` next to it |
| `CAPSULE_SIGNING_PUBLIC_KEY_FILE` | unset | Explicit path of the public key PEM (when the API does not share the orchestrator's home) |
| `UPLOAD_VALIDATION_ISOLATED` | `true` | Validate uploads in a separate process (`bugclone_media.validate_upload_isolated`) |
| `UPLOAD_VALIDATION_TIMEOUT_SECONDS` | `120` | 5..900 |
| `UPLOAD_SCAN_MAX_MIB` | `32` | Larger uploads are not scanned and stay `blocked_external` |
| `UPLOAD_SANITIZE_MAX_MIB` | `16` | Largest text/JSON/HAR upload that gets a sanitized copy |
| `ADAPTER_TRUST_POLICY` | unset | Plugin trust policy file; default `{home}/adapters/trust-policy.{yaml,json}` when present |
| `APPROVAL_TTL_SECONDS` | `3600` | Lifetime of approval requests created by the API (publishing, adapters, ...) |
| `PG_TOOLS_IMAGE` | `postgres:16.16-alpine` | Pinned image for `pg_dump`/`pg_restore` when they are not on `PATH` (backup/restore only) |

## Services (public Python API)

All services take an `AsyncSession` and never commit. `Database.transaction()` gives you a unit of work.

- `runs`:
  - `enqueue` writes the run spec, run, usage counters, the first event and the `run.start` outbox message in one transaction.
  - `claim_next` uses `FOR UPDATE SKIP LOCKED` on PostgreSQL and a single conditional `UPDATE … WHERE id = (subquery) AND claimable` on SQLite. It honours project concurrency caps and expired leases.
  - Other functions: `transition` (only via `bugclone_domain.state`; terminal runs are immutable), `append_event`, `update_progress`, `reserve_usage`/`release_usage` (hard caps via conditional UPDATE), `record_oracle_run`, `record_dataset_spec`, `record_candidate` (accepted candidates never flip back), `set_outcome` (VERIFIED_REPRODUCTION requires ≥3 matched replays plus a passing negative control), `request_cancel`, `retry`.
- `activities`:
  - `begin`, `complete`, `fail`, `get_receipt`, `heartbeat`.
  - Receipts are stored exactly once per logical key, so a worker that resumes after a crash gets the stored receipt back (T-19).
  - `begin(run_id=...)` scopes an activity to a run (`scope = run:<id>`). `begin(scope="case:<id>")` (or any `<kind>:<id>`) gives run-less work (experiments, fix proposals, discovery) the same receipts table. Run-less scopes have no status gate.
- `approvals`:
  - `request`, `decide`, `validate_and_consume`.
  - The scope hash binds type, project, case, run, spec hash, action, materials and destinations.
  - `decide` is for humans only (service principals always get 403). Approvals are single-use (atomic APPROVED→CONSUMED), expire, and are superseded by newer requests for the same action.
- `artifacts`: `ingest_upload` (validate → quarantine → scan → publish, deduplicated per project and classification), `store_internal`, `get_for_principal`, `complete_validation`, `mark_deleted`.
- `audit.record` appends to a hash chain per project (plus `global`). `audit.verify_chain` detects edits, deletions, insertions and head tampering. Triggers on SQLite and PostgreSQL, plus ORM listeners, reject UPDATE and DELETE.
- `outbox`: `add` (deduplicated), `claim` (SKIP LOCKED on PostgreSQL, conditional UPDATE on SQLite), `mark_done`, `mark_failed` (backoff, then dead letter).
  - `renew_claim(session, id, claim_token, lease_seconds=60)` extends the lease as a heartbeat for long handlers.
  - `dead_letter(session, id, claim_token, error)` moves a message to `DEAD` at once on a permanent failure.
  - Both return `False` when the claim was lost; the worker must then stop.
- `governance`:
  - `masked_view` (FP-32 masked evidence per role)
  - `needs_download_approval`, `download_approval`, `consume_download_approval`
  - `secret_kinds`, `policy_of`
- `retention`: `run_retention(session, project_id=, ports=, actor=, dry_run=, now=, batch=500)`, `prune_global`, `active_project_ids`.
- `deletion`: `process_case_deletion` / `process_project_deletion` return a `DeletionResult`, whose `manifest()` is the domain `DeletionManifest`.
- `audit.verify_export(data)` → `ExportVerification` (offline check of a JSONL export).
- `runs.request_resume` queues `run.resume`, once per pause.
- `integrations`: `upsert`, `test_connection`, `request_publication`, `perform_publication` (worker side), `DbDeliveryStore`, `DbApprovalLedger`, `DbPublishReceiptStore`.
- `experiments` (worker side): `mark_running`, `record_attempt` (idempotent per attempt number), `finish` (stored attempts are authoritative for counts).
- `fix_proposals` (worker side): `record_result(session, ports=, proposal_id=, result=FixProposalResult, created_by=)` stores the diff and the proposed files as `PROJECT_RESTRICTED` `patch` artifacts.
- `visual.compare`, `adapters.validate`, `reports.build_report`.
- Wave 4:
  - `discovery.request_dependency_egress(session, campaign, *, app_spec_hash, reason) -> Approval` puts the
    campaign in `WAITING_APPROVAL` and creates or reuses one project-scoped `ENABLE_DEPENDENCY_EGRESS` approval
    bound to the AppSpec hash (an approved one is reused and the campaign is left alone);
    `discovery.reconcile_approval` resumes (`QUEUED` + `discovery.campaign.start`) or denies the campaign
    (`POLICY_DENIED` with remediation) when it is decided. `discovery.add_llm_calls(session, campaign, n)`
    counts model calls (`CampaignOut.llm_calls`); `discovery.reproduce_out(handoff)` builds
    `FindingReproduceOut`.
  - `capsules.export_approval(session, capsule, *, requested_by, ttl_seconds)`, `capsules.capsule_out`,
    `capsules.manifest_out`; `signing_key.load(path) -> SigningKeyOut`.
  - `conflicts.from_result`, `conflicts.current(analysis, observations)`, `conflicts.resolve(...)`.
  - `experiments.fault_of(request) -> FaultProfile | None` (typed `fault`, or `fault_profile` validated against
    `FaultProfile`).
  - `visual_lab.ensure_requested`, `visual_lab.build` (worker side), `visual_lab.ground`, `visual_lab.correct`,
    `visual_lab.overlays`, `visual_lab.persist_observations`.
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
- **Downloads:** `POST /artifacts/{id}/download-link` returns a signed link valid for at most 5 minutes. `DownloadLinkOut.url` is **relative to the API origin** and already contains the `/api/v1` prefix (`/api/v1/artifacts/{id}/download?token=…`): clients resolve it against the base URL they used. Tokens are issued by `bugclone_artifacts` (`bcd1` format). The link is bound to artifact, project, principal and credential. Access is re-checked on use, so revoking the token or removing the membership kills the link. Downloads are always `attachment` with a sandbox CSP and `nosniff`. Active types are served as `application/octet-stream`.
- **Security headers:** nosniff, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, COOP/CORP, Permissions-Policy, CSP, `Cache-Control: no-store`. CORS allows only `BUGCLONE_CORS_ORIGINS`.
- **Metrics:** `/metrics` (Prometheus, served at the origin root, not under `/api/v1`) uses route-template labels only, so ids and paths never appear in metrics. Names follow GAP-03 / DEC-013 (`docs/operator-guide.md`); counters carry the `_total` suffix on the wire:

  | Metric | Labels | Source |
  |---|---|---|
  | `bugclone_queue_depth` | - | GAP-03 name: runs waiting to be claimed (`runs.queue_depth`) |
  | `bugclone_worker_heartbeat_age_seconds` | `worker_id` | GAP-03 name: seconds since each registered worker's heartbeat |
  | `bugclone_runs_in_progress` | `status` | runs by non-terminal status (renamed from `bugclone_runs`, so it never shares a family with the worker's `bugclone_runs_total{outcome,profile}`) |
  | `bugclone_outbox_pending`, `bugclone_outbox_dead` | - | outbox backlog |
  | `bugclone_workers_healthy` | - | workers with a fresh heartbeat |
  | `bugclone_http_requests_total` | `method`, `route`, `status` | requests |
  | `bugclone_http_request_duration_seconds` | `method`, `route` | request latency histogram |
  | `bugclone_authz_denials_total` | `code` | authorization denials by error code |
  | `bugclone_rate_limited_total` | - | requests rejected by rate limits |

  The other GAP-03 names (`bugclone_runs_total`, `bugclone_run_duration_seconds`, `bugclone_oracle_runs_total`, `bugclone_active_sandboxes`, `bugclone_cleanup_failures_total`, `bugclone_sandbox_denials_total`, `bugclone_model_tokens_total`) are emitted by the workers that observe those events, not by the API.

  **Scrape path:** Prometheus scrapes `GET /metrics` with `Authorization: Bearer <BUGCLONE_METRICS_TOKEN>`. That token is compared in constant time, works on `/metrics` only (every other route rejects it like any unknown token) and needs no principal, so no admin bearer token is stored in the Prometheus config. Without it, `/metrics` needs a token with `workers:admin` (or `METRICS_REQUIRE_AUTH=false`). Example job:

  ```yaml
  scrape_configs:
    - job_name: bugclone-api
      metrics_path: /metrics
      authorization:
        type: Bearer
        credentials_file: /run/secrets/bugclone_metrics_token
      static_configs:
        - targets: ["api:7460"]
  ```

## Routes

All guide §7 rows except `discovery/*` and `invariants` (owned by the discovery builder):

- `/healthz`, `/readyz` (also served without the prefix), `/me`, `/tokens`
- `/projects` (+ members, audit, audit-exports, DELETE → `DELETE_PROJECT` approval), `/projects/{id}/sources`, `/sources/{id}`
- `/projects/{id}/artifacts` (POST upload; GET paged, `?role=&status=&classification=`), `/artifacts/{id}` (+ download-link, download)
- `/projects/{id}/approvals?status=&approval_type=` (paged; `status` is the *effective* status, so expired PENDING/APPROVED rows read as `EXPIRED`)
- `/projects/{id}/runs?status=&kind=` (paged)
- `/projects/{id}/cases`, `/cases/{id}` (+ artifacts, analyze, analysis, observations, hypotheses, plans, runs, approvals, DELETE → `DELETE_CASE` approval)
- `/runs/{id}` (+ events, cancel, retry, resume, datasets, oracle-results, report, capsules), `/approvals/{id}` (+ decide)
  - `POST /runs/{id}/resume` (`run:write`, optional body `RunResume{reason}`) → 202 `RunOut`.
  - It queues `run.resume` for a `WAITING_INPUT` run; any other status returns 409.
  - Repeating it for the same pause returns the same queued message.
- `/cases/{id}/approvals?status=&approval_type=` (paged, effective status like the project list)
- `GET /artifacts/{id}/masked-view` → `MaskedArtifactViewOut`: JSON/text evidence as the caller's role may see it.
  - Audited as `artifact.masked_view`.
  - 403 for `SECRET_REF`, 409 when the artifact is unreadable, 413 above 8 MiB, 415 for binary content.
- `POST /projects/{id}/retention-runs` (`RetentionRunCreate{dry_run}`) → `RetentionRunOut`: owner only; 409 unless the project is `ACTIVE`
- `/capsules/{id}` (+ manifest, replays, verify-fix)
- Integrations:
  - `GET /projects/{id}/integrations`, `GET|PUT|DELETE /projects/{id}/integrations/{provider}` (PUT/DELETE owner only), `POST …/{provider}/test` (owner)
  - `POST /integrations/github/issues/import` (`case:write` + `integration:request`) → `CaseOut`
  - `POST /integrations/github/issues/publish` and `POST /projects/{id}/integrations/{provider}/publish` → 202 `ApprovalOut` (`PUBLISH_ISSUE`)
  - `GET /projects/{id}/publications?status=`, `GET /publications/{id}`
  - `POST /integrations/{provider}/webhooks[?project_id=]`: signature-authenticated, no bearer token
- Experiments: `POST|GET /cases/{id}/experiments`, `GET /experiments/{id}`, `POST /experiments/{id}/cancel`
- `GET /cases/{id}/visual-comparison?expected=&actual=&mask=x0,y0,x1,y1&threshold=`
- Fix proposals: `POST|GET /cases/{id}/fix-proposals`, `GET /fix-proposals/{id}`, `POST /fix-proposals/{id}/reject`, `POST /fix-proposals/{id}/pull-request` → 202 `ApprovalOut` (`CREATE_PULL_REQUEST`)
- `POST /adapters/validate[?project_id=]` (project owner, or operator without `project_id`)
- `/admin/workers`, `/worker-pools`, `/worker-pools/{id}/health`, `/capabilities`, `/adapters`

Wave 4 (contracts 0.11, `docs/architecture/wave4-contracts.md`):

- `POST /discovery/findings/{id}/reproduce` → 202 `FindingReproduceOut` (`finding_id`, `case_id`, `run_id`,
  `plan_id`, `approval_id`, `status`, `deduplicated`):
  - `DEDUPLICATED` when an earlier request for the same finding already owns the case/run (takes precedence);
  - `WAITING_APPROVAL` while the `LAUNCH_PLAN` approval is pending;
  - `QUEUED` otherwise.
  `FindingOut.reproduction_run_id` and `InvariantOut.approval_id` are filled; `CampaignOut` carries
  `pending_approval_type` and `llm_calls`, and coverage snapshots store `unvisited` / `unsupported` / `notes`.
- `GET /cases/{id}/approvals` and `GET /projects/{id}/approvals` filter `status` (effective) and
  `approval_type` in SQL, so pages stay full and cursors resume exactly; reads need `case:read` /
  `project:read` like the other approval reads.
- Capsules:
  - `GET /capsules/signing-key` → `SigningKeyOut` (`key_id`, `algorithm`, `public_key_pem`,
    `fingerprint_sha256`); declared before `/capsules/{capsule_id}`. When the public key file is missing,
    unreadable, not an Ed25519 public key, or contains private key material: 503 `BACKEND_UNAVAILABLE` with
    `details.file` (file name only) and `details.remediation`. Never a generated or placeholder key.
  - `GET /capsules/{id}/manifest` → `CapsuleManifestOut`.
  - `CapsuleOut.pending_approval_id` is set only while the `EXPORT_CAPSULE` approval is effectively pending.
    After approval it is cleared and `download-link` works; after a rejection it is cleared and
    `download-link` answers 403 `POLICY_DENIED` with `details.approval_id`, `details.status` and the
    remediation (request a new capsule). A consumed, expired or superseded export approval is renewed on the
    next `download-link` (403 `APPROVAL_REQUIRED` with the new id).
- `POST /cases/{id}/conflicts/{conflict_id}/resolution` (`ConflictResolutionCreate`) → 201
  `ConflictResolutionOut` (200 on an idempotent replay): a human (`case:write`; service principals 403)
  records which evidence to trust. Stored as a `REPORTED` observation that the next analysis and run use
  through `bugclone_analysis.conflict_resolution()`; it never sets a verdict. `AnalysisOut.conflicts` lists
  the typed conflicts with their latest resolution.
- `POST /cases/{id}/experiments` accepts the 0.11 `ExperimentCreate` fields; a free-form `fault_profile`
  (when `fault` is absent) must validate against `FaultProfile` (422 with field locations only, never
  values), and a failure or duplicate scenario with `rate = 0` is a 422 with `details.rule = zero_rate`.
- Visual laboratory (FP-09):
  - `GET /cases/{id}/visual-timeline` → `VisualTimelineOut` (`NOT_BUILT | PENDING | READY | FAILED`);
    queues `case.visual_timeline.build` when the case's visual evidence changed (`artifact:read`, restricted
    evidence also `artifact:restricted-read`).
  - `POST /cases/{id}/visual-timeline/ground` (`GroundingRequest`) → `GroundingResultOut`; `recorded` is true
    when the caller has `case:write` on an active project.
  - `POST /cases/{id}/visual-timeline/corrections` (`ManualCorrectionCreate`) → `VisualTimelineOut`; humans
    with `case:write` only.
  - `POST /cases/{id}/visual-timeline/overlays` (`OverlayRequest`) → `OverlayOut` (`artifact:read`).
  - 409 `CONFLICT` while the timeline is not built; 404 for unknown frames or observations; reusing an
    `idempotency_key` for a different request is 409 `IDEMPOTENCY_CONFLICT`.
- `GET /me` never fails on scopes this server does not know: stored token scopes outside the `Scope` enum are
  reported in `MeOut.unknown_scopes` instead of breaking the response.
- `GET /metrics` accepts the scrape token (see HTTP conventions).

## Outbox events

The API writes these events; the orchestrator dispatches them (`bugclone.worker_handlers` entry points). Payloads are JSON objects with ids only, never secrets or raw content.

| Event | Producer | Payload | Consumer |
|---|---|---|---|
| `run.start`, `run.cancel`, `run.retry`, `case.analyze`, `capsule.build`, `artifact.validate`, `case.delete`, `project.delete` | existing routes | see services | orchestrator / workers |
| `experiment.start` | `POST /cases/{id}/experiments` | `experiment_id`, `project_id`, `case_id`, `kind`, `attempts`, `spec` | orchestrator: run attempts, call `experiments.record_attempt` / `finish` |
| `experiment.cancel` | `POST /experiments/{id}/cancel` | `experiment_id`, `project_id` | orchestrator: stop attempts, `finish(..., status=CANCELLED)` |
| `fix_proposal.generate` | `POST /cases/{id}/fix-proposals` | `fix_proposal_id`, `project_id`, `case_id`, `run_id`, `max_context_files` | orchestrator / LLM worker: `fix_proposals.record_result` |
| `integration.publish` | an APPROVED `PUBLISH_ISSUE` / `CREATE_PULL_REQUEST` decision | `publication_id`, `project_id`, `approval_id` | **this package** (`worker_handlers`): `integrations.perform_publication` |
| `run.resume` | `POST /runs/{id}/resume` (run in `WAITING_INPUT`) | `run_id`, `case_id`, `requested_by`, `pause_seq`, `reason` (sanitized, ≤500) | orchestrator: continue the paused run (**new in wave 3; not handled yet**) |
| `integration.webhook.received` | an accepted, verified webhook | `project_id`, `provider`, `receipt_id`, `event` (normalized, sanitized) | **this package** (`worker_handlers`): audit only; webhooks never start runs |
| `case.visual_timeline.build` | `GET /cases/{id}/visual-timeline` when the case's visual evidence changed (one message per evidence fingerprint) | `case_id`, `evidence_key` | **this package** (`worker_handlers`), run by the orchestrator worker, which carries tesseract and ffmpeg: `visual_lab.build`. A stale key is a no-op; a failed build is stored as `FAILED` with the reason and the next read re-queues it (at most 3 builds per evidence set) |
| `discovery.campaign.start` | also when an `ENABLE_DEPENDENCY_EGRESS` approval of a `WAITING_APPROVAL` campaign is approved (`discovery.reconcile_approval`) | unchanged | orchestrator: resume the campaign |

Wave 4 payload changes: `experiment.start` adds `fault` (the typed `FaultProfile`, from `fault` or a validated
`fault_profile`) and `fault_fingerprint`.

Audit operations added in wave 4: `case.conflict.resolve`, `capsule.export_approval_requested`,
`case.visual_timeline.requested`, `case.visual_timeline.ground` (recorded queries only),
`case.visual_timeline.correct`, `case.visual_timeline.overlays`.

`worker_handlers.create_handlers(ctx)` needs `ctx.database` (`bugclone_api.db.Database` of the control-plane DB); `ctx.settings.web_url` and `ctx.integration_transport` are optional. The visual timeline build uses `ctx.get_ports()` or `ctx.ports` (artifact store), falling back to `load_default_ports(ctx.settings)`, and `ctx.settings.tmp_dir` (or `ctx.home / "tmp"`) for scratch files. Typed failures raise `BugCloneError`; a provider rate limit raises `PublishRetryLaterError` (not a `BugCloneError`) so the worker retries.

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
- **Lazy ports:** sibling packages are wired on first use (`AppState.ports`, built in a thread by `ensure_ready`), so importing `bugclone_api.main` has no side effects. Tests inject `ports=`.
- **Upload validation** runs `bugclone_media.validate_upload_isolated` (separate process, timeout) by default. `ValidationReport.code` maps to HTTP: unsupported/mismatched/executable types → 415, size/ratio/decoder limits (incl. zip bombs) → 413, everything else → 422; `details.code` carries the media code.
- **Privacy gate on uploads:** `bugclone_privacy.leak_gate` decides; anything but `PASSED` sets `blocked_external` (images, PDFs and video are `NEEDS_REVIEW` by design). The gate is the first scan note (`privacy gate X`). Uploads above `UPLOAD_SCAN_MAX_MIB` are not scanned and stay blocked.
- **Sanitized copies:** text, NDJSON, YAML, SQL, XML, JSON and HAR uploads up to `UPLOAD_SANITIZE_MAX_MIB` get a redacted `PROJECT_SANITIZED` sibling (`sanitized_artifact_id`); developers can download it while the raw upload stays restricted.
- **Download tokens** come from `bugclone_artifacts` (`bcd1`); `sub` is `principal_id#credential_id`. A signing key shorter than 32 bytes is refused (503 with remediation) rather than silently regenerated.
- **Integrations config** stores `secret_ref` / `webhook_secret_ref` references only (`env:`, `file:`, `keyring:`); pasted secrets are rejected with 422 and never echoed. Changing settings, the secret ref or `enabled` clears `last_test_ok`. Connection tests never write to the provider.
- **Publishing is two-phase:** the request renders and sanitizes the exact payload (`Publisher.prepare`), stores it in `integration_publications` and asks for an approval bound to its `spec_hash` (202). Only the approval decision queues `integration.publish`. The worker validates and consumes the approval through `DbApprovalLedger` (own transaction, committed before the provider is called) and records the receipt in the same table (`DbPublishReceiptStore`), so a redelivered event never posts twice. Same idempotency key + same content returns the same approval; different content → 409 `IDEMPOTENCY_CONFLICT`. A rejected or expired request may be re-submitted.
- **Pending approvals are superseded** only by a newer request for the same case, run, action *and* destinations (a comment on issue #8 does not cancel the review of a comment on issue #7).
- **Webhooks:** only projects that opted in (enabled integration with `webhook_secret_ref`) accept deliveries; unknown projects and projects without opt-in get the same 403. Without `?project_id=` every opted-in project of that provider (max 100) is tried and the first verifying secret wins. Claims are `{project_id}:{delivery_id}` rows in `webhook_receipts`, inserted in the request transaction (a failed request releases its claim, so provider retries work); duplicates answer 200 without side effects. Failures (401/403) consume the per-IP auth-failure budget. Provider handshake keys (Slack `challenge`, GitHub ping) are returned together with `accepted` / `receipt_id`.
- **Experiments** are idempotent on `(project, idempotency_key)` (request hash over case + spec). Kind-specific rules: `cross_browser` needs ≥2 browsers, only `fault_injection` takes a `fault_profile` (≤16 KiB), seeds are unique and ≤ attempts. At most 5 active experiments per case (409). Cancelling a QUEUED experiment is immediate (`CANCELLED`), a running one becomes `CANCELLING` and the worker finishes it. While running, `result` shows the attempts so far with `strict_verdict = PENDING`.
- **Visual comparison** never resizes (different dimensions → `INCONCLUSIVE`), masks are normalized boxes, default pair = latest `reference_screenshot` vs latest `screenshot` linked to the case. It needs `artifact:read`, and `artifact:restricted-read` for restricted screenshots (raw uploads are restricted, so in practice owners) because the diff contains pixels of the actual image. A differing pair stores the diff PNG (role `other`, so it is never picked as an input later; classification = strictest input, at least `PROJECT_SANITIZED`) and links it to the case; it is content-addressed, so repeating the GET does not duplicate it.
- **Fix proposals** need a `COMPLETED` run of the same case. They are never applied: the only write path is `POST /fix-proposals/{id}/pull-request`, which builds a draft `PullRequestProposal` from the stored files and asks for a `CREATE_PULL_REQUEST` approval (publishing as above). A finished proposal is not overwritten by a late generator result.
- **Data governance (FP-32/FT-23)** follows `ProjectPolicy.data_governance`. Without it, the 0.9 behaviour stays: no masking, no download approvals.
  - **Secret scanning:** `secret_upload_action` decides what happens to uploads whose scan finds `SECRET_FINDING_KINDS`.
    - `restrict` (default): stored `blocked_external` with a note.
    - `reject`: 422 `secret_detected` with `details.finding_kinds`. The quarantined bytes are deleted, and the attempt is audited as `denied` after a rollback.
    - Deferred worker validation applies the same rule.
  - **Internal evidence:** evidence stored by workers through `store_internal` is scanned too. Findings escalate it to `PROJECT_RESTRICTED`. Capsules are exempt: their privacy gate decides.
  - **Masked views:**
    - Fixture tables match by table name, generic JSON under table `*`. Free text is one `$text` value at the default level and is always shown redacted.
    - Masks are `[MASKED:<level>]`, `<type>` or a dropped field. They never contain hashes of the value.
    - A principal without `artifact:restricted-read` sees a restricted artifact capped at `public`.
  - **Download approvals** (`requires_download_approval` classifications) are `DOWNLOAD_ARTIFACT` approvals.
    - They are per principal, single-use and bound to the artifact sha256.
    - The first `download-link` request answers 403 `APPROVAL_REQUIRED` with `details.approval_id`. The download consumes the approval.
    - Capsule archives keep their own `EXPORT_CAPSULE` approval.
  - **Revoking a token** stops access immediately: API and SSE requests answer 401, open SSE streams end at their periodic authorization re-check, and outstanding signed links return 403 (they are re-checked on use).
  - **Deletion** removes derived data:
    - datasets, candidates, reports, oracle runs, plans, activities/receipts, run events, fix proposals, experiments, observations, hypotheses, analyses, discovery data, integrations and tokens
    - exclusive artifacts and their sanitized siblings, and capsules
    - It scrubs run specs and audits a `DeletionManifest`. No search index exists (stated in the manifest notes), and audit events are kept.
    - Project deletion cancels discovery campaigns through `services.discovery.control_campaign` and stays pending until they are terminal.
  - **Retention:**
    - Artifacts are due by `created_at` under the *current* policy (`retention_at` is informational).
    - Artifacts still referenced by a case, or used by a non-terminal run (spec artifacts, source snapshots and their sanitized siblings), are kept and counted.
    - One run deletes at most 500 artifacts; `remaining_due` reports the rest.
    - Audit events are never pruned. DONE/DEAD outbox rows, webhook receipts and run events of terminal runs older than `metadata_days` are.
  - **Audit export verification** works offline on the exported bytes: sequence continuity, every `event_hash`, `prev_hash` linkage and the head hash.
- **Backups** contain restricted artifacts and private keys: treat them like the home itself. They are written `0600` (POSIX) and never contain the owner token.
  - The S3 backend's objects stay in the bucket; back them up with bucket versioning or replication.
  - SQLite migrations run with foreign-key enforcement off (SQLite's procedure for table rebuilds). After the migration `PRAGMA foreign_key_check` must be empty, and enforcement is restored before the connection is pooled.
- **`run.resume`** is only queued: one message per pause (`dedup_key = run.resume:{run_id}:{pause_seq}`). The API does not change the run status; the orchestrator moves the run out of `WAITING_INPUT` (to `INGESTING`, `PLANNING` or `PROVISIONING`, as `bugclone_domain.state` allows).
- **Wave 4 (contracts 0.11):**
  - **Reproduce status:** `DEDUPLICATED` takes precedence (the hand-off already existed), then
    `WAITING_APPROVAL` while the `LAUNCH_PLAN` approval is effectively pending, otherwise `QUEUED`.
  - **Dependency egress** (`ENABLE_DEPENDENCY_EGRESS`) is project-scoped and bound to the AppSpec hash; it is
    not single-use. An approved one for the same hash is reused without touching the campaign; a pending one
    is shared by every campaign waiting on the same hash. On approval the campaign goes back to `QUEUED` with a
    new `discovery.campaign.start` (the orchestrator re-provisions); on rejection or expiry it ends
    `POLICY_DENIED` with remediation. Only `QUEUED` or `PROVISIONING` campaigns start waiting for egress; a
    campaign already waiting on the same approval gets it back, any other state is a 409.
  - **`llm_calls`** is 0 from `begin_campaign` on and `null` for a campaign that never started; a negative
    increment is a 422.
  - **Capsule export state:** the pointer is shown only while the approval is pending. A rejected export is
    never re-requested silently: the caller builds a new capsule. Consumed, expired and superseded approvals
    are renewed on the next download link, because each download consumes one.
  - **Signing key:** the API reads only the public PEM; it never reads or derives from the private key, refuses
    a file containing private key material, and names only the file (not its directory) in errors.
  - **Conflict resolutions** are human decisions (service principals 403), idempotent through
    `idempotency_key` (stored in the observation data; a different body is 409), the note goes through the
    privacy redactor, and the latest resolution of a conflict wins. `bugclone_analysis` is imported lazily and
    only by the resolution route: a deployment without it answers 503 `BACKEND_UNAVAILABLE` with remediation
    there, while stored conflicts (written from the worker's `AnalysisResult.conflicts`) are still served.
  - **Experiments:** a failure or duplicate scenario with `rate = 0` cannot inject anything and is refused
    (`zero_rate`); duplicate delivery of POST/PATCH needs those methods listed in `only_methods`; a
    `differential` experiment without `variant_ref` is accepted and the executor ends it `BLOCKED` with the
    missing input. Validation errors carry locations and messages only, never input values.
  - **Metrics:** see HTTP conventions; the scrape token is a setting, not a principal, so it cannot be used
    anywhere else and needs no membership.
  - **`/me`** reports stored token scopes this server does not know in `unknown_scopes` (sorted, each cut to
    100 characters) instead of failing.
  - **Visual laboratory:**
    - The build runs on the worker (outbox `case.visual_timeline.build`) because OCR and keyframes need
      tesseract and ffmpeg, which the API image does not carry. The GET queues it lazily, once per evidence
      fingerprint (artifact ids, roles and sha256 of the validated visual artifacts linked to the case, at
      most 60), and keeps answering with the previous timeline (status `PENDING`) until the worker is done.
    - Rebuilds re-apply earlier human corrections and recorded grounding queries; corrections whose OCR line
      no longer exists are dropped with a note.
    - Every derived file (keyframes, diffs, overlays and the timeline JSON) is a PUBLISHED `other` artifact
      with the strictest classification of its sources (never `public_fixture`), linked to the case and
      content-addressed. `other` keeps renderings out of later builds and comparisons.
    - Timeline observations are upserted as case observations under their deterministic ids, so the next
      analysis sees OCR text with its reviews. OCR is never `CONFIRMED` without a human `confirm`.
    - Reading the timeline shows evidence content, so every source artifact is checked with
      `content=True` (`artifact:restricted-read` for restricted screenshots, which raw uploads are).
    - Grounding answers anyone with `artifact:read`; only callers with `case:write` on an active project
      change the stored timeline (`recorded`).
    - Corrections are human reviews (the author is the caller; service principals 403); replaced text and the
      reason go through the privacy redactor. Overlays are refreshed with `refresh_overlays` right away.
    - `POST .../overlays` renders at most 50 frames per request (a note names the rest) and stores the new
      comparison on the timeline (same id as the worker's comparison of that pair, so it replaces it).
    - Idempotency keys of corrections and overlay requests are kept on the timeline row (latest 200).
    - A failed build is recorded as `FAILED` with the error type and remediation; the worker job itself is
      not retried. The next read re-queues it, at most 3 builds per evidence set (`attempts`), after which it
      stays `FAILED` until the visual evidence changes.
- **Adapter validation** never imports plugin code: trust is evaluated on distribution metadata of the `bugclone.adapters` entry point with the same name. Builtin → `supported`; digest-pinned → `supported`; allow-listed but unpinned → `INSTALL_ADAPTER` approval for `?project_id=` (202, `approval_id`), and after approval `experimental` (allowed, never `trusted`); everything else `blocked`. Approvals are recorded per project in `adapter_installations` (`kind = plugin`, `name` = distribution, `manifest.approved_projects`); workers should pass only the run's project approvals to `AdapterRegistry(install_approvals=…)`. A client-supplied `manifest.trusted` is ignored. An invalid trust policy file is a 503 with remediation, never silently ignored.

## Contract gaps

Resolved in wave 4: `FindingReproduceOut` (reproduce no longer answers `FindingOut`), `FindingOut.reproduction_run_id`,
`InvariantOut.approval_id`, `CampaignOut.pending_approval_type` / `llm_calls`, `SigningKeyOut`,
`CapsuleManifestOut` on the manifest route, `AnalysisOut.conflicts` / `ConflictResolutionCreate` /
`ConflictResolutionOut`, the 0.11 `ExperimentCreate` fields with `FaultProfile`, `MeOut.unknown_scopes` and the
visual laboratory DTOs (`VisualTimelineOut`, `GroundingRequest`, `GroundingResultOut`, `ManualCorrectionCreate`,
`OverlayRequest`, `OverlayOut`). No local tolerant model was needed.

Resolved in wave 3: `FixProposalOut` (queue states and artifact fields), `ArtifactScan.gate`, `PublicationOut`, `WebhookAck`, `PullRequestCreate`, `AdapterValidationOut`, `MeOut`, `AuditExportOut`, `InternalArtifactStore` (`ports.ArtifactStorePort` is an alias) and `UploadValidation` (`ports.ValidationOutcome` is an alias) now come from `bugclone_domain`, and the wire format is unchanged.

Still open:
- The generic publish request (`routers.integrations.IntegrationPublishRequest`) has no domain DTO.
- `ExperimentResult.strict_verdict` is a free string; `PENDING` is used for partial results of a running experiment.
- `ports.ScanOutcome` summarizes the `bugclone_privacy.leak_gate` `PrivacyReport` (`gate`, finding kinds, notes) and is local.
- `ports.rejection_class(code)` maps `UploadValidation.code` to 422/415/413.
- `ports.load_default_ports` uses:
  - `bugclone_artifacts.make_store`
  - `bugclone_media.validate_upload_isolated` / `parse_har` / `tool_availability`
  - `bugclone_privacy.leak_gate` / `scan_text` / `scan_json`
- The orchestrator's `WorkerContext` is not a shared type yet; `worker_handlers` only relies on `ctx.database`, `ctx.settings` (`web_url`, `tmp_dir`), `ctx.integration_transport`, `ctx.get_ports()` / `ctx.ports` and `ctx.home` (duck-typed).
- `VisualTimelineOut.status` is a `Literal`; the stored row keeps it as a string column.
- The GAP-03 metric names are documented here and in `bugclone_api.metrics`, not in a shared metrics contract in `packages/domain`.

## Cross-package requests

Handled here in wave 3:
- `GET /cases/{id}/approvals?status=`
- `outbox.renew_claim` / `outbox.dead_letter`
- run-less activities (`Activity.scope`, migration `0003`, with an autogenerate no-diff test)
- `POST /runs/{id}/resume`
- Windows long-path safety in `build_git_snapshot` and in the filesystem CAS `.refs` markers (`StoragePathTooLongError`, 503 instead of 500)

Handled here in wave 4:
- media-worker: `UploadValidation.reason_code` is populated (`ports._to_outcome` reads it)
- discovery: `CoverageSnapshot` `unvisited` / `unsupported` / `notes` are filled; `request_dependency_egress`
  and the `approval.decided` reconcile hook exist; `add_llm_calls` counts model calls
- the approval list filters, the capsule export state, the signing-key route and the experiment validation

Open for other packages:
- **orchestrator:**
  - handle `run.resume`
  - use `activities.begin(scope=...)` for run-less work
  - call `outbox.renew_claim` from long handlers and `outbox.dead_letter` for permanent failures
  - optionally wire `Ports.scan_bytes` (`ports.privacy_bytes_scanner`) in its own `Ports`, so worker-stored evidence is scanned
  - send the typed `ExperimentCreate.fault` (`FaultProfile`): free-form `{"service", "fault"}` profiles are now a 422
  - call `services.discovery.request_dependency_egress(session, campaign, app_spec_hash=..., reason=...)` when an
    offline image build fails, resume on `discovery.campaign.start`, and report model calls with
    `discovery.add_llm_calls`
  - keep loading the `bugclone.worker_handlers` entry points: `case.visual_timeline.build` runs there and needs
    `ctx.get_ports()` (artifact store) and the media tools of the worker image
- **Python / TS SDK, MCP, web:** `POST /discovery/findings/{id}/reproduce` now answers 202 `FindingReproduceOut`
  (`status`, `case_id`, `run_id`, `plan_id`, `approval_id`); clients that parse `FindingOut` fail.
  `download_capsule` can rely on `pending_approval_id` being `null` once the export approval is decided.
  Regenerate the types from the 0.11 `/schemas/api` files.
- **stack builder:** a Prometheus job for `/metrics` with `BUGCLONE_METRICS_TOKEN_FILE` (example above), and the
  capsule public key shared with the API (`BUGCLONE_CAPSULE_SIGNING_PUBLIC_KEY_FILE`, read-only mount of
  `keys/capsule-ed25519.pub.pem`; never the private key).
- **root:** add `bugclone-analysis` to the `bugclone-api` dependencies and relock, so API images carry the
  conflict resolution route (it answers 503 with remediation without it).
- **MCP:** expose the case approvals `status` filter and `GET /artifacts/{id}/masked-view`.
- **benchmarks:** read `AnalysisOut.status`.

## Known limitations

- Rate limiting (per-principal and per-IP token buckets) is held in process memory by default (`BUGCLONE_RATE_LIMIT_BACKEND=memory`). With several API worker processes (`BUGCLONE_API_WORKERS` > 1, required to be paired with the shared backend) or several replicas, set `BUGCLONE_RATE_LIMIT_BACKEND=database`: the buckets then live in an `UNLOGGED` PostgreSQL table (`rate_limit_buckets`, keys stored as SHA-256 digests) and every process draws from them, one statement per request. The Compose stack runs two workers with the shared backend. SQLite installations keep the in-process backend.
- `bugclone_artifacts`, `bugclone_media` and `bugclone_privacy` are dependencies but are imported lazily. If one is broken or missing in a deployment:
  - uploads return 503 (no store), or stay `QUARANTINED` with an `artifact.validate` job (no validator)
  - unscanned artifacts are flagged `blocked_external`
  - `/capabilities` reports each missing component as `blocked` with remediation text
- Text redaction falls back to a built-in regex redactor (reported as `experimental`) when `bugclone_privacy` is absent.
- The API only queues work. `run.*`, `case.analyze`, `capsule.build`, `artifact.validate`, `*.delete`, `experiment.*`, `fix_proposal.generate` and `run.resume` are executed by the orchestrator and workers (other packages); until they register handlers, experiments and fix proposals stay `QUEUED` / `PENDING`.
- Webhook bodies are limited by `MAX_JSON_BODY_BYTES` (1 MiB default), below the dispatcher's 5 MiB cap; large GitHub push payloads are answered 413.
- On Windows the filesystem CAS and git snapshots use extended-length paths near `MAX_PATH`. A path the host still refuses is a typed 503 (`StoragePathTooLongError`, with remediation). Third-party tools that run on those paths (git) may still need LongPathsEnabled.
- An `IntegrationUnavailableError` (timeout / 5xx) during publishing leaves the approval consumed (the content may have been posted) and marks the publication `FAILED`; a human re-requests it. Only provider rate limits are retried automatically.
- Backups are on demand (`backup` from cron or a scheduler); there is no built-in schedule. The RPO equals the backup interval.
- The drill restored onto the same host into a fresh home. A restore onto a separate host has not been run.
- `--exclude-restricted` backups restore artifacts without bytes (by design); downloads of them fail with not-found.
- Data-governance masking covers JSON (fixtures and generic JSON) and text. Binary evidence (images, PDFs, archives) gets 415 from the masked view, and only the classification and download approval protect it.
- SSE fan-out polls the database (default 0.5 s), with no LISTEN/NOTIFY.
- The visual timeline stays `PENDING` until a worker with the API handlers runs the build; the API process never
  runs OCR or ffmpeg itself. Real OCR and keyframe extraction are tested in the media container tests; the API
  tests use stand-in tesseract and ffmpeg scripts.
- Corrections and overlays copy the needed frame images from the artifact store into `{home}/tmp` for each
  request (at most 50 overlays per request).
- `bugclone_analysis` is not a dependency of the API package yet (see Cross-package requests): without it the
  conflict resolution route answers 503 with remediation.

## Host notes

No Windows Application Control problems were observed:
- SQLAlchemy 2.0.59, aiosqlite, asyncpg, cryptography (via `pyjwt[crypto]`) and uvicorn all load.
- `temporalio` is never imported by this package.
- psycopg is not used.

## Tests

```bash
uv run pytest apps/api                 # SQLite + docker-marked PostgreSQL variant (skipped without Docker)
uv run pytest apps/api -m "not docker"   # includes test_uploads_real.py with the real sibling packages
uv run ruff check apps/api migrations && uv run ruff format --check apps/api migrations
```

`test_visual_lab_api.py` uses the real sibling packages (`real_ports=True`) with synthetic Pillow screenshots;
OCR lines come from a PNG text chunk read by a stand-in tesseract, and keyframes from a stand-in ffmpeg.

How the tests run:
- **SQLite:** a temporary copy of a migrated template database per test, httpx `AsyncClient` over `ASGITransport`, and in-memory fakes for the sibling ports.
- **PostgreSQL:** starts `postgres:16-alpine` as `bctest-api-pg-*` on an ephemeral loopback port and always removes it.
