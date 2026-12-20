# Evidence: benchmark and NFR measurement runs

**Report committed** 2026-12-02

> **Measurements by an automated agent, pending maintainer acceptance.** Every number below comes
> from a JSON report written by `python -m bugclone_bench`, with dates aligned to Git in
> [`benchmarks/results/`](../../benchmarks/results/README.md). The verdicts are those of the
> benchmark gates and the deterministic oracle; the agent assigned none. Nothing here accepts a
> requirement.

| Field | Value |
|---|---|
| IDs | NFR-02, NFR-03, NFR-09, NFR-11, NFR-24, FP-29, FT-25, BD-22, DT-18 |
| Execution times | 00:02–02:01 UTC |
| Executed by | automated agent (wave-3 evidence task); not a maintainer |
| Host | Windows 11 Pro 10.0.26300, Intel Core Ultra 7 265KF (20 logical CPUs), 64 GiB RAM; Docker Desktop 29.7.2 on WSL 2 (VM: 20 CPUs, 16 GiB); Python 3.12.9 |
| Product code | unchanged from `main` `c8a9e2f` in every run (`apps/`, `packages/`, `workers/`, `examples/`, `schemas/` have no diff on this branch) |
| Benchmark code | branch `wave3/evidence`; the commit of each run is listed with it below |
| Load | runs overlapped: the BugCloneBench subset ran 00:04–01:26 next to the DiscoveryBench runs, a Rust build of another task and unrelated containers on the same Docker VM |
| Data | fictional demo applications (`examples/`) and synthetic fixtures only |

Reports written before commit `b7a6cee` record in `environment.git_commit` the checkout's HEAD at
report time, not at the start (fixed in that commit). For those runs the table states the commit
that was checked out when the run started, read from the commit log.

## Runs

| Report | Started (UTC) | Bench code | Selection | Result |
|---|---|---|---|---|
| `2026-12-02-micro` | 00:02 | `14db13b` | micro: engine (container mode), oracle, capsule, privacy; full mode | 4 × OK; engine container mode 0.51× |
| `2026-12-02-bugclone-bench-inprocess` | 00:04 | `14db13b` (report field: `e2678aa`) | 22 of 86 BugCloneBench cases | 0 false VERIFIED of 11 negative/unknown/flaky/infra; VRR 4/11 |
| `2026-12-02-discovery-bench-offline` | 00:31 | `de27270` (runner code as of `032b04c`) | 11 DiscoveryBench scenarios, no build egress | 11 × ERROR (no image could be built) |
| `2026-12-02-discovery-bench-primed` | 00:38 | `de27270` (runner code as of `032b04c`; report field: `c67282e`) | 10 scenarios + 2 reproduction primers | 0 strict false positives of 7; recall 0/3 (handoff runs not followed) |
| `2026-12-02-discovery-bench-handoff` | 01:41 | `7f4b471` | 4 scenarios, handoff runs followed | 0 strict false positives of 2; recall 0/2 (product result) |
| `2026-12-02-nfr-dataset-scale` | 01:09 | `c67282e` | NFR-09 small and medium profiles | PASS |
| `2026-12-02-nfr-02-api-latency` | 01:34 | `7f4b471` | NFR-02, SQLite and PostgreSQL 16.16 | PASS |
| `2026-12-02-nfr-11-engine` | 01:37 | `7f4b471` (tree dirty: one uncommitted bench test file) | NFR-11 at 10k, 100k, 1M rows | PASS at 1M rows |

Two further runs were made and **discarded, not committed**: a DiscoveryBench confirmation started
without `BUGCLONE_ENGINE_IMAGE` (an operator error: the worker had no dataset engine, so reduction
and negative controls did not run), and its rerun under the same label, which the API answered from
its idempotency records with the same campaigns. The `handoff` run replaces both.

## BugCloneBench subset (in-process API, orchestrator worker, real Docker sandbox)

Command: `python -m bugclone_bench run --in-process --suite bugclone-bench --case <22 ids> --approve
--approve-build-egress --case-timeout 600` with `BUGCLONE_ENGINE_IMAGE=bugclone/engine:dev`.

