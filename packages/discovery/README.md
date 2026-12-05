# bugclone-discovery

Autonomous Bug Discovery of BugClone (Master §21; BD-01–BD-24, DT-01–DT-18). Given only an approved
source snapshot (`bugclone.app.yaml`, OpenAPI, synthetic role accounts, reference fixture, declared
invariants) it explores the application **inside the BugClone sandbox**, finds invariant violations
without a bug report, deduplicates them into findings, measures coverage and hands strict candidates
to the reproduction pipeline (§7) as a case with a reviewed `TestPlan`. Synthetic data only: never
production, never real credentials, never external side effects.

Depends on `bugclone-domain`, `bugclone-oracle`, `bugclone-adapter-sdk`, `bugclone-runner` and (for
the worker and CLI) `bugclone-api`.

## Public API

| Entry point | Purpose |
|---|---|
| `load_app(root, *, source=None) -> LoadedApp` | Manifest, OpenAPI, schema, fixture, dataset schema and declared invariants of a snapshot. |
| `build_app_model(openapi, ...) -> AppModel` / `Operation` | State/action model: typed operations, roles, accounts, resource production/consumption (ID chaining), tables, fixture ids; unresolved elements reported as unknown (BD-02/03). |
| `InvariantSet.build(user, model, dataset_schema, *, builtins, store_enabled)` | User invariants (store predicates compiled to read-only SQL, API invariants as oracles), mined numeric relations (AI-proposed, never strict) and built-in rules. |
| `DiscoveryEngine(campaign_id, model, spec, invariants, sandbox, recorder, ...)` / `EngineConfig` | The campaign loop: deterministic episodes per strategy, adaptive steps, coverage-guided selection, budget and control checks, triage replay; returns `CampaignResult`. |
| `Sandbox` / `DockerSandbox` | One isolated environment per campaign on `bugclone_runner`; fresh schema + fixture + synthetic tokens per episode, tokens in memory only. |
| `Recorder` / `MemoryRecorder` / `Progress` | Persistence seam (episodes, steps, findings, triage, checkpoints, phases, control); `MemoryRecorder.graph()` exports the state graph reproducibly. |
| `FindingBook`, `EngineFinding`, `Violation` | Dedup by normalized signature (rule, invariant@version, operation, status class, error code, predicate); classification into `EXPECTED_BEHAVIOR` / `CANDIDATE` / `NEEDS_ORACLE_REVIEW` / `OBSERVATION` / `INFRA_ERROR`. |
| `derive_oracle(payload) -> OracleSpec`, `build_test_plan(...) -> TestPlan` | Finding → reproduction oracle (store, API, idempotency, 5xx, schema, disclosure, input-validation, undeclared-status rules) with negative control and 3 repetitions. |
| `CronSchedule`, `next_run(expr, after)` | 5-field cron (UTC) for campaign schedules. |
| `bugclone_discovery.bench`: `GroundTruth`, `score_findings`, `bench_spec`, `run_campaign`, `run_bench`, `docker_sandbox_factory`, `BenchReport`, `BenchScore` | Run one campaign on a demo and score precision / recall / F1 against planted defects. |
| `bugclone_discovery.worker:handlers(ctx)` | Outbox handlers (entry point `bugclone.worker_handlers: discovery`). |
| `bugclone_discovery.replicas.WarehouseReplica`, `bugclone_discovery.testing.InProcessSandbox` / `SqliteStore` | In-process replica of `examples/warehouse-crm` (defects toggleable) for sandbox-free tests and the `--inprocess` bench. |

## Strategies

| Strategy | What the engine does |
|---|---|
| `model_based` | Model-based stateful API exploration: picks the next operation whose consumed resources exist, chains synthetic IDs from responses, scores novelty (unseen operation×role×status cells, newest resource, production). |
| `multi_actor` | Two independently authenticated sessions of the same role interleave each mutating step on sibling resources (deterministic schedule), plus role probes. |
| `async_fault` | Replays keyed requests (idempotency keys such as `event_id`) and compares store snapshots before/after the replay (duplicate delivery). |
| `boundary_values` / `property_based` / `functional_fuzz` | Relational and boundary values (min/max ±1, zero, negative, wrong type, enum violations, missing required fields) from the request schema; rejected input is distinguished from crashes and inconsistencies. |
| `coverage_guided`, `metamorphic` | Role-probe and replay-all variants of the model-based walk. |
| `differential`, `ai_guided` | Not supported: reported in `CoverageReport.unsupported`, never faked. |

