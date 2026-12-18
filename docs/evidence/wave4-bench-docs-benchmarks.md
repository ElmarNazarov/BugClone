# Evidence: wave-4 benchmark runner checks and smoke run (FP-29, BD-22, DT-07, FR-25)

| Field | Value |
|---|---|
| Produced by | an automated coding agent (the wave-4 "bench-docs" implementer). This is not a maintainer review or approval. |
| Report date | 2026-12-16; smoke run 09:33:38Z to 09:48:42Z |
| Branch / commit | `wave4/bench-docs`; the smoke run started from commit `886dcbc` (recorded in the report) |
| Host | Windows 11 Pro 10.0.26300, AMD64, 20 logical CPUs, 63.7 GiB; Python 3.12.9 (uv workspace); Docker Desktop server 29.7.2 |
| Images | `bugclone/engine:dev` (`BUGCLONE_ENGINE_IMAGE`), runner and browser-runner `:dev` images built locally from this repository |
| Data | fictional demo applications and synthetic datasets of the repository only |
| State of the other wave-4 branches | not merged into this branch: API, orchestrator, runner and client changes of wave 4 were absent from the measured code |

## 1. What changed before the run

* **BugCloneBench 2.0.0.** The invoice oracle (`benchmarks/suites/bugclone-bench/oracles/invoice-total.yaml`)
  now mirrors `examples/demo-api/oracle.yaml`: the total-matches-lines check, which no observation of
  the oracle could resolve, was removed, and `reference_failure.failed_check_ids` names only the
  declared checks (`total-ok`, `no-overflow-marker`). In wave 3 the bugged invoice case ended
  `INCONCLUSIVE` because of the unresolvable check. Changing a locked case's oracle needs a new
  suite version (Master §14.2), recorded as a major version; the suite changelog and `benchmarks/README.md` record it, and the
  1.0.0 reports stay unchanged.
* **Runner (stack backend).** Reads the contracts 0.11 fields when the server fills them
  (`AnalysisOut.status`, `InvariantOut.approval_id`, `FindingOut.reproduction_run_id`,
  `CampaignOut.llm_calls`) and keeps the tested fallbacks otherwise; pages `GET /runs/{id}/events`
  with `limit=1000` until the first baseline event; uses the SDK's `list_project_approvals`.
* **DT-07.** The ambiguous DiscoveryBench scenarios keep `NEEDS_ORACLE_REVIEW` as their expectation
  (Master §21.9, DT-07); a test asserts that no ambiguous scenario expects `VERIFIED_DEFECT`.

## 2. Runner tests

| Command | Result |
|---|---|
| `BUGCLONE_ENGINE_IMAGE=bugclone/engine:dev uv run python -m pytest benchmarks/runner -q -p no:cacheprovider -rs` (Docker included) | 158 passed, 0 failed, 0 skipped (59.4 s) |
| `uv run python -m bugclone_bench list --suite bugclone-bench --suite discovery-bench ...` | bugclone-bench v2.0.0: 86 cases (53 positive, 33 negative, 37 holdout); discovery-bench v1.0.0: 47 scenarios (22 positive, 25 negative, 19 holdout) |

## 3. Smoke run

Command (from the repository root):

```sh
BUGCLONE_ENGINE_IMAGE=bugclone/engine:dev uv run python -m bugclone_bench run --in-process \
  --suite bugclone-bench --suite discovery-bench \
  --case order-overshipment--base --case order-overshipment-fixed--synthetic \
  --case invoice-null-discount--base --case invoice-fixed--synthetic \
  --case order-overshipment--boundary-values-s1 --case order-clean--s1 --case order-ai-proposed-rule--s1 \
  --approve --approve-build-egress --case-timeout 2400 --campaign-timeout 1800 --concurrency 2 \
  --demo-home <short scratch directory> --label 2026-12-16-wave4-smoke
```