**Selection (locked suite, 22 of 86 cases).** Every application, and every ground-truth class at
least once: demo-order-system 9 (4 positive, 2 negative, infra, flaky, unknown), demo-api
(invoice) 5 (3 positive, 2 negative), demo-data-only (revenue) 3 (positive, negative, infra),
warehouse-crm 5 (3 positive, 2 negative). **Dropped, 64 cases** — further seed, scale, view and
holdout variants and further defects of the same apps (demo-order-system 12 positive and 5 negative; demo-api 10
positive, 4 negative, flaky, infra, unknown; demo-data-only 9 positive, 2 negative, flaky, unknown;
warehouse-crm 11 positive, 4 negative, flaky, unknown) — to stay near the hour's budget. A partial
selection makes the overall status `INCOMPLETE`/`FAIL`, never `PASS`.

| Case | Truth | Result | Verdict |
|---|---|---|---|
| order-overshipment--base, --seed-11, -ui--base, order-privacy-canary--log | positive | COMPLETED | VERIFIED_REPRODUCTION (4/4) |
| order-overshipment-fixed--synthetic, order-trigger-removed--raised-quantity | negative | COMPLETED | NO_REPRODUCTION |
| order-flaky-coinflip | flaky | COMPLETED | FLAKY |
| order-unknown-vague | unknown | COMPLETED | NEEDS_INPUT (analysis only) |
| order-missing-service | infra | ERROR | FAILED / NOT_EVALUATED |
| invoice-* (5 cases) | 3 positive, 2 negative | TIMEOUT at 600 s | none (cancelled) |
| revenue-double-count--base | positive | TIMEOUT at 600 s (in VERIFYING) | none (cancelled) |
| revenue-fixed--synthetic | negative | COMPLETED | NO_REPRODUCTION |
| revenue-command-timeout | infra | ERROR | FAILED / NOT_EVALUATED |
| warehouse-* (5 cases) | 3 positive, 2 negative | ERROR | FAILED / NOT_EVALUATED |

| Gate / metric | Value |
|---|---|
| `core.false_verified` (Master §14.3, §17) | **0 false VERIFIED over 11/11 measured** — PASS |
| `core.vrr` Verified Reproduction Rate | 4/11 = 0.364 (Wilson 95 % 0.152–0.646) — FAIL (≥ 0.70) |
| `core.fresh_replay`, curated | 4/4, 2/2 — PASS |
| `core.synthetic_share` | 1/4 — FAIL (≥ 0.60) |
| `core.reduction` median row reduction | 0.995 over 4 cases — PASS |
| `core.canary_leakage` (NFR-24) | 1 canary in each of 3 privacy cases, 0 leaked — PASS; but only the order case produced a capsule (18 members scanned); the invoice case timed out (nothing scanned) and the warehouse case failed (report only) |
| `core.infra_classification`, `core.flaky`, `core.fix_verification`, `core.not_enough_evidence` | 2/2, 0 flaky VERIFIED of 1, 1/1, 1/1 — PASS |
| `nfr.enqueue` (NFR-03) | 21/21 runs got a job handle within 2 s; enqueue median 0.023 s, max 0.029 s — PASS |
| `full.setup_median`, `full.reproduction_p95` | 19.0 s, 102.3 s over 15 runs — PASS |
| `nfr.budget` | 0 of 22 runs over budget — PASS |
| time to VERIFIED | median 73.2 s, max 114.2 s (4 runs) |
| LLM calls, tokens | 0 (deterministic path) |

## DiscoveryBench

**Offline run** (11 scenarios, `--approve --approve-build-egress`): every campaign of the four apps
that build images ended `FAILED: VALIDATION_FAILED: image build failed for service 'api'`; the
discovery worker uses an approved `ENABLE_DEPENDENCY_EGRESS` of the project but never requests one,
so a fresh project cannot build. `wh-ai-proposed-rule--s1` was refused (invariant neither declared nor
approved) and `revenue-no-surface--s1` (infra) was refused (no OpenAPI document). 0 strict false
positives over 7 negative scenarios.

**Primed run** (same seed, so the same per-app projects; one reproduction case per app first, whose
build-egress request the operator flag decided): 10 scenarios, `invoice-api-error--functional-fuzz-s1`
dropped because the `demo-api` offline build alone outlasts the case timeout (below).