Invariants are checked after every step: built-ins (no 5xx, response schema conformance, authz
non-disclosure on 401/403/404, list totals, schema-invalid input accepted, undeclared statuses,
idempotency of keyed replays), user store predicates via read-only SQL (`store_observation`), API
invariants via their oracle, and numeric relations mined from the reference fixture.

## Worker (`bugclone_discovery.worker`)

`handlers(ctx)` returns `discovery.campaign.start`, `discovery.campaign.control` and
`discovery.finding.reproduce`. The start handler:

1. `QUEUED → PROVISIONING` (`services.discovery.begin_campaign`; a crashed campaign resumes from durable
   progress through `PAUSED → PROVISIONING`).
2. Extracts the campaign source snapshot into `ctx.home/work/discovery/<campaign>` (regular files only,
   no absolute/`..`/drive paths, 20 000 files / 512 MiB limits) and loads the app.
3. Selects invariants (`effective_invariants`: declared, registry-approved and, when named in
   `DiscoverySpec.invariants`, registry proposals awaiting approval) and provisions a `DockerSandbox`
   through `ctx.runner_factory()`; dependency egress for the image build only with an approved
   `ENABLE_DEPENDENCY_EGRESS` of the project bound to the campaign's AppSpec hash (its services must
   cover the app's build services). When the offline build fails, the campaign calls
   `services.discovery.request_dependency_egress(session, campaign, app_spec_hash=..., reason=...)`
   (INTERFACES 3): the campaign waits in `WAITING_APPROVAL` and the orchestrator queues it again on
   `approval.decided`; without that API function it ends `FAILED` with a remediation naming the
   approval and the hash.
4. Runs the engine with `DbRecorder` (one short transaction per event, retried on stale versions):
   `PROVISIONING → EXPLORING → TRIAGING → VERIFYING → COMPLETED`; budget stops → `BUDGET_EXHAUSTED`,
   cancel → `CANCELLED`, infrastructure → `FAILED`, policy → `POLICY_DENIED` (all with a sanitized
   `stop_reason` and remediation).
5. Hands strict candidates whose triage replay matched off to reproduction
   (`services.discovery.reproduce_finding`, idempotency key `auto:<finding>`), then removes the work dir.

`reproduce` enqueues a `discovery_verify` run (idempotency `discovery-finding:<id>`, inside
`ctx.activity`) bound to the submitted plan and records the triage reference signature. `control`
resumes a re-queued campaign and finalizes `CANCELLING → CANCELLED` when no fresh episode is running.

## API (in `apps/api`)

`routers/discovery.py` and `routers/invariants.py` (scopes `discovery:read` / `discovery:write`;
objects of invisible projects answer 404):

| Route | Notes |
|---|---|
| `POST/GET /projects/{id}/discovery/campaigns` | Idempotent create (201/200, 409 on a reused key with a different spec); non-human principals, `ai_guided`, fault and device capabilities need a `START_DISCOVERY` approval; status filter, cursor pages. |
| `GET /discovery/campaigns/{id}`, `POST …/{pause,resume,cancel}` (202) | Decided approvals applied lazily on read; transitions only through `bugclone_domain.state`; outbox `discovery.campaign.control`. |
| `GET …/coverage`, `GET …/findings` | Latest coverage snapshot; findings with status/severity filters (reproduction verdicts adopted on read). |
| `GET /discovery/findings/{id}`, `POST …/review`, `POST …/reproduce` (202) | Review is a human decision (`confirm_rule`, `expected_behavior`, `dismiss`, `duplicate`, `split`); reproduce creates the case + plan + `LAUNCH_PLAN` approval and emits `discovery.finding.reproduce`. |
| `GET/POST /projects/{id}/invariants` | Versioned registry; always stored `PROPOSED`, approved only by an `APPROVE_INVARIANT` decision; `AI_PROPOSED` cannot claim approval. |
| `GET/POST /projects/{id}/discovery/schedules` | Cron schedule plus a `START_DISCOVERY` approval of its spec; `python -m bugclone_discovery schedules tick` starts due campaigns. |

