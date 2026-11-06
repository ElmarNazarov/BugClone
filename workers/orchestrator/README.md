# bugclone-orchestrator (`workers/orchestrator`)

The durable workflow worker of BugClone. It consumes the API's transactional outbox, drives runs
through `ReproduceWorkflow`, the capsule REPLAY run and the VERIFY_FIX run, and records everything
through `bugclone_api.services.runs`. It also offers standalone capsule replay and fix verification
(guide §5; Master §7.2–7.7 and §11).

The LLM is never the judge. Verdicts come only from `bugclone_oracle.DefaultOracleEvaluator` over
runner receipts, aggregated by `aggregate_verification`. Infrastructure failures are never treated
as a match.

## Public API

| Entry point | Purpose |
|---|---|
| `build_context(settings=None, *, config=None, executor_id=None, database=None, metrics=None) -> WorkerContext` | Production wiring: DB, artifact store, `DockerRunner`, engine client, oracle, metrics |
| `WorkerContext` | `settings`, `database`, `home`, `executor_id`, `artifacts`, `oracle`, `runner_factory`, `engine_factory`, `config`, `metrics`; `await activity(run_id, logical_key, fn)` runs `fn` at most once per key |
| `LocalExecutor(ctx, *, handlers=None, plugin_entry_points=None, drive_runs=True)` | Default backend: `run_once()`, `run_forever()`, `reap()`, `heartbeat()`, `claim_run()` |
| `replay_capsule(path, *, repetitions=None, profile=None, work_dir=None, home=None, timeout_seconds=None, public_key_pem=None, require_signature=False, expected_manifest_hash=None, source=None, allow_dependency_egress=False, runner=None) -> ReplayResult` | INTERFACES 3 |
| `verify_fix_capsule(path, *, source, ..., baseline_source=None, allow_dependency_egress=False, runner=None) -> FixVerificationResult` | INTERFACES 3 |
| `python -m bugclone_orchestrator worker [--home] [--once] [--concurrency N]` | Local worker. `--once` drains, prints a JSON report and exits |
| `python -m bugclone_orchestrator temporal-worker [--home] [--address] [--namespace] [--task-queue]` | Temporal backend. Prints BLOCKED JSON (exit 13) when `temporalio` is missing |
| `python -m bugclone_orchestrator replay <capsule> [--json] [--source DIR] ...` | Standalone replay. Exit codes come from `ExitCode` (`DEFECT_REPRODUCED` = verified again) |
| `python -m bugclone_orchestrator verify-fix <capsule> --source DIR [--baseline-source DIR] [--json] ...` | Standalone fix verification |

`ReplayResult` and `FixVerificationResult` are pydantic models with these fields:

- **Common:** `status` (COMPLETED / FAILED / POLICY_DENIED / CANCELLED), `blocked`, `error_code`, `message`, `remediation`, `exit_code`.
- **Capsule identity:** `capsule_id`, `manifest_hash`, `capsule_verdict`, `signature_verified`, `source`, `source_verified`.
- **Report:** `reasons`, `limitations`.
- **ReplayResult only:** `verdict`, `repetitions`, `verification`, `results`, `negative_control`, `matches_capsule`.
- **FixVerificationResult only:** `verdict`, `baseline_still_fails`, `baseline`, `on_patch`, `patch_control`.

## Worker handler plug-ins (INTERFACES 1)

- **Registration.** The entry-point group is `bugclone.worker_handlers`, and each value is `"module:factory"`.
- **Factory contract.** `factory(ctx)` returns, or awaits to, a `Mapping[str, async handler(payload)]`.
- **Error handling.** A handler raises a `BugCloneError` subclass for a typed failure; the message is dead-lettered at once. Any other exception is retried with exponential backoff and dead-lettered after the message's `max_attempts`.
- **Precedence.** Built-in handlers always win, and an event type without a dot is ignored.
- **Failed plug-ins.** A plug-in that cannot be imported or returns something other than a mapping is reported (`LocalExecutor.plugin_reports`) and skipped, never fatal.
- **Discovery.** `discovery = "bugclone_discovery.worker:handlers"` is declared here and loaded defensively.

