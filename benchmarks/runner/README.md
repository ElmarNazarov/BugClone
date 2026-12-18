# bugclone-bench

Runner, scoring, release gates, reports and micro-benchmarks for **BugCloneBench** (reproduction,
Master §14.2–14.3) and **BugCloneDiscoveryBench** (discovery, §21.10). See
[`benchmarks/README.md`](../README.md) for how to run it and what the suites contain.

```sh
uv run python -m bugclone_bench run|list|report|validate|micro|baseline|schema|nfr
```

The console script `bugclone-bench` is the same entry point (`bugclone_bench.cli:main`).

## Public API

| Module | API |
|---|---|
| `bugclone_bench.cli` | `main(argv) -> int`, `build_parser()`, exit codes `EXIT_OK=0`, `EXIT_FAILED=1`, `EXIT_USAGE=2`, `EXIT_BLOCKED=3` |
| `bugclone_bench.suite` | pydantic suite models: `ReproductionSuite`, `DiscoverySuite`, `BenchCase`, `DiscoveryScenario`, `GroundTruth`, `ScenarioTruth`, `SignatureTruth`, `RowBounds`, `DefectSpec`, `DatasetVariant`; enums `Label`, `DiscoveryLabel`, `Category`, `Split`, `Revision` |
| `bugclone_bench.loader` | `load_suite(path)`, `load_all_suites()`, `find_suite(name)`, `check_suite(loaded) -> SuiteCheck`, `load_oracle`, `bind_oracle`, `load_invariant`, `SuiteLoadError` |
| `bugclone_bench.materialize` | `materialize(app, variant) -> MaterializedDataset` (deterministic reference datasets from the demo generators) |
| `bugclone_bench.inputs` | `build_case_input`, `build_scenario_input`, `canary_for(seed, case_id)`, `idempotency_key` |
| `bugclone_bench.backends` | `Backend` protocol, `SdkBackend(client, StackOptions)`, `InProcessBackend`, `EmbeddedApi`, `BenchBlocked`, `BENCH_APPROVAL_TYPES` |
| `bugclone_bench.runner` | `RunConfig`, `select(config) -> Plan`, `async run_benchmark(config, backend) -> BenchReport` |
| `bugclone_bench.grading` | `grade_case`, `grade_scenario`, `signature_matches` |
| `bugclone_bench.metrics` | `reproduction_metrics`, `discovery_metrics`, `rate` (Wilson 95% interval), `distribution` (p50/p95) |
| `bugclone_bench.gates` | `evaluate_gates(...)`, `overall_status(gates, selection_complete=)` |
| `bugclone_bench.baseline` | `Baseline`, `DEFAULT_THRESHOLDS`, `extract_metrics`, `compare`, `make_baseline`, `load_baseline` |
| `bugclone_bench.report` | `render_markdown(report)`, `report_json(report)`, `write_report(report, out_dir, stem=)` |
| `bugclone_bench.results` | `BenchReport`, `CaseResult`, `DiscoveryResult`, `MicroBenchResult`, `GateResult`, `ResultStatus` |
| `bugclone_bench.micro` | `run_micro(names, quick=, engine_image=)`; `engine`, `oracle`, `capsule`, `privacy` |
| `bugclone_bench.schema` | `report_schema()`, `baseline_schema()` (committed under [`benchmarks/schemas/`](../schemas/bench-report.v1.json)) |
| `bugclone_bench.nfr` | `NfrReport` (`bugclone.nfr-report.v1`), `HostFacts`, `LatencyStats`, `host_facts()`; `nfr.api_latency.measure` (NFR-02), `nfr.dataset_scale.run_sync` (NFR-09), `nfr.engine_speedup` (NFR-11) |

### Backends

* **`SdkBackend`** drives a running stack through `bugclone_sdk.BugCloneClient` (URL and token
  from `BUGCLONE_API_URL`, `BUGCLONE_TOKEN` or `{BUGCLONE_HOME}/token`). Per case it creates a
  project, a git-revision source for the bugged (or fixed) demo commit, the case, uploads the
  synthetic evidence (and, for reference-data cases, the materialized fixture), submits the plan,
  starts the run and polls it. For verified runs it requests the capsule, downloads it, scans the
  report and every archive member for the seeded canaries, starts a fresh replay and a fix
  verification on the fixed commit, and removes the downloaded file. Discovery scenarios create
  the reviewed invariants, start a campaign, poll it, collect findings and coverage, and replay the
  verified findings' capsules.