## CLI

```
python -m bugclone_discovery model examples/warehouse-crm
python -m bugclone_discovery bench examples/warehouse-crm --truth packages/discovery/tests/data/warehouse-crm.ground-truth.json [--inprocess] [--seed N] [--allow-build-egress]
python -m bugclone_discovery schedules tick [--home DIR]
```

Exit codes: 0 ok, 1 benchmark gate (`--min-precision`, `--min-recall`) missed, 2 validation/unsupported,
3 backend unavailable.

## Benchmark (measured)

Ground truth: `tests/data/warehouse-crm.ground-truth.json` (defect A allocation over-commit, defect B
duplicate carrier event). Campaign: `bench_spec` (all three roles, `rest_contract` + `store_observation`,
`model_based`, `multi_actor`, `async_fault`, `boundary_values`, 8 episodes, 400 actions).

| Target | Seeds | Precision | Recall | Claims on the fixed app |
|---|---|---|---|---|
| In-process replica | 20260420, 1–11 | 1.0 | 1.0 | 0 |
| Docker sandbox (`examples/warehouse-crm`, `tests/test_docker_e2e.py`, ~5 min) | 20260420 | 1.0 | 1.0 | not run (in-process only) |

Claims are `CANDIDATE`, `NEEDS_ORACLE_REVIEW` and `VERIFIED_DEFECT` findings; one defect may be exposed
by several rules (e.g. `shipped-lte-order-v1`, `shipment-idempotency-v1` and `builtin-idempotency` for
defect B), each of which counts as a true positive.

## Decisions

- **Adaptive stepping on the host.** The runner's `save_as` stores whole JSON values and `{var}`
  substitutes whole values, so the engine plans one `ExecutablePlan` per step and chains IDs on the
  host instead of compiling a whole episode up front.
- **Multi-actor = deterministic interleaving.** The runner serializes plans per runtime, so two sessions
  of the same role interleave within a step; true parallel races are not claimed (DT-08 evidence is the
  recorded schedule).
- **Fresh state per episode.** Every episode resets the schema, reloads the reference fixture and mints
  new synthetic tokens; tokens live only in an in-memory vault consulted by the runner.
- **Strictness.** Only approved, non-AI invariants (and built-in contract rules) yield `CANDIDATE`
  `strict`; mined relations and unapproved rules yield `NEEDS_ORACLE_REVIEW`. Nothing is ever marked
  `VERIFIED_DEFECT` by discovery: only a linked reproduction run with `VERIFIED_REPRODUCTION` promotes a
  finding: when that run ends the worker adopts its verdict (and reads adopt it lazily), and only a
  COMPLETED `DISCOVERY_VERIFY` run of the finding's case, enqueued for that finding, whose own stored
  verification shows >= 3 matching replays, a passing negative control and a recorded reference
  signature, makes it `VERIFIED_DEFECT`.
- **Manifest invariants.** Invariants committed in the immutable source revision keep their declared
  review status (they are versioned contracts like a test file); `AI_PROPOSED` ones stay `PROPOSED`
  until approved in the registry; registry versions win; `DiscoverySpec.invariants` restricts the set and
  an unknown id fails the campaign with remediation.
- **Authorization evidence.** 2xx and 409 prove a role may perform an operation (409 is a state conflict
  raised after authorization); 404/422 do not (non-disclosure, pre-handler validation).
- **Triage before handoff.** Strict candidates are replayed in a fresh episode state and compared with
  the derived oracle; only `MATCHED_FAILURE` candidates are handed off automatically. Others can be
  handed off by a reviewer via `POST …/reproduce`.
- **Coverage honesty.** Endpoint/action/role denominators come from OpenAPI and the manifest; states and
  transitions have no denominator; source coverage is reported `unknown`; "zero findings is not proof"
  is part of every report.
- **Schedules.** Cron is UTC, 5 fields; an expression that never fires within nine years is invalid.
  A schedule's campaigns are pre-approved by the schedule's `START_DISCOVERY` approval.
- **Campaign state machine.** All transitions go through `bugclone_domain.state.check_campaign_transition`;
  a concurrent pause/cancel always wins over the worker's next transition.