The built-in handlers cover these events:

- `run.start`, `run.cancel`, `run.terminal`
- `case.analyze`, `capsule.build`, `artifact.validate`
- `case.delete`, `project.delete`
- `approval.decided`

## How it works

**Outbox.**
- Messages are claimed with a claim token and marked `DONE`; failures use `mark_failed` with backoff and end `DEAD`.
- The claim lease is extended while a handler runs.
- Events without a registered handler are not claimed, so they wait for their consumer.

**Runs.**
- The run row is the queue. `runs.claim_next` applies the per-project concurrency cap.
- A crashed worker's run is claimed again once its lease expires.
- Every side effect is an activity with a logical key: provisioning, introspection, each evaluation, budget reservations, packaging. A resumed run therefore never repeats completed work (T-19).
- Evaluations that end in an infrastructure outcome fail their activity instead of completing it. They are retried `infra_retries` times. At the baseline the run is retried, never judged.

**ReproduceWorkflow stages:**
1. Ingest and plan. An approved `TestPlan` is required; without one, the analysis package proposes a plan or NEEDS_INPUT.
2. Approve: a human LAUNCH_PLAN approval through `submit_plan`, reused when the scope is unchanged.
3. Provision.
4. Baseline on the reference fixture.
5. Synthesize, when the reference does not reproduce.
6. Reduce with the engine, down to a one-minimal dataset.
7. Verify: at least 3 independent replays, a generated negative control, then `aggregate_verification`.
8. Package: leak gate, then a signed `.bcz` with an EXPORT_CAPSULE approval.
9. Clean up, on every terminal path.

**Waiting.**
- Paused runs (WAITING_APPROVAL, WAITING_INPUT) release their lease and their sandboxes.
- An `approval.decided` event, or the reaper, moves them back to PLANNING; a resumed run provisions again.

**Cancellation.**
- Cancellation is cooperative: `run.cancel` signals the driver in-process, and `RunHandle.checkpoint()` checks the database before every activity.
- Sandboxes are always cleaned.

**Budgets.**
- `reserve_usage` is called before every candidate evaluation; wall-clock time is charged at checkpoints.
- If the budget runs out before anything reproduced, the run ends BUDGET_EXHAUSTED.
- If it runs out during reduction, the best verified dataset is kept. The dataset status is `budget_exhausted` and the limitation is reported.

**Reaper.** Every `reaper_interval_s`, the reaper:
- cleans expired sandboxes (`runner.reap_expired`, plus recorded sandboxes of finished or paused runs);
- fails stale activity leases;
- releases expired worker leases;
- ends runs whose approval expired or was rejected as POLICY_DENIED;
- resumes WAITING_INPUT runs whose case received new input.

**Temporal backend.**
- `BugCloneRunWorkflow` runs the same run driver as a single activity (`bugclone.drive_run`) for each claim.
- It waits on a `resume` signal while the run is paused.
- The outbox is still consumed by a `LocalExecutor` with `drive_runs=False`. Its `run.start`, `approval.decided` and `run.cancel` handlers start or signal the workflow.

**Metrics (GAP-03).** The Prometheus registry (`WorkerMetrics.render()`, and an optional `metrics_port`) exposes these metrics; when an OpenTelemetry meter is installed, they are mirrored to it.

- `bugclone_runs_total{outcome,profile}`
- `bugclone_run_duration_seconds`
- `bugclone_oracle_runs_total{outcome}`
- `bugclone_queue_depth`
- `bugclone_active_sandboxes`
- `bugclone_cleanup_failures_total`
- `bugclone_sandbox_denials_total{rule}`
- `bugclone_model_tokens_total{direction}`
- `bugclone_worker_heartbeat_age_seconds{worker_id}`

**Logs.**
- Logs are JSON lines through `bugclone_privacy.RedactingLogFilter`. Exceptions are logged as a type name plus a redacted message.
- Error text stored on activities and outbox messages is redacted the same way.
- Logs never contain dataset values, uploads or tokens.

