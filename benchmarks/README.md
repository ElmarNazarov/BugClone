# Benchmarks

BugClone is measured on curated, fictional applications with predeclared ground truth. This folder
holds the two suites, the runner that scores them, the committed report schemas and the measured
baseline:

| Path | Content |
|---|---|
| [`suites/bugclone-bench/`](suites/bugclone-bench/suite.yaml) | **BugCloneBench**: reproduction cases (Master §14.2–14.3) |
| [`suites/discovery-bench/`](suites/discovery-bench/suite.yaml) | **BugCloneDiscoveryBench**: discovery campaigns (§21.10) |
| [`runner/`](runner/README.md) | `bugclone-bench` (import `bugclone_bench`): runner, metrics, gates, reports, micro-benchmarks |
| [`schemas/`](schemas/bench-report.v1.json) | JSON Schemas of the report and the baseline (generated from the pydantic models) |
| [`results/baseline.json`](results/baseline.json) | measured baseline for regression comparison |
| [`results/`](results/README.md) `<date>-<suite>.json/.md` | committed, dated reports of recorded runs (see the results README) |
| `results/runs/` | ad-hoc run outputs (gitignored) |
| [`METHODOLOGY.md`](METHODOLOGY.md) | public methodology: case selection, environment, oracle, metrics, thresholds, sharded full rounds, raw metrics, known limits (Master §19.7) |

Every case uses one of the four demo apps under [`examples/`](../examples) and data from their
deterministic generators. Nothing here contains real personal data, and no number in a report is
simulated: a case that cannot run is reported as `BLOCKED` with a remediation and is excluded
from every rate.

## Run the full benchmark (one command)

Prerequisites: Docker, the BugClone images (`uv run python scripts/dev/build_images.py`), a running
stack (`just up`) with an orchestrator worker, and the stack's API token in
`$BUGCLONE_HOME/token` (or `$BUGCLONE_TOKEN`).

```sh
uv run python -m bugclone_bench run --approve --demo-home ~/.bugclone
```

* `--approve` lets the runner approve its own launch plans, reference-data use, capsule exports
  and discovery campaigns. It only decides the approval types listed in
  `bugclone_bench.backends.BENCH_APPROVAL_TYPES`, always with the server's reviewed scope hash,
  and every decision is counted as a human review turn in the report. Without it each case stops
  at its first approval and is reported as `BLOCKED: approval LAUNCH_PLAN pending`.
* `--demo-home DIR` builds the demo git repositories under `DIR/bench-repos/<app>` with the
  runner's own builder (commit 1 = `examples/<app>`, commit 2 = its patches applied, `patches/` kept
  in both so that the app manifests stay valid; idempotent). `--demo-builder script` uses
  [`scripts/demo/setup_demo_repos.py`](../scripts/demo/setup_demo_repos.py) instead, and
  `--demo-repos repos.json` passes that script's JSON output. The API snapshots these
  repositories, so the path must be readable by the API process.
* `--approve-build-egress` (with `--approve`) also approves `ENABLE_DEPENDENCY_EGRESS` for the
  build phase of the demo images, which install pinned dependencies; the runtime sandbox network
  stays internal and the report lists the flag under limitations.
* The API URL comes from `--api-url` or `$BUGCLONE_API_URL` (default `http://127.0.0.1:7460`).
* `--in-process` hosts the control-plane API inside the runner and starts
  `python -m bugclone_orchestrator worker` with a private home. It needs the `inprocess` extra and
  the orchestrator package; when the orchestrator is not importable every case is `BLOCKED` with
  the remediation.
* The report lands in `benchmarks/results/runs/<label>.json` and `<label>.md` (`--out` changes
  the directory). The JSON validates against
  [`schemas/bench-report.v1.json`](schemas/bench-report.v1.json).

`just benchmark` runs `uv run bugclone-bench run` with the same arguments. On hosts that block
console-script launchers, use `uv run python -m bugclone_bench` instead.

Useful selections (they make the run a subset, so the overall status is at best `INCOMPLETE`):