- **Actor tokens from `AppSpec.auth`.** The sandbox mints tokens for the accounts of the typed
  `AppSpec.auth` (`AuthSpec.accounts`, else the manifest's bearer accounts, else
  `AppSpec.synthetic_accounts`) through `runner.issue_actor_tokens` when the runner offers it (a refused
  issue is a typed infrastructure failure with its exit code), else through the issue plan; the manifest
  auth block is the fallback while `AppSpec.auth` is unset. `AuthSpec.token_table` is dropped from the
  dataset schema and the fixture.
- **Named proposals run (DT-07).** A campaign may name an AI-proposed invariant that is not yet approved;
  it runs as `PROPOSED` (latest registry version), and its findings stay `NEEDS_ORACLE_REVIEW`
  (`InvariantSpec.supports_strict_verification()` is false), never `CANDIDATE` or `VERIFIED_DEFECT`.
- **Build egress per AppSpec.** Only an egress approval whose scope `spec_hash` is the snapshot's
  canonical AppSpec hash is accepted (before, any approved egress of the project was). The hash is the
  one reproduction runs compute (`canonical_app_spec_hash`: the app adapters' `inspect` of the snapshot,
  which adds the adapter version and notes to the manifest AppSpec; the campaign's own AppSpec when the
  adapters are not installed). One approval therefore serves the campaign and the `DISCOVERY_VERIFY`
  runs of its findings; a changed AppSpec needs a new review. Found by the Docker e2e: with the
  manifest-only hash, every verification run asked for a second approval.
- **Hand-off receipts.** `reproduce` runs as a durable scoped activity (`finding:<id>`), so a redelivered
  hand-off never enqueues a second run.

## Contract gaps

- Resolved in wave 3: the worker types against `bugclone_orchestrator.context.WorkerContext` (imported
  only for type checking: the orchestrator loads this package through its plug-in entry point, so a
  runtime import would be circular); the orchestrator executes `DISCOVERY_VERIFY` runs like `reproduce`
  against the recorded triage reference and adopts the verdict into the finding when the run ends;
  it fires due schedules every `schedule_interval_s` and reconciles campaigns and schedules on
  `approval.decided` (see `workers/orchestrator/README.md`).
- `CoverageSnapshot` has no columns for unvisited/unsupported/notes; they are encoded in the summary
  snapshot row (`metric_kind="summary"`) and decoded by `services.discovery.coverage_report`. The worker
  writes every `CoverageReport` (metrics, unvisited, unsupported, notes) through `record_coverage`.
- `services.discovery.request_dependency_egress` (INTERFACES 3) is the API builder's; the worker
  feature-checks it (see Worker, step 3).
- `CampaignOut.llm_calls`: the engine makes no model call (deterministic strategies only, `ai_guided` is
  unsupported), but the campaign row has no counter; the API sets the field (requested from api).
- No per-step evidence artifacts are written (episode/step rows, occurrence contexts and
  `discovery:<campaign>/<episode>#step<n>` references are stored instead).

## Known limitations

- UI crawl (`ui_actions`) needs a browser-capable runner profile: reported unsupported, API discovery runs.
- `differential` and `ai_guided` strategies, `fault_scenarios` and `device_actions` are reported
  unsupported (no certified adapter / no model in the loop).
- Sequence/data reduction (BD-18) and capsule export are left to the reproduction pipeline.
- The in-process replica exists only for `warehouse-crm`; other demos run in Docker.
- Store observation requires a declared database service; without it store invariants are skipped and
  reported unsupported.

## Tests

`uv run python -m pytest packages/discovery apps/api/tests/test_discovery_api.py` — unit, engine,
handoff-oracle and bench tests run without Docker on the in-process replica.
`tests/test_docker_e2e.py` (markers `docker`, `slow`, `e2e`) runs a campaign on the real
`examples/warehouse-crm` sandbox; it is skipped without a Linux Docker engine and force-removes every
resource labelled with its `bctest-` executor id. `tests/test_sandbox_auth.py` covers the `AppSpec.auth`
token declaration and `tests/test_proposed_invariants.py` the DT-07 campaigns; the worker paths that
need the API (build egress request, proposals from the registry) are tested in
`workers/orchestrator/tests/test_discovery_link.py`, and
`workers/orchestrator/tests/test_e2e_discovery_negative_docker.py` runs the Demo Order System aggregate
invariant through hand-off to `VERIFIED_DEFECT` in Docker.