**Configuration.** Use `BUGCLONE_ORCHESTRATOR_<FIELD>` (see `OrchestratorConfig`):

- `concurrency`
- `run_lease_s`, `activity_lease_s`, `outbox_lease_s`
- `reaper_interval_s`
- `max_run_retries`
- `retry_base_s`, `retry_max_s`
- `infra_retries`, `max_consecutive_infra`
- `max_synthesis_candidates`
- `metrics_port`

The worker id comes from `BUGCLONE_WORKER_ID` (default `worker-<host>`).

## Decisions

- **One worker process per executor id.** `InstanceLock` takes `{home}/locks/worker-<id>.lock`. Sandboxes, activity leases and the reaper are scoped to the executor id, so a second process with the same id fails with remediation.
- **Dependency egress is offline-first.** Images are built with `build_network: none` first. If that build fails, the run asks for a case-scoped `ENABLE_DEPENDENCY_EGRESS` approval (spec hash = AppSpec hash) and routes through RETRYING → PLANNING → WAITING_APPROVAL. After approval it provisions with egress for the build only; the runtime network stays isolated.
- **`approval.decided`.** Approved moves the run to PLANNING; rejected ends it as POLICY_DENIED. The reaper applies lazy expiry, so an expired approval also ends as POLICY_DENIED.
- **Plan binding.** A plan with `app_spec_hash` runs only against that AppSpec. A hand-written plan without one is used exactly as reviewed, so its approval stays valid. The launch is bound to the immutable source snapshot, whose AppSpec hash is in the launch manifest.
- **NEEDS_INPUT.** NEEDS_INPUT moves the run to WAITING_INPUT. The reaper resumes it when the case or its evidence changes after the pause, because the API has no explicit resume endpoint.
- **Sandboxes per claim.** Sandboxes are cleaned at the end of every claim, including pauses. A resumed run provisions again, and completed evaluations come from receipts.
- **Leak gate on generated tests.** Generated `tests/test_api.py` and `tests/test_ui.spec.ts` are excluded from the leak-gate scan only when they are byte-identical to the `bugclone_oracle` renderer output for the capsule's own oracle. The oracle itself is scanned. Their credential-handling template (tokens and DSNs read from the environment at test time) otherwise trips field-name rules and blocks every capsule. A blocked gate records finding counts and file names in the run report.
- **Capsule signing key.** The key is `{home}/keys/capsule-ed25519.pem`, created on first use; the public key sits next to it.
- **Replay.**
  - Replay recompiles the capsule's launch template under the current policy with a new run id, and refuses a capsule whose `app_spec.yaml` hash differs from the launch template.
  - At least 3 repetitions are run, plus the capsule's negative control.
  - The source is the explicit `--source`, the capsule's source archive (SOURCE_INCLUDED), or the snapshot cache of the BugClone home.
  - Without any of these the result is FAILED/blocked `SOURCE_REQUIRED` with remediation.
- **Fix verification.**
  - The baseline is 1 run on the bugged source. It must still fail, otherwise the verdict is NOT_TESTED or inconclusive.
  - Then N runs on the patched source, plus the patch negative control, interpreted by `explain_fix_verdict`.
  - The patched source's `schema.sql` is preferred.
  - The queued VERIFY_FIX run records verdict NOT_EVALUATED, with `fix_verdict` set.
- **Run-less activities.** Run-less activities (`case.analyze`, `capsule.build`) use a local receipt store under `{home}/worker-receipts`, because `Activity.run_id` is NOT NULL.
- **Negative control.**
  - A generated negative control is accepted only when the engine reports every witness predicate unsatisfied, every rule satisfied, and no violations.
  - If the engine cannot falsify the trigger from the minimal dataset, the orchestrator tries up to 24 near copies, starting each from the minimal dataset minus unreferenced (leaf) rows.
  - The engine's evaluator still decides whether the trigger holds; the oracle then has to PASS.
- **Fixture SQL.** `strip_transaction_control` removes BEGIN/COMMIT/SET from rendered fixture SQL before it is sent to the runner, whose SQL text check rejects them.

## Contract gaps

