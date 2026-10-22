# Benchmark

BugClone is measured on curated, fictional applications with known ground truth, never on real
customer data or third-party websites. There are two suites: **BugCloneBench** for reproduction
(Master §14.2–14.3) and **BugCloneDiscoveryBench** for autonomous discovery (§21.10). Scoring code
is public; a locked holdout split is used only for release evaluation.

## Running

```sh
just benchmark                       # uv run bugclone-bench run
uv run bugclone-bench run --help     # suite, case filter, seeds, output directory
```

The runner needs Docker and the BugClone images (`uv run python scripts/dev/build_images.py`).
Results are written as JSON and Markdown per case and as an aggregate report, including the tool
version, model provider and model (or `mock`), hardware description and cache state. Cold setup
time is reported separately from run time.

## BugCloneBench (reproduction)

Each case under `benchmarks/cases/<id>/` contains a bugged and a known-good revision (or patches),
the Docker setup, fictional fixtures, the expected oracle, public evidence, the labelled failure
signature, a negative control and the dataset licence.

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

## Rules

* Results are reported as measured. If a target is missed, the release does not claim it; defects
  and scope notes are recorded and the locked benchmark is rerun on a new version.
* Cases are never removed from the denominator after the fact. Changing the suite requires a new
  suite version, a changelog entry and keeping the old results.
* Prompts and heuristics are not tuned on the locked holdout. Doing so requires announcing a new
  suite version.
* The numbers describe the curated suites and supported profiles only. They are not a guarantee
  about real-world bugs.
