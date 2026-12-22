# Automated agent record: BugCloneBench reproduction gates (FP-29)

**Run recorded** 2026-12-22

> **Automated agent record, pending maintainer acceptance.** An automated agent looked for why
> BugCloneBench cases did not reach `VERIFIED_REPRODUCTION` and why `core.synthetic_share` failed. It
> fixed the product defects it found. It did not change the thresholds, the suite, the oracles or the
> ground truth. It reran the full suite on GitHub-hosted runners and let `scripts/spec/analyze.py`
> derive the task states of feature 026. It accepts nothing and records no maintainer decision.

| Field | Value |
|---|---|
| Scope | FP-29 / FT-25 (BugCloneBench), FR-21/FR-25 (oracle, verification gate), FR-30/FR-34 (synthesis); tasks GA-03, GA-04 |
| Earlier records | [evidence-benchmarks.md](evidence-benchmarks.md) (2026-12-02: 22 of 86 cases, verified reproduction 4/11, `core.synthetic_share` FAIL); [discovery-recall-2026-12-22.md](discovery-recall-2026-12-22.md) |
| Tree | branch `fix/bugclone-bench-fp29` at `117a638` (`main` `a7948af` merged in) |
| Full round | workflow `benchmark-full` run 50925848670 on `6001819`. That commit is `117a638` plus a push trigger on the temporary branch `verify/bench-fp29-2`, which is not part of the change and was deleted afterwards |
| Report | [benchmarks/results/2026-12-22-bugclone-bench-full.md](../../benchmarks/results/2026-12-22-bugclone-bench-full.md) (`.json`), the workflow's merged artifact, unchanged |
| Executed by | automated agent; not a maintainer review |
| Host | GitHub-hosted Ubuntu 24.04 runners for the full rounds. Local diagnostics ran on Windows 11 Pro 10.0.26300 with Python 3.12, Docker Desktop 29.7.2 and the engine image built locally from the repository |

## 1. Before and after