- `ReplayResult` / `FixVerificationResult` are local models (`bugclone_orchestrator.models`); INTERFACES 3 only names their fields.
- The outbox has no claim-renew or direct dead-letter helper. The executor updates `OutboxMessage` rows itself, guarded by the claim token.
- `Activity.run_id` is NOT NULL, so run-less activities cannot use the shared receipt table (see Decisions).

## Cross-package requests

1. **datastores:** the rendered fixture SQL contains `BEGIN`/`COMMIT`/`SET`, which the runner's SQL text check rejects. Please offer a "runner-safe" rendering.
2. **api (services/activities):** make `Activity.run_id` nullable, or add a scope column, for case-level activities.
3. **runner:** `renew_lease` should extend `expires_at` and the ownership labels, not only validate the lease.
4. **api (services/outbox):** add `renew_claim(id, claim_token, lease_seconds)` and `dead_letter(id, claim_token, error)`.
5. **api:** add an explicit resume endpoint/event for WAITING_INPUT runs.
6. **scripts/demo:** `setup_demo_repos.py` drops `patches/` while `bugclone.app.yaml` still lists `patches/fix-overshipment.patch`, so the app adapter rejects the snapshot. The tests build the same two-commit history themselves.
7. **privacy:** a rule exception for generated test code, keyed by provenance, would let the leak gate scan the rendered tests too.
8. **engine (synthesis):** `candidate.generate` with `strategy=negative_control` cannot falsify a witness built from aggregate arithmetic. An example is the demo trigger `ordered_quantity - sum(shipments.quantity) < 6`. The engine returns the base unchanged and reports the trigger as still satisfied. The orchestrator now checks `unsatisfied` and falls back to near copies without unreferenced rows (see Decisions).

## Known limitations

- **Temporal.** The backend is implemented but not verified on this Windows host: `temporalio` is installed only on Linux, and the worker reports BLOCKED here. It needs a Temporal server and a Linux worker image.
- **Run driver activity.** With the Temporal backend, the whole run driver is one Temporal activity per claim. Fine-grained durability comes from BugClone's own activity receipts, not from Temporal history.
- **UI oracles.** UI (Playwright) oracles run only where the runner has the browser image. The E2E covers the API oracle of the Demo Order System.

## Tests

All tests use a temporary `BUGCLONE_HOME`, the real API through httpx ASGI, the real oracle, the Demo Order System repository and a recorded PostgreSQL 17.5 introspection (`tests/data`).

**Unit tests.**
- `test_reproduce_workflow.py`: the full ReproduceWorkflow with runner and engine doubles.
- `test_lifecycle.py`:
  - plan and egress approvals, and rejection;
  - cancellation before and during a run;
  - budgets;
  - infrastructure retry;
  - crash recovery without repeated activities (T-19).
- `test_executor.py`:
  - retries and dead-lettering;
  - plug-ins;
  - reaper;
  - cleanup retry;
  - heartbeats and metric names;
  - instance lock;
  - case deletion.
- `test_replay.py`:
  - standalone replay, fix verification and regression;
  - tampered, unsigned and missing-source capsules;
  - egress gating;
  - queued REPLAY and VERIFY_FIX runs.
- `test_cli.py`, `test_snapshots.py`, `test_config_and_logs.py`.

**`test_e2e_docker.py`** (`docker`, `slow`, `e2e`) runs the real `DockerRunner` with `bugclone/runner:dev` and the engine container `bugclone/engine:dev`:
1. Plan approval and egress approval by a human.
2. Expected result: VERIFIED_REPRODUCTION with a one-minimal dataset, a negative control that passes, and a signed capsule.
3. Replay gives VERIFIED again, and `verify_fix_capsule` on the fixed commit gives VERIFIED_ON_PATCH.
4. Resources are labelled with a unique `bctest-` executor id and force-removed afterwards.
5. The test skips cleanly without Docker or the images.

```
uv run python -m pytest workers/orchestrator/tests -m "not docker"
uv run python -m pytest workers/orchestrator/tests/test_e2e_docker.py   # Docker + images required
```
