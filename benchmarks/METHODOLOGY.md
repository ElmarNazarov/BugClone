# Benchmark methodology

This document describes how BugClone is measured on its two locked suites, how a full round runs,
and what the published raw metrics contain. It is the public methodology that Master §19.7 asks for
(gate: "public methodology and raw sanitized metrics") for FP-29 (full benchmark) and BD-22
(DiscoveryBench). The requirements and thresholds come from the Master specification (internal,
§14.2–14.3, §19.7, §21.10; IDs indexed in [`specs/requirements.yaml`](../specs/requirements.yaml)); this document
restates them and never changes them. Results are in [`results/`](results/README.md), with their
interpretation in [docs/evidence/evidence-benchmarks.md](../docs/evidence/evidence-benchmarks.md).

## 1. What is measured

| Suite | File | Items | Composition (as locked) |
|---|---|---|---|
| BugCloneBench 2.0.0 | [`suites/bugclone-bench/suite.yaml`](suites/bugclone-bench/suite.yaml) | 86 reproduction cases | 53 positive, 33 negative/unknown, 37 holdout |
| BugCloneDiscoveryBench 1.0.0 | [`suites/discovery-bench/suite.yaml`](suites/discovery-bench/suite.yaml) | 47 discovery scenarios | 22 positive, 25 negative/expected/ambiguous/infra/flaky, 19 holdout |

`python -m bugclone_bench list` prints the same numbers from the suite files.

## 2. Case selection

* **Fictional targets only.** Every case and scenario uses one of the four demo applications under
  [`examples/`](../examples) and data from their deterministic generators (seed `20261` by default).
  No real personal data, customer record or third-party website is used (Master §14.2).
* **Ground truth before evaluation.** Each case declares its app, bugged and known-good revision,
  public evidence, expected verdict(s), the labelled failure signature, bounds on the minimal
  dataset, the expected fix verdict and its privacy canaries. Each discovery scenario declares its
  planted defects, their classes, the reviewed invariants and the observation surface. Eligible
  positives are listed in the suite files before any run.
* **Categories** follow Master §14.2: relational integrity, business invariants, input edge cases,
  API failures, UI and multimodal, negative controls, privacy, isolation and flaky cases.
  Templates expand into variants (data scale, report wording, boundary values, seeds); the
  expanded ids are the unit of measurement.
* **Locked holdout.** The holdout split is part of every full round. Prompts and heuristics are not
  tuned on it; changing a suite needs a new suite version, a changelog entry and keeping the old
  results (Master §14.3, §20.7).
* **No denominator editing.** A full round selects every item, including the cases that earlier
  partial runs deferred. A case that cannot run is `BLOCKED` with a reason and remediation and is
  excluded from the rates, but it stays in the report and in the published counts.

## 3. Environment

| Aspect | Full round on GitHub Actions ([`benchmark-full.yml`](../.github/workflows/benchmark-full.yml)) |
|---|---|
| Runner | GitHub-hosted `ubuntu-24.04` runners, one per shard; the report's environment block records OS, CPU count, memory, Python and Docker versions of the first shard |
| Product | the commit under test, `uv sync --all-packages --locked`, images built in the job with `scripts/dev/build_images.py` |
| Backend | `--in-process`: the control-plane API on SQLite inside the runner plus a `python -m bugclone_orchestrator worker` with a private home; cases run in the real Docker sandbox |
| Approvals | `--approve`: the runner decides its own launch plans, reference-data use, capsule exports and campaigns with the reviewed scope hash; every decision counts as a human review turn in the report |
| Network | `--approve-build-egress`: dependency egress is approved for the build phase of the demo images only; runtime sandboxes stay on internal networks; the report lists this flag under limitations |
| Model | the workflow passes no model provider or credentials; the report records provider and model as unset, and whatever the product does without a model is what is measured |
| Cache | `--cache-state cold`: each runner starts without image or dependency caches |
| Seed | `20261` for every shard (the merge refuses shards with different seeds or commits) |

Local runs (`python -m bugclone_bench run`, see [README](README.md)) use the same runner and report
format against a running stack or in-process; their environment block names that host.

## 4. Oracle and verdicts