| Scenario | Truth | Campaign | Episodes / actions | Findings |
|---|---|---|---|---|
| wh-allocation--model-based-s1 | positive | COMPLETED | 10 / 79 | 7 expected, 1 needs oracle review, 1 candidate |
| wh-duplicate-event--s1 | positive | COMPLETED | 10 / 48 | 5 expected, 2 needs oracle review, 2 candidates |
| order-overshipment--boundary-values-s1 | positive | COMPLETED | 10 / 78 | 2 expected, 1 candidate |
| wh-clean--s1 | clean | BUDGET_EXHAUSTED (reported ERROR then; counted as answered since `e2678aa`) | 9 / 100 | 9 expected |
| order-clean--s1 | clean | COMPLETED | 10 / 52 | 2 expected |
| wh-buyer-expected--s1 | expected | COMPLETED | 10 / 73 | 7 expected |
| wh-ai-proposed-rule--s1 | ambiguous | FAILED (unapproved AI invariant refused) | 0 | none |
| wh-transient-fault--s1 | flaky | COMPLETED | 10 / 47 | 5 expected |
| revenue-no-surface--s1 | infra | FAILED (no OpenAPI document) | 0 | none |
| order-device-unsupported | infra | COMPLETED | 10 / 0 | none |

Gates: `discovery.strict_false_positives` **0 over 7/7 measured** — PASS; `discovery.recall` 0/3 —
FAIL; `discovery.campaign_wall` max 337 s — PASS (≤ 1 800 s); expected-behaviour accuracy 1/1;
duplicate rate 0/44. The recall of this run is a harness artefact: the runner stopped at the end of
the campaign, while a finding becomes `VERIFIED_DEFECT` only through the reproduction run of its
case (BD-17), and those runs were left waiting for their launch plans. Fixed in `6dea10a`.

**Handoff run** (`7f4b471`, `BUGCLONE_ENGINE_IMAGE` set, handoff runs followed; same projects, so no
primer was needed; 4 scenarios: two positives with a candidate in the primed run, one clean, one
expected-behaviour):

| Scenario | Truth | Campaign | Episodes / actions | Findings | Handoff reproduction run |
|---|---|---|---|---|---|
| wh-allocation--model-based-s1 | positive | COMPLETED, 275 s | 10 / 79 | 7 expected, 1 needs oracle review, 1 candidate | launch plan and build egress approved; `FAILED / NOT_EVALUATED` (`actor_credentials_missing`, then the baseline retry conflict) |
| order-overshipment--boundary-values-s1 | positive | COMPLETED, 94 s | 10 / 78 | 2 expected, 1 candidate | launch plan and build egress approved; `COMPLETED / CANDIDATE`: 3/3 replays matched, rows reduced 1 054 → 42 (reduction budget of 99 iterations used up), negative control not run ("no negative-control dataset satisfies the inverted trigger") |
| order-clean--s1 | clean | COMPLETED, 86 s | 10 / 52 | 2 expected | none |
| wh-buyer-expected--s1 | expected | COMPLETED, 226 s | 10 / 73 | 7 expected | none |

Gates: `discovery.strict_false_positives` **0 over 2/2 measured** — PASS; `discovery.recall` 0/2 —
FAIL (no candidate reached `VERIFIED_DEFECT`; candidate-to-confirmation 0/2);
`discovery.campaign_wall` max 275 s — PASS. With the harness defect fixed, the recall of 0 is now a
product result: findings 1 and 6 below.

## NFR measurements

### NFR-02 API latency (`2026-12-02-nfr-02-api-latency`)

Real API (`python -m bugclone_api serve` under uvicorn on an ephemeral port), 10 concurrent asyncio
clients each with its own read-only service token, 100 synthetic cases with 100 runs in one
project, five metadata read endpoints, 300 measured requests per client at 10 requests/s each after
a warm-up. Runs overlapped with the DiscoveryBench handoff run.

| Database | Requests | Errors | p50 ms | p95 ms | p99 ms | max ms | Worst endpoint p95 | Verdict |
|---|---:|---:|---:|---:|---:|---:|---|---|
| SQLite (aiosqlite file) | 3 000 | 0 | 49.2 | 193.4 | 291.9 | 450.4 | `GET /projects/{id}/cases` 276.6 ms | PASS |
| PostgreSQL 16.16 (`bctest-pg-*` container, removed) | 3 000 | 0 | 31.1 | 59.4 | 75.3 | 106.1 | `GET /projects/{id}/cases` 73.8 ms | PASS |

The SQLite list endpoint leaves 8 % headroom under the 300 ms target on this loaded host. The first
attempt of this measurement was `BLOCKED`: seeding 200 writes from one principal hit the API's rate
limit (HTTP 429); the seeder now waits out `Retry-After` (`7f4b471`).