Report: [`benchmarks/results/2026-12-16-wave4-smoke.json`](../../benchmarks/results/2026-12-16-wave4-smoke.json)
and [`.md`](../../benchmarks/results/2026-12-16-wave4-smoke.md), with [dates aligned to Git](../../benchmarks/results/README.md#report-dates).
Exit code 1 (overall `FAIL`): a partial selection can never pass, and two gates failed (below).

### BugCloneBench (4 of 86 cases)

| Case | Label | Verdict | Expected | Fresh replays | Rows (reference -> minimal) | Time (s) |
|---|---|---|---|---|---|---|
| `order-overshipment--base` | positive | VERIFIED_REPRODUCTION | VERIFIED_REPRODUCTION | 3/3 | 1054 -> 5 | 108.5 |
| `order-overshipment-fixed--synthetic` | negative | NO_REPRODUCTION | NO_REPRODUCTION or INCONCLUSIVE | - | - | 45.8 |
| `invoice-null-discount--base` | positive | VERIFIED_REPRODUCTION | VERIFIED_REPRODUCTION | 3/3 | 1081 -> 3 | 583.5 |
| `invoice-fixed--synthetic` | negative | NO_REPRODUCTION | NO_REPRODUCTION or INCONCLUSIVE | - | - | 478.3 |

* Verified reproduction rate 2/2 (95% CI 34.2%-100%), false VERIFIED 0/2, verdict accuracy 4/4,
  fresh replay 2/2, fix verification 2/2, median reduction ratio 0.996.
* The bugged invoice case, `INCONCLUSIVE` or timed out in the wave-3 runs, now ends
  `VERIFIED_REPRODUCTION` with the corrected oracle.
* Gate `core.synthetic_share` **failed**: 0 of the 2 verified data-dependent cases used a synthetic
  dataset (both were verified on the reduced reference dataset).
* Setup until baseline: median 190.7 s, max 460.7 s (the demo-api npm build); time to verdict p95
  567.7 s. Enqueue within 2 s: 4/4. No run exceeded its budget. No model was configured (0 model
  calls, 0 tokens).
* Not measured in this subset: canary leakage, infrastructure classification, flaky cases,
  insufficient-information cases, the holdout, the engine micro-benchmark.

### DiscoveryBench (3 of 47 scenarios)

| Scenario | Label | Campaign | Findings | Result |
|---|---|---|---|---|
| `order-overshipment--boundary-values-s1` | positive | COMPLETED (78 actions, 10 episodes, 103.3 s) | 1 `CANDIDATE` on `order-shipped-lte-ordered-v1` matching the planted defect, 2 `EXPECTED_BEHAVIOR` | planted defect found but not confirmed: recall 0/1 |
| `order-clean--s1` | clean | COMPLETED | no strict finding | 0 strict false positives |
| `order-ai-proposed-rule--s1` | ambiguous | FAILED: `VALIDATION_FAILED: the campaign names invariants that are neither declared nor approved` | - | `ERROR` (no answer) |

* Gate `discovery.recall` **failed** (0/1): the reproduction handoff of the candidate did not end
  `VERIFIED_DEFECT`. This is the wave-3 product finding 5 (handoff plans give the negative-control
  generator no trigger it can invert); the orchestrator fix is wave-4 orchestrator work that was not
  merged into the measured code.
* Strict false positives: 0 over the 2 measured negative scenarios (clean and ambiguous).
* The ambiguous scenario is still refused at validation instead of running with its findings held at
  `NEEDS_ORACLE_REVIEW` (DT-07, wave-3 product finding 6). The runner scores the refusal as `ERROR`,
  not as a pass.
* `model_calls` is `null`: the measured API predates `CampaignOut.llm_calls` and the campaigns'
  coverage summaries carry no counter, so the runner reports "not counted" rather than 0.

## 4. What this evidence does not show

* It is a smoke subset (7 items), chosen to exercise the changed oracle and the runner changes; it
  says nothing about the locked suites as a whole. The full locked suites run after the wave-4 merge.
* No other wave-4 branch was merged, so the contracts 0.11 fields were not filled by the server; the
  runner used its fallbacks in this run. The new reads are covered by the runner's unit tests.
* One host, one seed (20261), cold cache state not controlled.
