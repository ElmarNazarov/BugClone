# Benchmark

BugClone is measured on curated, fictional applications with known ground truth, never on real
customer data or third-party websites. There are two suites: **BugCloneBench** for reproduction
(Master §14.2–14.3) and **BugCloneDiscoveryBench** for autonomous discovery (§21.10). Scoring code
is public; a locked holdout split is used only for release evaluation.

## Layout

Everything lives under [`benchmarks/`](../benchmarks/README.md):

| Path | Content |
|---|---|
| `benchmarks/suites/bugclone-bench/` | `suite.yaml` (86 reproduction cases over the four demo apps), parameterized `oracles/` and public `evidence/` |
| `benchmarks/suites/discovery-bench/` | `suite.yaml` (47 discovery scenarios) and the reviewed `invariants/` |
| `benchmarks/runner/` | the runner package `bugclone-bench` (import `bugclone_bench`): suites, backends, metrics, gates, reports, micro-benchmarks and the NFR measurements |
| `benchmarks/schemas/` | JSON Schemas of the report and the baseline |
| `benchmarks/results/` | committed reports (`<date>-<suite>.json` and `.md`) and `baseline.json`; ad-hoc runs go to the gitignored `results/runs/` |

The demo applications themselves are under [`examples/`](../examples); the runner builds their
git repositories (bugged and fixed revision) under `--demo-home`.

## Running

The entry point is `python -m bugclone_bench` (`just benchmark` and the `bugclone-bench` console
script are equivalent; use the module form where console-script launchers are blocked):

```sh
uv run python -m bugclone_bench list --split holdout                      # what would run
uv run python -m bugclone_bench validate                                  # suites and generated datasets
uv run python -m bugclone_bench run --approve --demo-home ~/.bugclone    # against a running stack
uv run python -m bugclone_bench run --in-process --approve --demo-home ~/.bugclone/bench
uv run python -m bugclone_bench micro                                     # stack-free micro-benchmarks
uv run python -m bugclone_bench nfr api-latency --db both                 # NFR-02
uv run python -m bugclone_bench nfr dataset-scale --engine-image bugclone/engine:dev   # NFR-09
uv run python -m bugclone_bench nfr engine --sizes 10000,100000,1000000  # NFR-11
uv run python -m bugclone_bench run --help                                # every option
```

* `run` drives the product through its public API (a stack from `just up`, or `--in-process`: an
  embedded API on SQLite plus a `python -m bugclone_orchestrator worker` with a private home). It
  needs Docker and the BugClone images (`uv run python scripts/dev/build_images.py`).
* `--approve` lets the runner decide its own launch plans, reference-data use, capsule exports,
  campaigns and invariant reviews, always with the reviewed scope hash; each decision counts as a
  human review turn. `--approve-build-egress` additionally approves `ENABLE_DEPENDENCY_EGRESS` for
  the build phase of the demo images (the runtime sandbox network stays internal).
* `--suite`, `--split`, `--case`, `--app` and `--limit` select a subset; a subset can never make the
  overall status `PASS`.
* The report (JSON validating against `benchmarks/schemas/bench-report.v1.json`, plus Markdown)
  records the tool and suite versions, seed, model provider and model (or `mock`), host facts and
  cache state, every per-case outcome and every gate. Cold setup time is reported separately from
  run time.

The NFR measurements write `bugclone.nfr-report.v1` reports with host facts, raw timings and an
explicit verdict (`PASS`, `FAIL`, `PARTIAL` or `BLOCKED`); a missing tool (for example Docker) is
`BLOCKED`, never a pass. Recorded runs and their interpretation are in
[`docs/evidence/evidence-benchmarks.md`](evidence/evidence-benchmarks.md).

## BugCloneBench (reproduction)

Each case in `benchmarks/suites/bugclone-bench/suite.yaml` names a demo app and its bugged and
known-good revision, the public evidence, the expected oracle and verdict, the labelled failure
signature, bounds on the minimal dataset, the expected fix verdict and the privacy canaries. The
fictional fixtures come from the demo apps' deterministic generators.

The starting set has at least 30 scenarios: at least 20 positive (reproducible) and at least 10
negative or unknown, with a locked, balanced holdout of at least 10. Categories:

| Category | Examples |
|---|---|
| Relational integrity | Composite foreign keys, many-to-many, cycles, orphans, sequences |
| Business invariants | Overshipment, repeated order event, fee aggregation, wrong join cardinality |
| Input edge cases | NULL, Unicode, empty strings, extreme decimals, time-zone date boundaries |
| API failures | Specific 500 signature, schema mismatch, wrong state after a request |
| UI and multimodal | Wrong visible totals, missing button, clipped content, wrong view state |
| Negative controls | Missing browser, wrong login, unavailable target, a different 500, unrelated timeout, misleading screenshot |
| Privacy | Seeded tokens, e-mails, phone numbers and session IDs in payloads, screenshots, logs and URLs |
| Isolation | Archive traversal, disallowed network targets, prohibited runtime settings, runaway processes |
| Flaky | Races that cannot be verified consistently — must stay `FLAKY` or `CANDIDATE` |

### Metrics and release targets

| Metric | Definition | Target |
|---|---|---|
| Verified Reproduction Rate | verified / eligible positive cases (eligible list published in advance) | ≥ 70% on the locked suite |
| False Verified Rate | negative or different-failure cases labelled `VERIFIED_REPRODUCTION` | 0 on the locked suite |
| Fresh Replay Rate | independently replayed verified capsules / attempted | ≥ 95% on supported profiles; 100% for curated demos |
| Synthetic Share | synthetic-only verified capsules among predeclared data-dependent feasible cases | ≥ 60% |
| Reduction Ratio | 1 − retained / reference rows and bytes, per-case median and distribution | ≥ 80% median on cases with a known small trigger set |
| Minimality Coverage | share of allowed single-group removals checked | 100% only for a 1-minimal claim |
| Privacy Canary Leakage | seeded canaries found in external requests and exports | 0 |
| Runtime | mean, p50 and p95 per category | reported, not targeted |
| Infra classification | curated infrastructure failures never `VERIFIED` | all |
| Cost | model calls and tokens per run; price only as a marked estimate | reported |

## BugCloneDiscoveryBench (discovery)

At least 40 campaign scenarios: at least 20 with known discoverable fault classes and at least 20
clean, expected-behaviour, ambiguous, infrastructure or flaky cases, with a stratified locked
holdout of at least 12. Eligible flaw IDs and the observation surface are declared before
evaluation.

| Metric | Target |
|---|---|
| Verified discovery recall on seeded eligible defects | ≥ 60% on the locked positive subset within the fixed budget |
| Strict false positives (`VERIFIED_DEFECT` on clean, expected, ambiguous or infra scenarios) | 0 |
| Time to first verified finding, action count, coverage, cost | reported per scenario |
| Improvement over a deterministic BFS or seeded random baseline | reported; model on/off ablation at equal budget and several fixed seeds |
| Capsule replay rate for verified findings | same as BugCloneBench |

The default campaign budget is 30 minutes, 100 accepted actions, 10 episodes, 2 sessions, 10 model
calls and 256 MiB of storage; comparisons always use identical budgets.

## Methodology, full rounds and raw metrics

The public methodology (case selection, environment, oracle, metrics and thresholds, known limits)
is [`benchmarks/METHODOLOGY.md`](../benchmarks/METHODOLOGY.md). Full rounds of both locked suites run
in the `benchmark-full` GitHub Actions workflow, sharded over hosted runners and merged into one
report; `python -m bugclone_bench.raw_metrics` exports the anonymised raw per-case metrics that are
published with each round (see [the benchmarks README](../benchmarks/README.md#full-rounds-on-github-actions-and-raw-metrics)).

## Rules

* Results are reported as measured. If a target is missed, the release does not claim it; defects
  and scope notes are recorded and the locked benchmark is rerun on a new version.
* Cases are never removed from the denominator after the fact. Changing the suite requires a new
  suite version, a changelog entry and keeping the old results.
* Prompts and heuristics are not tuned on the locked holdout. Doing so requires announcing a new
  suite version.
* The numbers describe the curated suites and supported profiles only. They are not a guarantee
  about real-world bugs.