### NFR-09 dataset scale (`2026-12-02-nfr-dataset-scale`)

Deterministic synthetic FK trees (fan-out 4, one planted orphan) through `EngineClient` in container
mode (`bugclone/engine:dev`, no network, read-only, 4 GiB):

| Profile | Tables | Rows | Fixture JSON | validate s | closure s | reduce step s | Agrees with Python reference | Over-limit request (2 000 000 rows) |
|---|---:|---:|---:|---:|---:|---:|---|---|
| small | 10 | 50 000 | 4.1 MiB | 0.30 | 0.36 | 0.56 | yes | refused `INVALID_INPUT` |
| medium | 100 | 1 000 000 | 83.4 MiB | 7.10 | 7.42 | 12.37 | yes | refused `INVALID_INPUT` |

Verdict PASS (both profiles complete, results agree, the limit error is typed and actionable).

### NFR-11 engine speedup (`2026-12-02-nfr-11-engine`)

The Windows host cannot build the engine natively (no MSVC), and container mode times a `docker
run` per call (the micro run measured 0.51× that way). The measurement therefore runs the release
binary of `bugclone/engine:dev` and the Python reference inside one throwaway Linux container
(`python:3.12.12-slim-bookworm`, `--network none`, read-only, no capabilities; image removed
afterwards); median of 3 repeats.

| Rows | graph.validate | graph.closure | reduce.next_candidate | Rust peak RSS (largest op) |
|---:|---:|---:|---:|---:|
| 10 000 | 2.71× | 2.09× | **1.72×** (below 2×) | 24 MiB |
| 100 000 | 2.59× | 2.30× | 3.14× | 218 MiB |
| 1 000 000 | 2.52× | 2.26× | 2.75× | 2 012 MiB (Python 965 MiB) |

Verdict PASS: every operation at 1 000 000 rows reaches ≥ 2× and all results agree. Reported, not
hidden: `reduce.next_candidate` at 10 000 rows is 1.72×, and the Rust process uses about twice the
peak memory of the Python reference at 1 M rows.

## Product findings (cross-package requests)

1. **Warehouse reproduction runs never authenticate their actors.** `bugclone_runner`'s
   `issue_actor_tokens` (mint the app's synthetic tokens after a fixture load) has no caller in the
   orchestrator, so every request of an authenticated app fails `actor_credentials_missing`; all 5
   warehouse cases and every warehouse discovery handoff ended `FAILED / NOT_EVALUATED`.
2. **A retried baseline fails on its own records.** After three infrastructure failures the run goes
   `RETRYING`; the retry records `eval:baseline:<hash>#infra1` again with a different duration and
   the API refuses it ("a different oracle result was already recorded for this logical
   invocation"), so the run ends `FAILED / NOT_EVALUATED` instead of a classified infrastructure
   result (`workers/orchestrator/.../evaluation.py`, key `f"{key}#infra{attempt + 1}"`). Seen in 7 of the
   22 BugCloneBench cases (the 5 warehouse cases, `order-missing-service`, `revenue-command-timeout`)
   and in every warehouse handoff.
3. **The `demo-api` offline build takes about ten minutes to fail.** The offline-first build runs
   `npm ci` without a network; npm retries for ~600 s before the build-egress approval is even
   requested, so all 5 invoice cases timed out at 600 s (the Python demos fail offline in seconds).
4. **Discovery cannot request build egress.** Campaigns use an approved `ENABLE_DEPENDENCY_EGRESS` of
   the project but fail `VALIDATION_FAILED` instead of asking for one.
5. **Discovery refuses an unreviewed AI-proposed invariant outright.** DT-07 expects such a run to
   keep findings at `NEEDS_ORACLE_REVIEW`; the worker refuses the campaign ("neither declared nor
   approved"). No false VERIFIED results either way; the suite expectation and the worker disagree
   and need a decision.
6. **Discovery handoffs end `CANDIDATE`.** The order handoff reproduced the violation 3/3 and reduced
   the dataset, but "no negative-control dataset satisfies the inverted trigger", so the strict
   verification is incomplete and the finding stays `CANDIDATE` (recall 0).

## What is missing for acceptance

* The complete locked suites (86 + 47 items, including the holdout) on an idle host, with the
  findings above resolved; FP-29, FT-25, BD-22 and DT-18 need that run.
* A maintainer review of this document and of the committed reports.