* **`InProcessBackend`** hosts the control-plane API inside the runner (`EmbeddedApi`: SQLite
  database in a private home, ASGI transport, no port) and starts
  `python -m bugclone_orchestrator worker --home <home> --concurrency <n>` to execute runs. Capsule
  replay and fix verification call the orchestrator's public `replay_capsule` and
  `verify_fix_capsule` locally: replay against the checked-out bugged revision, fix verification
  with the fixed revision as source and the bugged revision as baseline, in work directories under
  the private home, with build egress only when the operator passed `--approve-build-egress`. The
  orchestrator is imported lazily; without it the backend raises `BenchBlocked` and every item is
  reported `BLOCKED` with a remediation.

### NFR measurements (`bugclone_bench nfr …`)

Each writes `<label>.json` (`bugclone.nfr-report.v1`: host facts, executed-by note, parameters, raw
results, verdict and notes) and `<label>.md`; exit `0` for `PASS`/`PARTIAL`, `1` for `FAIL`, `3`
for `BLOCKED`.

* **`api-latency`** (NFR-02): bootstraps a private home, serves the real API with
  `python -m bugclone_api serve` on an ephemeral loopback port (SQLite, or a throwaway
  `bctest-pg-*` container of `postgres:16.16-alpine`, the metadata-DB image of the stacks), seeds
  `--cases` cases with runs through the API, and drives `--clients` asyncio `httpx` clients (each
  with its own service token, paced at `--rate` requests/s) over five metadata reads: run, case,
  project, case list and run list. Reports p50/p95/p99/max per endpoint and overall; `PASS` needs
  p95 ≤ 300 ms overall and per endpoint with no errors. The container and home are always removed.
* **`dataset-scale`** (NFR-09): builds the `small` (10 tables, 50 000 rows) and `medium` (100
  tables, 1 000 000 rows) synthetic foreign-key trees and times `graph.validate`, `graph.closure`
  and `reduce.next_candidate` through `EngineClient` (container mode with `--engine-image`),
  cross-checks the results against the pure-Python reference, and probes the limit error (a
  2 000 000-row candidate must be refused with an actionable message).
* **`engine`** (NFR-11): builds a throwaway image (`python:3.12.12-slim-bookworm` plus the engine
  binary copied from the engine image and the host's pydantic/PyYAML versions) and runs
  `python -m bugclone_engine.bench --sizes … --memory` inside it without network, read-only, with
  all capabilities dropped, so the Rust binary and the Python reference are timed natively on the
  same Linux kernel. `PASS` needs ≥ 2× at the largest size for every operation with identical
  results; operations below 2× are listed, never hidden. The image is removed afterwards.

Both backends turn every failure into a typed result: `BLOCKED` (with a remediation), `ERROR`,
`TIMEOUT` or `COMPLETED`. Errors carry the API error code or the exception class name, never a
token, a dataset value or a raw upload.

## Decisions

* **Suites are templates with variants.** A template case (oracle, report, truth) expands into
  variants that change the generator seed, scale the reference data, relocate the trigger row,
  reword the report or drop the trigger. Oracles that reference a relocated row are re-bound with
  `bind_oracle`; the bench owns these parameterized oracles under `suites/bugclone-bench/oracles/`.
* **Decoys** are cases whose reported symptom is not reproducible: the fixed revision, a dataset
  with the trigger removed, a misattributed id, a wrong state, a wrong login or expected
  behaviour. Misattributed decoys use reference-data mode, so the data really lacks the claimed
  row. `trigger_hint` is false on data decoys, flaky and infrastructure cases, so the product gets
  no hint that a defect exists.
* **Minimal dataset bounds** in the ground truth are estimates from the demo generators (the
  trigger rows plus their required parents), given as `[min, max]` rows rather than an exact size.
* **Flaky cases** use a command oracle that fails with probability ½ per run and declares 10
  repetitions; the chance of a lucky verification is 2⁻¹⁰.
* **Infrastructure cases** are a missing service, a command timeout and an unavailable commit
  (`0` × 40). An API rejection of the unavailable source is graded as an infrastructure error, which
  can never be a false VERIFIED.
* **Unknown cases** (insufficient information) go through the analysis-only path and are graded
  on the analysis verdict hint; their plans are never auto-approved.
* **Approvals** are decided only with `--approve`, only for `BENCH_APPROVAL_TYPES`, always with
  the reviewed scope hash, and each one counts as a human review turn in the report. An approval
  that is no longer `PENDING` is never decided again (and not counted).
* **Build egress** (`ENABLE_DEPENDENCY_EGRESS`) is outside `BENCH_APPROVAL_TYPES`. The demo images
  install pinned wheels/packages at build time, so a run whose offline build fails asks for it; the
  operator opts in with `--approve --approve-build-egress` (build phase only, the runtime sandbox
  network stays internal), and the report's limitations say so. Without the flag such a case is
  `BLOCKED` with the pending approval type.
* **Demo repositories** default to the runner's own builder (`--demo-builder bench`,
  `bugclone_bench.demo_repos.build_bench_repos`): `<demo-home>/bench-repos/<app>` with commit 1 =
  `examples/<app>` and commit 2 = every `patches/*.patch` applied, keeping `patches/` in both
  commits because each `bugclone.app.yaml` lists its patches and the app adapter rejects a
  snapshot whose manifest references missing files. Fixed identity and dates make the SHAs
  reproducible. `--demo-builder script` uses `scripts/demo/setup_demo_repos.py` instead.