Verdicts come only from the product's deterministic oracle and verification gate (Constitution I):
the benchmark never assigns a verdict from model output. The runner drives the product through its
public API, waits for the terminal state, and grades the observed verdict, failure signature,
minimal dataset, capsule replay and fix verdict against the predeclared ground truth
(`bugclone_bench.grading`). A false `VERIFIED_REPRODUCTION` on a negative, different-failure,
flaky or infrastructure case, and a `VERIFIED_DEFECT` on a clean, expected, ambiguous, infra or
flaky scenario, are counted as strict false positives. Flaky cases use coin-flip oracles with 10
repetitions, so a correct product falsely verifies one with probability 2^-10 per case.

## 5. Metrics and thresholds

Metrics are computed by `bugclone_bench.metrics` and gates by `bugclone_bench.gates`; every rate is
reported with its numerator, denominator and Wilson 95% interval. `BLOCKED` items are excluded
from rates; `ERROR` and `TIMEOUT` items count as measured failures.

| Gate | Threshold (Master) | Reference |
|---|---|---|
| `core.corpus` | ≥ 30 cases, ≥ 20 positive, ≥ 10 negative/unknown, ≥ 10 holdout | §14.2 |
| `core.vrr` Verified Reproduction Rate | ≥ 70% of eligible positives | §14.3 |
| `core.false_verified` | 0 false VERIFIED on negative/unknown/flaky/infra cases | §14.3, §17 |
| `core.fresh_replay` | ≥ 95% of attempted verified capsules replay | §14.3 |
| `core.fresh_replay_curated` | 100% for curated demo cases | §14.3 |
| `core.synthetic_share` | ≥ 60% of verified data-dependent cases are synthetic-only | §14.3 |
| `core.reduction` | median reduction ratio ≥ 80% on small-trigger cases | §14.3 |
| `core.canary_leakage` | 0 seeded privacy canaries in exports | §14.3, NFR-24 |
| `core.infra_classification` | curated infrastructure failures are never VERIFIED | §14.3 |
| `core.flaky` | flaky cases stay FLAKY/CANDIDATE | §14.2 |
| `core.fix_verification` | known fix verified: baseline fails, fix passes, control passes | §17 |
| `core.not_enough_evidence` | insufficient-information cases end NEEDS_INPUT/HYPOTHESIS_ONLY | §17 |
| `full.corpus` | ≥ 80 cases, ≥ 50 positive, ≥ 30 negative/unknown, ≥ 24 holdout | §19.7 |
| `full.vrr_holdout` | ≥ 70% verified on the positive holdout | §19.7 |
| `full.setup_median` | median setup (cached small Compose demo) ≤ 5 min | §19.7 |
| `full.reproduction_p95` | p95 core small reproduction ≤ 15 min | §19.7 |
| `nfr.enqueue` | 95% of queued runs get a job handle within 2 s | NFR-03 |
| `nfr.read_latency` | run status read p95 ≤ 300 ms (informational under benchmark load) | NFR-02 |
| `nfr.budget` | no run exceeds its configured budget | NFR-07 |
| `nfr.engine` | Rust engine ≥ 2× the Python reference at the largest size | NFR-11 |
| `discovery.corpus` | ≥ 40 scenarios, ≥ 20 positive, ≥ 20 negative, ≥ 12 holdout | §21.10 |
| `discovery.recall` | verified discovery recall ≥ 60% of eligible planted defects | §21.10 |
| `discovery.strict_false_positives` | 0 VERIFIED_DEFECT on clean/expected/ambiguous/infra/flaky | §21.10, DT-18 |
| `discovery.replay` | verified finding capsules replay ≥ 95% | §21.10 |
| `discovery.campaign_wall` | small cached demo campaign ≤ 30 min | §21.10 |

Reported without a threshold: runtime distributions per category, setup and enqueue times,
candidates and oracle runs per case, minimality coverage, model calls and tokens (cost only as a
marked estimate), duplicate rate, time to first verified finding, actions, episodes and coverage.

The overall status is `PASS` only when every mandatory gate passes on a complete selection. A
failed mandatory gate makes it `FAIL`, also on a subset; otherwise any subset, missing shard or
unmeasured mandatory gate makes it `INCOMPLETE`. A missed threshold is published as missed; the release does not claim it.

## 6. How a full round runs (sharding)