| Gate (Master) | Threshold | 2026-12-02 local, 22/86 cases | run 50875827446 (`main` `606aeb6`) | run 50903972980 (`main` + PR #41) | run 50918347561 (this branch at `85631a9`) | **run 50925848670 (this branch at `117a638`)** |
|---|---|---|---|---|---|---|
| `core.vrr` (§14.3) | >= 0.70 | 4/11 | 0/53 | 0.792 (42/53) | 0.906 (48/53) | **0.906 (48/53)** |
| `full.vrr_holdout` (§19.7) | >= 0.70 | not measured | 0/23 | 0.739 (17/23) | 0.913 (21/23) | **0.913 (21/23)** |
| `core.synthetic_share` (§14.3) | >= 0.60 | FAIL | not measured (nothing verified) | 0.357 (15/42) | 0.771 (37/48) | **0.771 (37/48)** |
| `core.false_verified` (§14.3, §17) | == 0 | 0 | 0/33 | 0/33 | 0/33 | **0/33** |
| `core.reduction` (§14.3) | >= 0.80 | - | 0 | 0.995 | 0.996 | **0.996** |
| `core.fresh_replay` | >= 0.95 | - | - | 41/41 | 48/48 | **48/48** |
| `core.fix_verification` | >= 1 | - | - | 4/4 | 4/4 | **4/4** |
| `full.reproduction_p95` | <= 900 s | - | - | 310.8 s | 78.8 s | **78.0 s** |
| Cases ending `ERROR` | - | - | - | 13 | 4 | **3** (all three are curated infrastructure cases graded correct) |

In run 50925848670 every measured gate of both suites is PASS. The report's overall status is
`INCOMPLETE`, not PASS, because `nfr.engine` (NFR-11) is not measured by this workflow. Two
measurements in this table come from earlier runs, not from this branch. Run 50918347561 ran this
branch before PR #41 was merged, and its `discovery.recall` FAIL (10/24) belongs to that missing
change. Run 50903972980 is `main` with PR #41 and without these fixes.

## 2. Root causes and fixes (product)

Each fix has a regression test that was red before the fix (`@pytest.mark.req` IDs in the tests).

| # | Case class affected | Root cause | Fix (commit) |
|---|---|---|---|
| 1 | every positive case on hosted runners (0/53) | The shards built `bugclone/engine:dev`, but the in-process worker looked only for a host engine binary. With no engine, no dataset was synthesized or reduced, and every positive case ended `CANDIDATE`. | `BUGCLONE_ENGINE_IMAGE` for the shard workers (`e2b51d6`; PR #41 made the same change, and one version was kept in the merge) |
| 2 | `core.synthetic_share` | When the manifest reference matched at baseline, synthesis was skipped, so synthetic-only cases were verified on reduced reference rows. The generator also invented its own keys (order 1) while the oracle names its rows (order 1042), so a generated trigger was never exercised. | Synthesis runs after a reference match. Generated rows are re-keyed to the rows the oracle names, and the engine re-checks every predicate (`4b8f805`, `70e2d4a`) |
| 3 | false VERIFIED risk found locally (5 decoys) | Re-keying could make synthesis manufacture a trigger that the reference did not show. | Synthesis only replaces a reference that reproduced (`6222388`) |
| 4 | revenue (`demo-data-only`) synthetic cases | The witness `count(child) > n` needs n+1 child rows, and the solver did not add them. | The plan asks the generator for that many child rows (`65d7a95`) |
| 5 | revenue synthetic cases | The "violated before the triggering action" guard ran checks that read the actions' own outputs, so every synthesized dataset was rejected. | The guard keeps only checks that do not read the actions (`c305406`) |
| 6 | concurrent cases of one app (`ERROR`) | Uploads of the same content at the same time answered `409`. The bench also created the project and sources of one app twice. | Savepoint and refetch in `ingest_upload` (`19d0762`); per-app locks in the bench backend (`92bc204`) |
| 7 | `*-flaky-coinflip` (run `FAILED`) | An identical synthesized dataset was evaluated again. In a second path, the negative-control dataset was one the reduction had already accepted. Each time the coin-flip oracle answered differently, and recording a not-accepted outcome for an accepted candidate was refused. | A dataset already tried is not evaluated again (`6508044`). The earlier record of a negative-control dataset is kept, and the control still decides (`8928be6`) |
| 8 | `--scale-N` variants (`ERROR`, p95) | The in-process worker ran one job at a time while the runner drove several cases. Queued cases hit their timeouts. | The worker runs with the runner's case concurrency (`df0a85f`) |
| 9 | capsule of a blocked run | A capsule was built for a run whose inputs gate was `BLOCKED`. | The capsule is marked `BLOCKED` (`a6d38ed`) |
| 10 | real reference data | A fallback mutation could copy approved real rows into "synthetic" candidates. | Only targeted candidates are tried on real reference data (`a01a71e`) |
| 11 | diagnosis of `run ended FAILED` | The reason was only in the worker log of a temporary home, which was deleted. | Each shard runs in the job's home and uploads its `logs/` directory, not the home itself, which holds the token file (`117a638`) |

The demo order example also got a precise trigger and a stored-state rule (`af4be92`).

## 3. Cases not verified in run 50925848670 (classification)

| Cases | Verdict | Class | Detail |
|---|---|---|---|
| `warehouse-duplicate-event` `--base`, `--report-terse`, `--seed-13`, `--seed-21`, `--scale-3` (5 positive: 3 core, 2 holdout) | `CANDIDATE` (3/3 matched replays, negative control FAIL) | missing capability / oracle recipe; **not fixed** | The defect comes from the repeated carrier event (an action), not from the data. The oracle declares a generated dataset control ("same data without a dispatched shipment"). On the bugged revision no dataset can pass it: the handler applies a re-sent event to any existing shipment whatever its status, and a missing shipment answers 404. A valid control would be the known-good outcome of the scenario (one event sent; Master §7.6 item 5, §21.7 step 7). The product does not derive that control from an approved oracle. The gate is right to withhold `VERIFIED`. Closing this needs either a maintainer-approved change of the oracle's negative-control recipe or a new capability (a sequence control without the repeated step). Neither was done here. |
| `order-missing-service` | `ERROR` (`POLICY_DENIED`) | expected (curated infrastructure case, graded correct) | |
| `revenue-command-timeout` | `ERROR` (run `FAILED`: "the baseline evaluation hit repeated infrastructure failures") | expected (intentional timeout, graded correct) | |
| `invoice-unavailable-source` | `ERROR` (source rejected, `VALIDATION_FAILED` 422) | expected outcome, but no verdict is graded | The verdict-correct column is not set for a case without a run. This is not counted in any gate. |

Verified cases that are **not synthetic** (11 of 48, counted against `core.synthetic_share`):
- `order-overshipment-ui` `--base` and `--report-screen-words`;
- `warehouse-allocation-overcommit` `--base` and `--report-terse`, and the six `approved_reference_reduction` variants (verified on the reduced approved reference, which is what that mode allows);
- `warehouse-privacy-canary`.

Why synthesis did not reproduce for the synthetic-only ones among them was not investigated. A
possible cause, not checked: the warehouse trigger is a `sum(allocations.quantity) > order_quantity`
aggregate, and fix 4 covers counted children only.

## 4. What was not done

- `nfr.engine` was not run, and the Rust engine was not rebuilt with new solver features. Fix 4 works
  at the plan level.
- The `warehouse-duplicate-event` class stays `CANDIDATE` (section 3).
- FP-30 (final release and independent installs) has no passing test. GA-03 stays `in_progress`.

## 5. Task states (feature 026)

`scripts/spec/analyze.py --results docs/evidence/data/fp29-ga-test-results-2026-12-21.json
--results-ref docs/evidence/fp29-bugclone-bench-2026-12-22.md --update-tasks --write` derived the
states. The results file merges three runs:
- `sdd-junit-2026-12-21.xml`: 3135 tests, 3132 passed, 3 skipped;
- `ga03-junit.xml`: 441 passed (tests/contract dev scripts and infrastructure, tests/e2e stack tooling, apps/cli, benchmarks/runner, adapters demo-repo setup);
- the `apps/web` Vitest JUnit: 186 passed.

Changes to the other features' files from the same run were not kept.

- GA-03: the Files line now lists the contract and e2e tests that exercise `scripts/dev/`, so G-08,
  T-30 and FT-27 have passing tests in the task's files. FP-30 has none, so the task stays `in_progress`.
- GA-04: FP-31 and FT-26 have passing Vitest tests in `apps/web/`, and the task is derived `done`.

Checks run on the branch: `ruff`; `scripts/spec/validate.py` OK (Master is still a draft);
`check_traceability.py` OK (warnings only); `workflow_guard.py`; `analyze.py --check` OK. Test
suites without Docker: `workers/orchestrator`, `benchmarks/runner` and `tests/contract/test_bench_workflow.py`
passed. The 3 engine-gated tests were skipped without `BUGCLONE_ENGINE_IMAGE` and passed with it.