* **Capsule download** goes through `download_artifact_to(capsule.artifact_id)`: the server checks
  the EXPORT_CAPSULE approval on the download link, while `BugCloneClient.download_capsule` refuses
  client-side whenever `pending_approval_id` is set (see Contract gaps).
* **Rates exclude `BLOCKED`**; `ERROR` and `TIMEOUT` count as attempts without an answer (wrong for
  positives, harmless for negatives).
* **Corpus gates measure the committed suite composition.** A partial selection makes the overall
  status `INCOMPLETE`, never `PASS`. No gate is `PASS` without data.
* **Engine NFR-11 in `micro`**: quick micro runs and container-mode engine timings (each call
  includes a `docker run`) are `NOT_MEASURED`; full micro runs use 10k and 100k rows. The NFR-11
  measurement itself is `nfr engine` (below).
* **`nfr.read_latency`** samples the runner's own polling reads (up to 200 per case). It is
  informational: it is not the NFR-02 load profile, which `nfr api-latency` measures.
* **NFR-02 load profile**: 10 clients, 100 cases, five metadata read endpoints. The Master gives no
  request rate, so each client is paced (default 10 requests/s, `--rate 0` for a closed loop) and
  has its own service token: the API's per-principal rate limit (20 requests/s, burst 120) would
  otherwise turn a single-token closed loop into a rate-limit test. Warm-up requests are not
  measured. The PostgreSQL variant uses the stacks' metadata-DB image `postgres:16.16-alpine`.
* **NFR-11 is measured natively in Linux**: the Windows development host cannot build the engine
  (no MSVC), and container mode times a `docker run` per call. `nfr engine` therefore runs the Rust
  binary and the Python reference inside one throwaway container on the same kernel, including
  1 000 000 rows; every size and operation is reported, including results below 2×.
* **NFR-09 runs through the engine client** in the configured mode (container mode on this host):
  the profile sizes, result agreement with the reference and the actionable limit error decide the
  verdict; the timings are informational and include the container start.
* **A campaign that spends its budget has answered.** `COMPLETED` and `BUDGET_EXHAUSTED` campaigns
  are `COMPLETED` scenario results (the campaign status and stop reason are kept); `FAILED`,
  `CANCELLED` and `POLICY_DENIED` are `ERROR`. One budgeted campaign proves nothing about absent
  defects (Master §21), so a budget stop is not a failure of the product.
* **Handed-off candidates are followed to their verdict.** A finding becomes `VERIFIED_DEFECT` only
  when the reproduction run of its case ends `VERIFIED_REPRODUCTION` (BD-17). Under `--approve` the
  runner decides the launch plans of those runs once the campaign has ended, follows them under one
  `--case-timeout` deadline and re-reads the findings; without `--approve` the candidates stay
  unconfirmed and nothing is cancelled.