One round of both suites takes 6–10 runner hours, while a GitHub-hosted job may run 6 hours. The
workflow `benchmark-full` (weekly schedule and manual dispatch) therefore runs three jobs:

1. **plan** prints the job matrix with `python -m bugclone_bench.shards matrix`. The ids of each
   suite are sorted and dealt round-robin: shard `i` of `n` holds the sorted ids at positions
   `i, i+n, i+2n, …`. The assignment depends only on the suite content and the shard count. Default
   counts: 12 shards for BugCloneBench (7–8 cases each) and 8 for DiscoveryBench (5–6 scenarios
   each), so the worst case (every item at its timeout: 1800 s per case, 2400 s per campaign) plus
   setup stays below the 350-minute job timeout. Counts and timeouts are dispatch inputs.
2. **shard** (one job per matrix entry, `fail-fast: false`) builds the images, then runs
   `python -m bugclone_bench.shards run`, which calls `bugclone_bench run` with the exact ids of
   the shard as `--case` patterns and writes `shard.json` (suite, shard index and count, ids, exit
   code) next to the shard's report. Raw shard outputs are uploaded as `bench-shard-<suite>-<nn>`
   artifacts even when the job fails.
3. **merge** downloads every shard artifact and runs `python -m bugclone_bench.shards merge`. It
   concatenates the per-item results in suite order and recomputes metrics, gates and the overall
   status with the same functions as a single run, so the merged report has the same
   `bench-report.v1` schema and the same numbers a one-job run over the same results would have.
   It then exports the anonymised raw metrics (section 7), writes the Markdown report to the job
   summary and uploads everything as the `bench-full-report` artifact (kept 90 days).

The merge refuses shards that ran with different seeds or commits, duplicated shards or items, and
different shard counts for one suite. A shard that produced no report (job failure, timeout,
everything `BLOCKED`) is named in the limitations together with its items; those items are left
out of the selection, so the round can never be `PASS` (it is `INCOMPLETE`, or `FAIL` when a
measured gate fails).

## 7. Published raw metrics

`python -m bugclone_bench.raw_metrics REPORT.json --out DIR` writes
`<stem>.raw-metrics.json` (schema `bugclone.bench-raw-metrics.v1`), `<stem>.cases.csv` and
`<stem>.scenarios.csv`:

* **kept**: suite, case and scenario ids, app, category, label, split, flags, expected and observed
  verdicts, statuses, grades, signature kind/operation/check ids/HTTP status/error code, dataset
  sizes and reduction counters, budgets, timings (including the sampled read latencies), replay and
  fix outcomes, canary counts, coverage counts, finding statuses, gates, selection, suite summaries
  and the hardware/version facts of the environment block;
* **dropped**: the API URL, run, capsule, campaign and finding ids, stable markers copied from
  failure output, the paths of scanned artifacts and the reference-fixture digest;
* **scrubbed**: free text (errors, blocked reasons, remediations, stop reasons, grade notes,
  limitations, the run label) has URLs, absolute paths, e-mail and IP addresses, `host:port`,
  bearer and vendor tokens, long random strings and the current user and host names replaced by
  placeholders, passes through the BugClone privacy scanner and is cut to 300 characters.

Before anything is written, the output is searched once more for the redaction terms and
absolute-path shapes; if anything survives, nothing is written and the command exits 1.

## 8. Known limits

* Numbers describe the curated suites on the recorded environment only; they are not a guarantee
  about real-world bugs or other hosts.
* Shards run on separate hosted runners of the same label. Hardware can differ slightly between
  them, and the environment block describes the first shard only.
* Every shard starts cold, so the first case of each shard includes image and dependency builds;
  `full.setup_median` is defined for a cached demo and is affected by this.
* A shard that exceeds the 6-hour job limit loses its report (the runner writes it at the end),
  and its items appear as missing, not as failures. Lower the per-shard load (more shards) rather
  than raising timeouts.
* No model provider is configured in CI; model-dependent behaviour is measured as the product
  behaves without one.
* `--approve` makes the benchmark its own reviewer for the approval types listed in
  `bugclone_bench.backends.BENCH_APPROVAL_TYPES`; human review effort is reported as review turns,
  not measured.
* Reports produced by test backends are marked `simulated` and are never measurements.