```sh
uv run python -m bugclone_bench list --split holdout                 # what would run
uv run python -m bugclone_bench run --suite bugclone-bench --split core --approve --demo-home ~/.bugclone
uv run python -m bugclone_bench run --case "order-overshipment--*" --app demo-order-system --approve --demo-home ~/.bugclone
uv run python -m bugclone_bench run --suite discovery-bench --approve --demo-home ~/.bugclone --campaign-timeout 1800
```

Other options: `--seed` (default `20261`), `--concurrency`, `--case-timeout`, `--no-replay`,
`--no-fix`, `--price-per-1k-tokens` (cost estimate), `--model-provider`/`--model`/`--cache-state`
(recorded in the environment block), `--micro all --micro-quick` (append micro-benchmarks),
`--require-pass` (exit 1 unless every mandatory gate passes).

### Exit codes

| Code | Meaning |
|---|---|
| 0 | the run finished; no mandatory gate failed and nothing regressed |
| 1 | a mandatory gate failed, a metric regressed against the baseline, or validation failed (`--require-pass`: anything but `PASS`) |
| 2 | usage error, including a selection that matches nothing |
| 3 | the backend is unavailable, or every selected item was `BLOCKED` |

## NFR measurements

```sh
uv run python -m bugclone_bench nfr api-latency --db both            # NFR-02, real API, SQLite and PostgreSQL
uv run python -m bugclone_bench nfr dataset-scale --engine-image bugclone/engine:dev   # NFR-09
uv run python -m bugclone_bench nfr engine --sizes 10000,100000,1000000 # NFR-11, native in Linux
```