* **Build egress of discovery campaigns.** Since contracts 0.11 a campaign whose offline image
  build fails goes `WAITING_APPROVAL` with `pending_approval_type = ENABLE_DEPENDENCY_EGRESS`
  (`bugclone_api.services.discovery.request_dependency_egress`, bound to the app spec hash and reused
  for later campaigns of the same project). The runner decides it like any other approval, which
  for this type needs `--approve --approve-build-egress`; without the flag the scenario is
  `BLOCKED: approval ENABLE_DEPENDENCY_EGRESS ...`. Against servers that predate the request, a
  campaign of a fresh project ends `FAILED: VALIDATION_FAILED: image build failed` (`ERROR`); such
  runs select one reproduction case per app first (same run, same per-app project), whose run asks
  for the build egress.
* **Wave-4 fields first, fallbacks kept.** The runner reads `AnalysisOut.status`,
  `InvariantOut.approval_id`, `FindingOut.reproduction_run_id` and `CampaignOut.llm_calls` when the
  server fills them and falls back to the older signals otherwise (the "poll again" warning, the
  project approvals inbox, the newest run of the finding's case, `coverage_summary["llm_calls"]`).
  A `FAILED` analysis is an `ERROR`, never a verdict.
* **Run events are paged.** `GET /runs/{id}/events` answers one page (100 events by default); the
  setup time reads every page with `limit=1000` through `BugCloneClient.paginate` until the first
  baseline event (at most 50 000 events).
* **DT-07 stays as the Master states it** (§21.9): a campaign whose only rule is an unapproved
  AI-proposed invariant must run and keep its findings at `NEEDS_ORACLE_REVIEW`; the ambiguous
  scenarios expect that status and never `VERIFIED_DEFECT`. A server that refuses such a campaign
  scores `ERROR` on them (no answer), not a pass.
* **Cost** is an estimate from `--price-per-1k-tokens` and the reported token counts.
* **Canary scan** covers `report.json` and every member of the downloaded capsule. When the export
  is refused or not ready, only `report.json` is scanned and the reason is recorded.
* **Run outputs** go to the gitignored `benchmarks/results/runs/`. The committed baseline is
  micro-only until a full stack run is recorded; stack metrics are `null` there.
* **Discovery flaky fixtures** induce a transient fault through the `fault_scenarios` capability
  rather than relying on timing.
* **Seeds are deterministic**: the default seed is `20261`; canaries, idempotency keys and
  materialized datasets depend only on the seed, the run label and the case id.
* **Exit codes**: 0 OK; 1 gate failure, regression or validation failure; 2 usage (including an
  empty selection); 3 backend unavailable or every item `BLOCKED`.

## Contract gaps

Contracts 0.11 (`docs/architecture/wave4-contracts.md`) closed the gaps of wave 3: the runner now
reads `AnalysisOut.status`, `InvariantOut.approval_id`, `FindingOut.reproduction_run_id`,
`CampaignOut.llm_calls` and `CampaignOut.pending_approval_type`, and lists project approvals with
the SDK's `list_project_approvals`. The producers (wave4/api, wave4/orchestrator) fill the new fields
in their own branches; until a server does, the fallbacks below apply and are tested:

* A server that leaves `AnalysisOut.status` null: a pending analysis is detected from its "poll
  again" warning.
* A server without `InvariantOut.approval_id`: the `APPROVE_INVARIANT` approval is found in
  `GET /projects/{id}/approvals?status=PENDING&approval_type=APPROVE_INVARIANT` through its scope
  material `<invariant_id>@v<version>`; an SDK without `list_project_approvals` falls back to the
  documented route through the SDK's authenticated transport.
* A server without `FindingOut.reproduction_run_id`: the newest run of the finding's case decides it.
* A server without `CampaignOut.llm_calls`: model calls are read from `coverage_summary["llm_calls"]`
  when present; otherwise they are not counted (`null`), never `0`.
* An API build without the discovery routes answers HTTP 404 on `/projects/{id}/invariants`; the
  runner then reports `BLOCKED: discovery API not available on this server` with a remediation
  (tested by emulating such a build in front of the real API).

Still open:

* `CapsuleOut.pending_approval_id` keeps naming the EXPORT_CAPSULE approval after it was decided,
  and `BugCloneClient.download_capsule` raises `ApprovalRequired` whenever it is set; the runner
  reads the approval status and downloads the artifact directly (server-side check).
* `BugCloneClient.wait_for_capsule` raises `TimeoutError` instead of a typed SDK error; the runner
  polls `get_capsule` itself with its own deadline.

## Cross-package requests

Wave-3 requests and where wave 4 put them (status as of this branch; the other wave-4 branches
are not merged here):

| Request | Owner in wave 4 | State |
|---|---|---|
| SDK `list_project_approvals(project_id, status=, approval_type=)` | clients | done on `main` (used here) |
| `InvariantOut.approval_id`, `FindingOut.reproduction_run_id`, `CampaignOut.llm_calls` | domain (done, 0.11); api, orchestrator fill them | read here when present |
| Discovery requests `ENABLE_DEPENDENCY_EGRESS` instead of `FAILED: VALIDATION_FAILED` | api (`request_dependency_egress`), orchestrator | interface 3 of wave 4; decided here under `--approve-build-egress` |
| A retried baseline gets a new logical invocation | orchestrator | open in wave 4 |
| Offline-first `npm ci` fails fast without a network | orchestrator / runner | open in wave 4 |
| Reuse an approved build egress for the same app spec hash | api (interface 3) | open in wave 4 |
| `issue_actor_tokens` after every fixture load and reset | orchestrator, runner (interface 6) | open in wave 4 |
| A negative control for aggregate (handoff) findings | orchestrator | open in wave 4 |
| DT-07: run an unapproved AI-proposed invariant and keep findings `NEEDS_ORACLE_REVIEW` | orchestrator / discovery | decided by the Master (§21.9, DT-07); open in wave 4 |
| `setup_demo_repos.py` produces manifest-consistent repositories | demo scripts | done on `main` (the bugged commit drops the manifest's `patches:` block instead of keeping `patches/`) |

Still requested from other owners:

* **SDK** (`packages/sdk-python`): `download_capsule` deciding on the approval's status rather than on
  the presence of `pending_approval_id`, and a typed timeout error from `wait_for_capsule`.

## Known limitations

* The complete suites have not been run end to end. Recorded runs (subsets, listed with what was
  left out) are in `benchmarks/results/` and interpreted in `docs/evidence/evidence-benchmarks.md`;
  the committed baseline holds micro-benchmark values only.
* The `demo-api` (Node.js) image build is attempted offline first and `npm ci` needs about ten
  minutes to give up without a network; with `--case-timeout 600` such a case times out before its
  build-egress approval can take effect. Use a case timeout of at least 1 800 s for `demo-api`, or
  pre-build its image.
* The orchestrator retries a baseline that hit infrastructure failures under the same logical
  invocation; the retry then fails with "a different oracle result was already recorded for this
  logical invocation". The runner reports such runs as they end (`FAILED`).
* The in-process worker needs `BUGCLONE_ENGINE_IMAGE` (or `BUGCLONE_ENGINE_BIN`) in the
  environment of the run on hosts without a native engine; without it, reduction and negative
  controls are skipped and verified cases end `CANDIDATE`.
* Against a stack without an orchestrator worker, runs and campaigns stay `QUEUED` (they time out
  and are cancelled).
* The API snapshots the demo repositories from the paths the runner sends, so those paths must be
  readable by the API process (a stack in containers needs the demo home mounted).
* On Windows the API's git snapshot fails with HTTP 500 when `BUGCLONE_HOME` is deeply nested
  (the snapshot tar path exceeds `MAX_PATH`); the contract tests use a short temporary home.
* Engine speedups measured in container mode are not comparable with a native binary.

## Tests

```sh
uv run python -m pytest benchmarks/runner -q                          # everything, Docker tests skip without Docker
uv run python -m pytest benchmarks/runner -q -m "not docker and not slow"
```

Golden reports live in `tests/golden/`; regenerate them with `BUGCLONE_BENCH_UPDATE_GOLDEN=1` after
an intended rendering change and review the diff.
