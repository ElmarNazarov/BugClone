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
| `WorkerContext` | `settings`, `database`, `home`, `executor_id`, `artifacts`, `oracle`, `runner_factory`, `engine_factory`, `config`, `metrics`; `await activity(run_id, logical_key, fn, scope=None)` runs `fn` at most once per key (run-less work passes `run_id=None` and a `scope="<kind>:<id>"`) |
| `LocalExecutor(ctx, *, handlers=None, plugin_entry_points=None, drive_runs=True)` | Default backend: `run_once()`, `run_forever()`, `reap()`, `heartbeat()`, `claim_run()` |
| `replay_capsule(path, *, repetitions=None, profile=None, work_dir=None, home=None, timeout_seconds=None, public_key_pem=None, require_signature=False, expected_manifest_hash=None, source=None, allow_dependency_egress=False, runner=None) -> ReplayResult` | INTERFACES 3 |
| `verify_fix_capsule(path, *, source, ..., baseline_source=None, allow_dependency_egress=False, runner=None) -> FixVerificationResult` | INTERFACES 3 |
| `ExperimentExecutor(ctx)` (`bugclone_orchestrator.experiments`) | `start(payload)` / `cancel(payload)` behind `experiment.start` / `experiment.cancel`; `wilson_interval(k, n)` |
| `FixProposalGenerator(ctx, provider_factory=None)` (`bugclone_orchestrator.fix_proposals`) | `generate(payload)` behind `fix_proposal.generate`; `settings_provider(settings)`, `provider_environment(settings, environ)` |
| `capsule_portability(...)`, `await check_prerequisites(doc, ...)`, `summarize_missing(report)` (`bugclone_orchestrator.portability`) | FP-28 portability document at packaging; FT-24 prerequisite check before an offline replay |
| `packaged_experiments(ctx, ...)`, `pin_image_digests(runner, inputs)`, `mask_adapter_notes(data)` (`bugclone_orchestrator.workflow.packaging`) | Capsule extras: experiments of the run, digests of tag images, the scanner-conditional adapter note mask |
| `FailFastOfflineDocker`, `fail_fast_args(argv)` (`bugclone_orchestrator.offline_build`) | The runner's docker CLI with fail-fast offline image builds |
| `analysis_roles(...)`, `egress_scanner(...)` (`bugclone_orchestrator.llm_roles`), `visual_observations(...)` (`bugclone_orchestrator.intake`), `run_analysis(...)` (`bugclone_orchestrator.analysis_run`) | Privacy-scanned analysis roles, visual timeline at intake, evidence conflicts |
| `fire_due_schedules(ctx)`, `adopt_discovery_verdict(ctx, run_id)`, `reconcile_discovery_approval(ctx, approval_id)` (`bugclone_orchestrator.discovery_link`) | Discovery schedule tick, `DISCOVERY_VERIFY` verdict adoption and campaign/schedule approval reconcile |
| `python -m bugclone_orchestrator worker [--home] [--once] [--concurrency N]` | Local worker. `--once` drains, prints a JSON report and exits |
| `python -m bugclone_orchestrator temporal-worker [--home] [--address] [--namespace] [--task-queue]` | Temporal backend. Prints BLOCKED JSON (exit 13) when `temporalio` is missing |
| `python -m bugclone_orchestrator replay <capsule> [--json] [--source DIR] ...` | Standalone replay. Exit codes come from `ExitCode` (`DEFECT_REPRODUCED` = verified again) |
| `python -m bugclone_orchestrator verify-fix <capsule> --source DIR [--baseline-source DIR] [--json] ...` | Standalone fix verification |

`ReplayResult` and `FixVerificationResult` are pydantic models with these fields:

- **Common:** `status` (COMPLETED / FAILED / POLICY_DENIED / CANCELLED), `blocked`, `error_code`, `message`, `remediation`, `exit_code`.
- **Capsule identity:** `capsule_id`, `manifest_hash`, `capsule_verdict`, `signature_verified`, `source`, `source_verified`.
- **Report:** `reasons`, `limitations`.
- **ReplayResult only:** `verdict`, `repetitions`, `verification`, `results`, `negative_control`, `matches_capsule`, `prerequisites` (one `PrerequisiteCheck(kind, name, required, found, ok, remediation)` per checked item of the capsule's portability document).
- **FixVerificationResult only:** `verdict`, `baseline_still_fails`, `baseline`, `on_patch`, `patch_control`.

## Worker handler plug-ins (INTERFACES 1)

- **Registration.** The entry-point group is `bugclone.worker_handlers`, and each value is `"module:factory"`.
- **Factory contract.** `factory(ctx)` returns, or awaits to, a `Mapping[str, async handler(payload)]`.
- **Error handling.** A handler raises a `BugCloneError` subclass for a typed failure; the message is dead-lettered at once. Any other exception is retried with exponential backoff and dead-lettered after the message's `max_attempts`.
- **Precedence.** Built-in handlers always win, and an event type without a dot is ignored.
- **Failed plug-ins.** A plug-in that cannot be imported or returns something other than a mapping is reported (`LocalExecutor.plugin_reports`) and skipped, never fatal.
- **Discovery.** `discovery = "bugclone_discovery.worker:handlers"` is declared here and loaded defensively.

The built-in handlers cover these events:

- `run.start`, `run.cancel`, `run.terminal`, `run.resume` {run_id, case_id, requested_by, pause_seq, reason}
- `case.analyze`, `capsule.build`, `artifact.validate`
- `case.delete`, `project.delete`
- `approval.decided` (runs, plus discovery campaigns and schedules waiting on the decided approval)
- `experiment.start`, `experiment.cancel` (wave 3)
- `fix_proposal.generate` (wave 3)

Due discovery campaign schedules fire every `schedule_interval_s` (default 60 s) from the executor loop
and from `run_once()`.

## How it works

**Outbox.**
- Messages are claimed with a claim token and marked `DONE`; failures use `mark_failed` with backoff and end `DEAD`.
- The claim lease is extended with `outbox.renew_claim(id, claim_token, lease_seconds)` while a handler
  runs; a typed failure is dead-lettered with `outbox.dead_letter(id, claim_token, error)` (redacted
  text). A lost claim stops the handler's bookkeeping; no `OutboxMessage` row is updated directly.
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
- `run.resume` (`POST /runs/{id}/resume`) moves a WAITING_INPUT run back to PLANNING through the same
  resume path. It is ignored for a run of another case, a run no longer waiting, or a stale `pause_seq`
  (the run paused again after the request); a redelivered event is a no-op.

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

**Discovery verification (`RunKind.DISCOVERY_VERIFY`).**
- Executed by `ReproduceWorkflow` like `REPRODUCE`: the run's `plan_id` (the handed-off reviewed plan)
  and a human `LAUNCH_PLAN` approval are required, then >= 3 strict replays and a negative control.
- The reference is the triage signature recorded on the run (`Run.reference_signature`,
  provenance `discovery_episode`); the baseline must match it strictly, otherwise the run ends
  NO_REPRODUCTION with the limitation "the application failed differently than the discovery episode".
- Negative control of an action-triggered finding (the handed-off oracle has an `actions` phase): the
  same setup, preconditions, observations and expected checks on the same minimal dataset **without
  the violating step** (the hand-off recipe "replay the sequence without the violating step"). It must
  PASS. A dataset without the trigger cannot falsify a failure that the recorded requests create, so
  the dataset negative control is used only when the oracle has no actions. The capsule carries the
  control as `tests/negative-control/oracle.json`; replay, fix verification and flaky experiments
  run it the same way.
- When the run ends, `services.discovery.adopt_run_verdict` moves the finding. `VERIFIED_DEFECT` is
  reachable only through a COMPLETED `DISCOVERY_VERIFY` run of the finding's case whose own stored
  verification shows >= 3 matches, a passing negative control and a reference signature.
- The discovery worker plug-in (`bugclone_discovery.worker`) is typed against `WorkerContext`.

**Experiments (`experiment.start`, `experiment.cancel`; FP-14, FP-15, FT-11).**
- `flaky_repeat` repeats the case's verified oracle plan from the signed capsule of its latest packaged
  reproduction `attempts` times in one sandbox. Every attempt is a fresh schema reset, fixture load and
  token issue, judged strictly by the oracle against the capsule's reference signature; then the
  negative control runs once. The strict verdict is `aggregate_verification` (e.g. 3/5 -> FLAKY); the
  match rate and its Wilson 95 % interval are reported next to it, never instead of it.
- Infrastructure outcomes are recorded but excluded from the rate; each attempt is reported once
  through `services.experiments.record_attempt` (idempotent), so a redelivered start continues.
- Cancellation is cooperative: checked before every attempt (database `CANCELLING` or a local
  `experiment.cancel`); the sandbox is always cleaned.
- `fault_injection`, `cross_browser`, `event_order` and `differential` end `FAILED` with
  `strict_verdict = NOT_EVALUATED` and the exact missing capability in `blocked_reasons`.

**Fix proposals (`fix_proposal.generate`; FP-17, FR-05, FR-33).**
- Requires a COMPLETED run whose verdict is VERIFIED_REPRODUCTION or SYMPTOM_REPRODUCED, its source
  snapshot and its plan; otherwise the proposal is NEEDS_INPUT with the reason.
- Context: the latest DONE analysis code references and observations, at most `max_context_files`.
- Provider from settings (`llm_provider`, `llm_model`, `llm_base_url`, `llm_api_key_ref`, falling back
  to `BUGCLONE_LLM_*`; mock by default). A remote provider needs the project policy, the case and an
  approved single-use `SEND_SANITIZED_TO_PROVIDER` approval; without it the proposal is NEEDS_INPUT and
  the approval is requested.
- Egress goes through `bugclone_llm.scanner_from_privacy(bugclone_privacy.scan_text, canaries=...,
  sensitive_values=...)`: canaries found in the case material and the sensitive-column values of an
  approved reference dataset. A blocked prompt records FAILED; the provider receives nothing.
- The diff is applied only to a throw-away copy (`git apply` in a `bcfix-` temp directory) to derive
  the proposed file contents; the source, the snapshot and the repository are never changed. Results
  are stored with `services.fix_proposals.record_result`; opening a PR stays approval-gated in the API.

**Portable capsule and offline replay (FP-28, FT-24).**
- Packaging adds `app/portability.json` (`bugclone_capsule.PortabilityDocument`, hashed in the
  manifest): support-profile ids, app/datastore/dependency adapter versions, image refs (digest, tag or
  build context), the runner image, the source pin (kind, commit, snapshot hash, subdir), the dependency
  graph with start order and lockfile digests, fixture sets per datastore, event scripts and device
  prerequisites, and `requires_model_provider: false`.
- `replay_capsule` checks every prerequisite before provisioning: installed adapter versions, the
  support profile, host components through the runner preflight (docker engine and compose, runner
  image; plus `runsc` for HARDENED), the source snapshot, lockfile digests and dependency graph of the
  replay source, loadable fixture sets, event scripts and device prerequisites. A missing one ends the
  replay FAILED/blocked `PREREQUISITES_MISSING` with the exact item and remediation; nothing is
  provisioned.
- Event scripts (`EventPlanBinding` JSON) are passed to every `execute_plan` as `event_plans`.
- Replay never constructs a model provider or caller (asserted by `ModelCallCounter` in the tests).

**Runner wiring.** `DockerRunner` gets `artifact_sink=artifact_store_sink(ctx.artifacts)` (browser
screenshots become content-addressed artifacts) and `docker=FailFastOfflineDocker()`; synthetic actor
tokens are issued after every reset and fixture load (`EvaluationTarget.issue_tokens`) for the accounts
of `AppSpec.auth` (`AuthSpec.accounts`, else the manifest's bearer accounts, else
`AppSpec.synthetic_accounts`; the `bugclone.app.yaml` auth block is the fallback when `AppSpec.auth` is
unset); `AuthSpec.token_table` is excluded from introspection, reduction and fixtures; rendered fixture
SQL still goes through `strip_transaction_control`. `ports.scan_bytes` is wired to
`bugclone_privacy`'s bytes scanner (`wire_bytes_scanner`) for artifact validation.

**Analysis (`case.analyze`, and the analysis stage of a run).**
- Every model role (planner, hypothesis, observation) is a `StructuredCaller` whose egress goes through
  `egress_scanner` (`bugclone_llm.privacy_scanner` over `bugclone_privacy`, with the case's canaries and
  sensitive values); a blocked prompt is recorded as a warning (`denied_by_policy`), never sent.
- Model calls reserve the run's `llm_calls` usage counter; a REMOTE provider without its approval and
  project policy falls back to the deterministic analysis.
- Image and video evidence (`VISUAL_ROLES`) goes through `bugclone_media.build_visual_timeline` at
  intake (copies in `{home}/tmp/visual-<id>`, always removed); its frames become observations, its
  notes become "visual timeline: ..." warnings, and a missing OCR/ffmpeg tool is a typed warning.
- `AnalysisResult.conflicts` is filled from the stored `CONFLICT` observations (`with_conflicts`).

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
- **Dependency egress is offline-first and fails fast.** Images are built with `build_network: none` first. Docker's predefined proxy build arguments (`HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`, lower-case too) point at a closed loopback port in that offline attempt only (`FailFastOfflineDocker`), so npm/pip fail at once instead of retrying for minutes (demo-api `npm ci`: 597 s before, 71 s after, measured on this host); they are not part of the build cache key or image history, and builds with egress are unchanged. If the offline build fails, the run asks for a case-scoped `ENABLE_DEPENDENCY_EGRESS` approval (spec hash = AppSpec hash) and routes through RETRYING → PLANNING → WAITING_APPROVAL. After approval it provisions with egress for the build only; the runtime network stays isolated.
- **Build egress is reused per AppSpec.** An APPROVED, unexpired `ENABLE_DEPENDENCY_EGRESS` of the same project whose scope `spec_hash` is the run's AppSpec hash and whose services cover the build services (`gates.approved_build_egress`; validated with its own scope hash) is reused by every run - requested for another case, a campaign or the project. A changed AppSpec (other images, contexts or Dockerfiles) needs a new review.
- **`approval.decided`.** Approved moves the run to PLANNING; rejected ends it as POLICY_DENIED. The reaper applies lazy expiry, so an expired approval also ends as POLICY_DENIED.
- **Plan binding.** A plan with `app_spec_hash` runs only against that AppSpec. A hand-written plan without one is used exactly as reviewed, so its approval stays valid. The launch is bound to the immutable source snapshot, whose AppSpec hash is in the launch manifest.
- **NEEDS_INPUT.** NEEDS_INPUT moves the run to WAITING_INPUT. `run.resume` resumes it explicitly; the reaper still resumes it when the case or its evidence changes after the pause.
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
- **Run-less activities.** Run-less work uses durable scoped receipts (`activities.begin(scope=...)` / `get_receipt(scope=...)`): `case:<id>` (analysis), `capsule:<id>` (packaging), `artifact:<id>` (validation), `fix_proposal:<id>` and `finding:<id>` (discovery hand-off). A receipt in progress under another live claim raises `ActivityInProgress` (retried), so two workers never run the same step.
- **Infrastructure retries are keyed by the durable attempt.** The evaluation key of an infrastructure retry is `#infra<n>` with `n` = the highest stored `Activity.attempt` + 1, so a retry never collides with the failed receipt of an earlier attempt (the old in-memory counter restarted at 1 after a crash and hit `IdempotencyConflictError`).
- **Snapshot installs are serialized per digest.** Concurrent installs of one source snapshot (several runs of one case on one worker) take a per-digest lock; a completed snapshot directory is never replaced (the race removed the manifest of a directory another run was reading).
- **Replay worker id.** Standalone replays label their lease and sandboxes with `BUGCLONE_WORKER_ID` (sanitized to `[A-Za-z0-9._-]`, at most 63 characters; default `replay-local`).
- **Negative control.**
  - A generated negative control is accepted only when the engine reports every witness predicate unsatisfied, every rule satisfied, and no violations.
  - If the engine cannot falsify the trigger from the minimal dataset, the orchestrator tries up to 24 near copies, starting each from the minimal dataset minus unreferenced (leaf) rows.
  - The engine's evaluator still decides whether the trigger holds; the oracle then has to PASS.
- **Fixture SQL.** `strip_transaction_control` removes BEGIN/COMMIT/SET from rendered fixture SQL before it is sent to the runner, whose SQL text check rejects them.
- **Executor start before outbox claims.** `process_outbox()` starts the executor (handlers and plug-ins) before claiming, so a direct call never dead-letters claimed messages as "no handler".
- **Experiments repeat the packaged plan.** The flaky experiment uses the signed capsule of the case's latest COMPLETED reproduction with a packaged verdict (oracle, fixture, reference signature, launch template), so every attempt is the exact verified plan; a case without one is a validation error with remediation, a revoked capsule is policy-denied.
- **Own Wilson interval.** `experiments.wilson_interval` is local (z = 1.96); `bugclone_dependencies.flaky` has a similar helper whose return shape differs.
- **Fault injection is unsupported, not simulated.** `bugclone_dependencies` ships a TCP/HTTP fault proxy, but the Docker runner cannot place it in the sandbox network and reroute a service through it; the experiment reports exactly that.
- **Fix proposals fail softly.** A typed failure while generating is recorded on the proposal (FAILED with a redacted reason) instead of dead-lettering the message, so the API shows the outcome. The generation is one run-less activity (`fix_proposal.generate:<id>`), so redelivery never calls the model twice.
- **Fix-proposal privacy inputs.** Canaries come from the case material (title, description, expected, observed, analysis observations); sensitive values come only from an approved reference dataset (`APPROVED_REFERENCE_REDUCTION`), from the plan's `sensitive_columns` and the dataset schema's sensitive flags, strings of >= 4 characters.
- **bugclone-llm through bugclone-analysis.** The orchestrator imports `bugclone_llm` transitively (it is a dependency of `bugclone-analysis`); no direct dependency was added, to avoid lockfile churn.
- **Support-profile ids are derived.** No support-profile registry exists, so ids are `"<adapter>@<version>/<engine|none>/<profile>"`; a replay with another profile is a limitation, not a blocker.
- **Tag images get their local digest when the runner reports one.** `capsule.build` asks `DockerRunner.image_digest` / `image_present` (INTERFACES 5; used only when the runner offers them): the portability document records the digest of each tag image, and `runtime.images` pins a tag to its repository digest (`name:tag@sha256:...`). Replay compares a recorded digest with the local one (an `image` prerequisite; a different image blocks with `docker pull name@digest`). Without the runner methods the capsule states that its tag images are not digest-pinned. Build images carry their context and Dockerfile, and lockfile digests are LF-normalized (a CRLF checkout of the same commit matches).
- **Packaged experiments.** `capsule.build` packages the COMPLETED experiments whose result names the capsule's run (newest first, at most 20) as `evidence/experiments/<id>.json`, with the `bugclone.fault-events.v1` log of a fault-injection experiment (same project, at most 4 MiB), and lists them in `manifest.experiments` with the fault profile fingerprint. The files go through the leak gate like every other capsule file. Experiments run after the first capsule, so they appear in a later capsule of the same run.
- **Only PostgreSQL fixture sets load.** The runner loads SQL into the database service only; another datastore's fixture set blocks the replay with remediation. Device prerequisites always block a local replay (no device farm).
- **Sequence negative control (DISCOVERY_VERIFY).** Found on the real warehouse-crm sandbox: the dataset negative control (manifest trigger witnesses removed) still matched, because the discovered failure is created by the recorded requests, so a correct finding stayed CANDIDATE. The control is now the sequence without its violating step (see "Discovery verification"); checks that need a removed request cannot evaluate as PASS, so it can only fail to confirm.
- **Refused token issue = unloadable dataset.** When the app's trusted token-issue command runs and refuses (exit code or output: `ValidationFailedError` from the runner), the loaded dataset cannot serve the synthetic accounts (a reduction removed them): the evaluation is `invalid` (`auth:refused:*`), not infrastructure. A timeout or a command that cannot start stays an infrastructure outcome (retried, never judged).
- **Adapter auth note and the leak gate.** `bugclone_adapter_sdk` writes `auth: bearer tokens minted at seed time by service '<svc>' (json_account_token_map)` into the AppSpec notes of every bearer-token app; the gate's key/value credential rule blocks it, so no such capsule could be packaged. Before scanning `app/resolved-appspec.yaml`, exactly that serialized note (identifier + enumerated value, regex `ADAPTER_AUTH_NOTE`) is masked **only while `bugclone_privacy.scan_text` flags the note on its own**, and the gate report says so; every other byte is scanned, and a note with any other text still blocks (`test_packaging_gate.py`). Once the privacy package stops reading the note as a credential (INTERFACES 7), the note is exported and scanned unmasked without a code change.
- **Discovery hand-off without a falsifiable trigger.** A `DISCOVERY_VERIFY` run whose dataset negative control cannot be generated (no fixture satisfies the inverted trigger, the engine is unavailable, or there is no schema) uses the hand-off sequence without the violating step as its negative control when the plan came from discovery and the oracle has actions; the limitation names both. The demo aggregate trigger `ordered_quantity - sum(shipments.quantity) < 6` is the case the engine cannot falsify.
- **Infrastructure outcomes during reduction.** The Rust reducer proposes a candidate again after an `infra` outcome; the evaluator has already retried it `infra_retries` times, so the orchestrator now reports it `invalid` (its rows are kept, never removed, never judged a reproduction) with a limitation. Before, the cached `infra` verdict made the reducer re-propose the same candidate until the evaluation budget was spent (seen on warehouse-crm: an empty candidate cannot mint the synthetic account tokens).
- **Durability drills.** A dead worker's sandboxes are not cleaned by the replacement executor (they are labelled with the dead executor id); they are reaped when their TTL expires. The stale worker's claim token is fenced off.

## Contract gaps

- `ReplayResult` / `FixVerificationResult` are local models (`bugclone_orchestrator.models`); INTERFACES 3 only names their fields.
- `FixProposalOut.status` has no PENDING/FAILED yet (planned by api-governance); the generator records FAILED through `services.fix_proposals.record_result`, and readers decode tolerantly.
- `CampaignOut.llm_calls` has no storage: the discovery engine is deterministic and makes no model call, and campaigns have no usage counter (UsageCounter is keyed by run). The value is the API's to set (see Cross-package requests).
- `InvariantOut.approval_id` is not filled by the API yet; the Docker e2e reads `InvariantSpecRecord.approval_id` when it is null.
- `services.discovery.request_dependency_egress` (INTERFACES 3) is not in the API yet; the discovery worker feature-checks it and otherwise fails the campaign with a remediation.
- `DockerRunner.image_digest` / `image_present` (INTERFACES 5) are not in the runner yet; packaging and replay feature-check them.

## Cross-package requests

1. **datastores:** the rendered fixture SQL contains `BEGIN`/`COMMIT`/`SET`, which the runner's SQL text check rejects. Please offer a "runner-safe" rendering.
2. **runner:** `renew_lease` should extend `expires_at` and the ownership labels, not only validate the lease.
3. **scripts/demo:** `setup_demo_repos.py` drops `patches/` while `bugclone.app.yaml` still lists `patches/fix-overshipment.patch`, so the app adapter rejects the snapshot. The tests build the same two-commit history themselves.
4. **privacy:** a rule exception for generated test code, keyed by provenance, would let the leak gate scan the rendered tests too.
5. **engine (synthesis):** `candidate.generate` with `strategy=negative_control` cannot falsify a witness built from aggregate arithmetic. An example is the demo trigger `ordered_quantity - sum(shipments.quantity) < 6`. The engine returns the base unchanged and reports the trigger as still satisfied. The orchestrator now checks `unsatisfied` and falls back to near copies without unreferenced rows (see Decisions).
6. **runner:** `DockerRunner.image_digest(ref)` / `image_present(ref)` (INTERFACES 5; packaging and replay use them as soon as they exist); add the fail-fast offline build arguments in `_build_images` itself (`FailFastOfflineDocker` wraps the CLI from the orchestrator until then); `adapter-sdk` `app_spec_from_manifest` should fill `AppSpec.auth` (INTERFACES 6; the orchestrator falls back to the manifest auth block).
7. **api-governance (domain):** a support-profile registry; PENDING/FAILED on `FixProposalOut.status`.
8. **privacy (INTERFACES 7):** stop reading the adapter auth note as a credential; the orchestrator's mask then turns itself off (it only masks what `scan_text` flags).
9. **producers README (api):** new outbox event types consumed here: `experiment.start` {experiment_id, project_id, case_id, kind, attempts, spec}, `experiment.cancel` {experiment_id}, `fix_proposal.generate` {fix_proposal_id, project_id, case_id, run_id, max_context_files}.
10. **api:** `services.discovery.request_dependency_egress` (INTERFACES 3); `InvariantOut.approval_id`; `CampaignOut.llm_calls = 0` for campaigns of the deterministic discovery engine (it never calls a model; a counter column is needed only if a campaign ever does); `campaign_out` should keep reading the coverage summary row the worker records.

## Known limitations

- **Temporal.** The backend is implemented but not verified on this Windows host: `temporalio` is installed only on Linux, and the worker reports BLOCKED here. It needs a Temporal server and a Linux worker image.
- **Run driver activity.** With the Temporal backend, the whole run driver is one Temporal activity per claim. Fine-grained durability comes from BugClone's own activity receipts, not from Temporal history.
- **UI oracles.** UI (Playwright) oracles run only where the runner has the browser image. The E2E covers the API oracle of the Demo Order System.
- **Experiments.** The experiment executors (`experiments.py`) belong to the runner builder in wave 4; this package only packages their results.
- **Offline replay.** Device capsules and non-PostgreSQL fixture sets block; images pinned by tag are verified by digest only when the runner reports digests.
- **Fail-fast offline builds.** The proxy arguments cover package managers that honour the standard proxy variables (npm, pip, apt, curl, Go, Maven with its own settings excepted); a tool that ignores them still waits for its own timeout before the egress approval is requested.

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
- `test_runner_wiring.py`: token issue after every reset, artifact sink, `strip_transaction_control`.
- `test_discovery_link.py`: DISCOVERY_VERIFY against the lab reference, a different failure never verifies, verdict adoption only from strict evidence, approval reconcile, schedule tick.
- `test_experiments.py`: strict flaky attempts, FLAKY 3/5 with the rate, infrastructure exclusion, cancellation, resume after a crash, unsupported kinds.
- `test_fix_proposals.py`: review-only proposal (never applied), canary block, remote provider approval gate, verdict and budget gates, redelivery without a second model call.
- `test_portable_replay.py`: offline replay on a clean home with zero model calls, the packaged portability document, lockfile/adapter/host blockers, events/devices/fixture sets.
- `test_run_resume.py`: `run.resume` moves a WAITING_INPUT run back to PLANNING; stale `pause_seq`, another case and a redelivery are no-ops.
- `test_analysis_roles.py`: scanner kinds, canary block, the `llm_calls` reservation, deterministic fallback, conflicts, visual intake, the bytes scanner wiring.
- `test_offline_build.py`: fail-fast proxy arguments on offline builds only, wired into the worker and replay runners.
- `test_capsule_extras.py`: digests of tag images (runner with and without the methods), replay digest checks, packaged experiments of a run.
- `test_packaging_gate.py`: the exact adapter note is masked only while the scanner flags it.
- `test_durability.py` (`reliability`, FT-21): a lost worker replaced by another executor (no repeated activity, one final result, the stale claim fenced off, TTL reaping), an API restart mid-run, queue overload (slots, per-project caps across workers, bounded outbox batches).

**`test_e2e_docker.py`** (`docker`, `slow`, `e2e`) runs the real `DockerRunner` with `bugclone/runner:dev` and the engine container `bugclone/engine:dev`:
1. Plan approval and egress approval by a human.
2. Expected result: VERIFIED_REPRODUCTION with a one-minimal dataset, a negative control that passes, and a signed capsule.
3. Replay gives VERIFIED again, and `verify_fix_capsule` on the fixed commit gives VERIFIED_ON_PATCH.
4. Resources are labelled with a unique `bctest-` executor id and force-removed afterwards.
5. The test skips cleanly without Docker or the images.

**`test_e2e_orchestration_docker.py`** (`docker`, `slow`, `e2e`):
- (a) `examples/warehouse-crm` discovery campaign through the API -> handed-off findings -> human
  LAUNCH_PLAN approval -> DISCOVERY_VERIFY -> VERIFIED_DEFECT; the run packages a capsule.
- (c) that capsule replayed by a fresh `DockerRunner` on a fresh home: all prerequisites satisfied,
  zero model calls, VERIFIED again.
- (b) Demo Order System reproduction, then a 5-attempt `flaky_repeat` experiment (and an honest
  unsupported `fault_injection`).

**`test_e2e_discovery_negative_docker.py`** (`docker`, `slow`, `e2e`): the DiscoveryBench
`order-overshipment` scenario - the approved aggregate invariant `order-shipped-lte-ordered-v1`, the
`boundary_values` strategy, seed 1 - through hand-off and `DISCOVERY_VERIFY` to `VERIFIED_DEFECT`, with a
passing negative control although the engine cannot falsify the aggregate trigger.

```
uv run python -m pytest workers/orchestrator/tests -m "not docker"
uv run python -m pytest workers/orchestrator/tests/test_e2e_docker.py   # Docker + images required
```