Each writes a `bugclone.nfr-report.v1` JSON and a Markdown report (default `results/runs/`, `--out`
to change) with host facts, raw timings and a verdict; Docker-dependent parts are `BLOCKED` without
Docker. Details are in the [runner README](runner/README.md#nfr-measurements-bugclone_bench-nfr-).

## Stack-free checks

```sh
uv run python -m bugclone_bench validate        # pydantic validation of every suite + dataset materialization
uv run python -m bugclone_bench micro --quick   # micro-benchmarks, seconds
uv run python -m bugclone_bench micro           # full sizes (engine 10k/100k rows)
uv run python -m bugclone_bench schema --check  # committed schemas match the models
uv run python -m bugclone_bench report benchmarks/results/runs/<label>.json --baseline benchmarks/results/baseline.json
```

The micro-benchmarks measure the Rust engine against its Python reference (through
`bugclone_engine.bench`; set `BUGCLONE_ENGINE_IMAGE=bugclone/engine:dev` for container mode or
`BUGCLONE_ENGINE_BIN` for a native binary), oracle evaluation throughput, capsule build, pack,
inspect and verify, and privacy scanning throughput. Each one checks its own result (the engine
must agree with the reference, the privacy scanner must find the seeded canary) and reports
`ERROR` otherwise. Quick runs are never compared with the baseline, and container-mode engine
timings include a `docker run` per call, so they do not count as an NFR-11 measurement.

## Suites and ground truth

Suites are YAML files validated by `bugclone_bench.suite` (schema id `bugclone.bench-suite.v1`).
A suite is `locked`; changing a holdout case bumps its major version, and every change is listed in
the changelog at the top of the suite file. Reports of older versions stay in `results/` unchanged.

| Suite | Version | Change |
|---|---|---|
| `bugclone-bench` | 2.0.0 | `oracles/invoice-total.yaml` mirrors `examples/demo-api/oracle.yaml` again (the unresolvable `total-matches-lines` check made bugged invoice runs `INCONCLUSIVE`); ground truth and case list unchanged |
| `discovery-bench` | 1.0.0 | initial locked suite |

**BugCloneBench** (86 cases, 49 core and 37 holdout): 53 positive, 22 decoys where the reported
symptom is not reproducible (fixed revision, removed trigger row, misattributed id, wrong state,
wrong login, expected behaviour), 4 flaky, 3 infrastructure and 4 insufficient-information cases
over demo-order-system, demo-api, demo-data-only and warehouse-crm. Synthetic variants come from
templates: other generator seeds, scaled reference datasets, relocated trigger rows, reworded
reports, and decoys that drop the trigger. Each case declares:

* the expected verdict(s) — any `VERIFIED_REPRODUCTION` on a non-positive case is a false VERIFIED;
* the expected failure signature (operation, failed check ids, HTTP status, error code, markers);
* bounds on the minimal dataset size in rows;
* the expected fix verdict, replay and privacy flags.

**BugCloneDiscoveryBench** (47 scenarios, 28 core and 19 holdout): 22 with planted, discoverable
defects and 25 clean, expected-behaviour, ambiguous, infrastructure or flaky scenarios, mostly on
warehouse-crm. Each scenario declares the planted defect ids with the invariant or failure class
that detects them, the reviewed invariants, the arm (model-based, boundary values,
coverage-guided, property-based, AI-guided) and the budget. Flaky scenarios inject a transient
fault, so a `VERIFIED_DEFECT` on them is a strict false positive.

## Full rounds on GitHub Actions and raw metrics

The [`benchmark-full`](../.github/workflows/benchmark-full.yml) workflow runs every case of both
locked suites, deferred ones included, weekly and on manual dispatch. One round takes 6-10 runner
hours, so the suites are split into shards (sorted ids dealt round-robin, one job per shard) and a
final job merges the shard reports into one `bench-report.v1` report:

```sh
uv run python -m bugclone_bench.shards matrix --shards bugclone-bench=12 --shards discovery-bench=8
uv run python -m bugclone_bench.shards ids --suite bugclone-bench --count 12 --index 0   # one shard's ids
uv run python -m bugclone_bench.shards run --suite bugclone-bench --count 12 --index 0 --out shard-0 \
  -- --in-process --approve --demo-home ~/.bugclone/bench --no-baseline
uv run python -m bugclone_bench.shards merge shard-* --out merged --label full-local \
  --baseline benchmarks/results/baseline.json
uv run python -m bugclone_bench.raw_metrics merged/full-local.json --out merged/raw
```

`raw_metrics` writes the anonymised per-case metrics (JSON and CSV) that are published with a
round: host paths, hostnames, user names, tokens, server ids and copied failure output are removed.
What is kept, dropped and scrubbed, and how a round is sharded and merged, is described in
[METHODOLOGY.md](METHODOLOGY.md).

## Metrics and gates

Rates use measured items only (not `BLOCKED`); `ERROR` and `TIMEOUT` count as attempts without an
answer. Every rate carries a 95% Wilson interval.

* Reproduction: reproduction rate, verified rate, verdict accuracy, false VERIFIED (must be 0),
  flaky detection, signature match, fresh replay rate, fix verification, synthetic share,
  reduction ratio, minimal-size accuracy, canary leakage, time to verdict and to VERIFIED
  (p50/p95), setup time, candidates and oracle runs per case, tokens, model calls and estimated
  cost, approvals; also per category and per app.
* Discovery: recall and precision of verified findings, strict false positives, time to first
  verified finding, actions, coverage, model calls, finding replay; per arm.
* NFR timing: enqueue latency (NFR-03), API read latency (informational), budget overruns
  (NFR-07), engine speedup (NFR-11).

Release gates from Master §14.3, §17, §19.7 and §21.10 are marked `PASS`, `FAIL` or
`NOT_MEASURED`; a gate is never `PASS` without data. The overall status is `PASS` only for a run of
the complete committed suites with every mandatory gate passing.

### Flaky cases

The flaky cases use an oracle whose command fails with probability ½ per run and which declares
`repetitions: 10`. The chance that all ten repetitions fail by luck, so that the case could be
verified, is 2⁻¹⁰ ≈ 0.1%; a false VERIFIED on a flaky case is therefore treated as a product
defect, not as noise.

## Baseline and regressions

`results/baseline.json` holds the metric values of a measured run plus per-metric tolerances
(absolute for rates, relative for times and throughput). Reports list every compared metric and
mark regressions; any regression makes `run` and `micro` exit 1. Update the baseline from a measured,
non-simulated report:

```sh
uv run python -m bugclone_bench baseline --from benchmarks/results/runs/<label>.json --merge --note "why"
```

The committed baseline currently carries micro-benchmark values only (measured on the development
host, engine in container mode); the stack metrics are filled in by the first full stack run.
