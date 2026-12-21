# Automated agent record: DiscoveryBench recall (BD-22)

**Run recorded** 2026-12-22

> **Automated agent record, pending maintainer acceptance.** An automated agent looked for why
> DiscoveryBench planted defects were missed, fixed the product and runner defects it found (not the
> thresholds, the suite, its scenarios or its ground truth), reran the full suite on GitHub and let
> `scripts/spec/analyze.py` derive the task states. It accepts nothing and records no maintainer decision.

| Field | Value |
|---|---|
| Scope | BD-22 (DiscoveryBench recall), BD-14 (exploration), BD-17 (negative control), FP-29 (benchmark runner); tasks DSTRAT-06, DVER-06 |
| Earlier record | [discovery-handoff-2026-12-21.md](discovery-handoff-2026-12-21.md): full round `benchmark-full` run 50886368329 on `a482338` |
| Tree | branch `fix/discovery-recall` at `9ab9cb3` (`main` `d086842` merged in); full round on `395d2c6` = that tree plus a push trigger on the temporary branch `verify/discovery-recall` (deleted afterwards, not part of the PR) |
| Executed by | automated agent; not a maintainer review |
| Host | GitHub-hosted Ubuntu 24.04 runners (4 CPUs) for the full round; Windows 11 Pro 10.0.26300, Python 3.12, Docker Desktop 29.7.2 for local runs |

## 1. Findings and fixes

Starting point (run 50886368329): recall 10/24 = 41.7% against the Master threshold of 60%.

1. **`wh-allocation` 0/9: walk strategies never confirmed an earlier reservation after a later one.**
   A path resource was always bound to the newest resource of the episode, so after reserving twice on
   one order only the newest reservation was ever confirmed: the over-commit (two confirmed
   reservations together above the ordered quantity) needs the other order. **Fixed (DSTRAT-06):** a
   transition targets the newest owned resource it was not yet applied to, and every other episode of
   a strategy is sibling-first (a second child of the same parent, sized from the parent, and the same
   transition on the sibling). General rules over the application model; no scenario-specific script.
2. **`order-overshipment` model-based-s1 and `order-overshipment-ui`: an episode ended after two or
   three steps.** A 409 blocked the step in that state although its rotating inputs already pointed at
   the next value, so a partly shipped order was never shipped again. **Fixed:** one retry with the next
   value before the step is blocked in that state.
3. **`invoice-api-error` 0/3: the negative control could never pass for a data-caused finding.** The
   recorded sequence without its violating step re-observes the same failing GET (the stored NULL
   discount causes it), so 3/3 matched replays stayed `CANDIDATE`. **Fixed (DVER-06):** when the
   sequence control still shows every failed check of the reference failure, the dataset negative
   control of the approved trigger decides (`negative_control_recipe`, Master §21.7 step 7). The
   gate is unchanged: without such a dataset, or when it does not pass, the finding stays unverified.
4. **The full round never gave the in-process worker a dataset engine.** `BUGCLONE_ENGINE_IMAGE` was not
   set on the shard step, so every reproduction ran with dataset status `unsupported` (no reduction,
   negative control `NOT_RUN`) and fix 3 could not take effect on GitHub. **Fixed:** the shard step uses
   `bugclone/engine:dev`, which the workflow already builds.
5. **`revenue-no-surface` s1/s2 and `wh-unavailable-source` ended `ERROR` although the product refused
   them correctly.** **Fixed (runner):** a typed refusal (`VALIDATION_FAILED` and the other typed
   4xx refusal codes) is scored as the answer only for an infra scenario whose ground truth expects
   `INFRA_ERROR`; everything else stays `ERROR`, and a refusal never confirms a planted defect.

Each fix has a test that failed before it (run recorded in
[data/discovery-recall-results-2026-12-22.json](data/discovery-recall-results-2026-12-22.json): 342
passed, 2 skipped because the local host has no `bugclone-engine` binary).

## 2. Full round (`benchmark-full` run 50903972980)

Report: [benchmarks/results/2026-12-22-discovery-bench-full.md](../../benchmarks/results/2026-12-22-discovery-bench-full.md)
(JSON beside it), all 47 scenarios and all 86 cases.

| DiscoveryBench | Before (50886368329) | After (50903972980) |
|---|---|---|
| Verified discovery recall (gate >= 60%) | 41.7% (10/24), FAIL | 100.0% (24/24), PASS |
| Strict false positives on 25 negatives | 0 | 0 |
| Candidate-to-confirmation ratio | 88.9% (24/27) | 100.0% (38/38) |
| Verified finding capsule replay | 100.0% (24/24) | 100.0% (38/38) |
| Campaign wall, max | 159.8 s | 166.3 s |

Scenario changes: `wh-allocation` 0/9 -> 9/9, `invoice-api-error` 0/3 -> 3/3,
`order-overshipment--model-based-s1` and `order-overshipment-ui` missed -> confirmed;
`revenue-no-surface` s1/s2 and `wh-unavailable-source` `ERROR` -> `COMPLETED` with the note
"expected refusal". Every DiscoveryBench gate passes.

The same merged report has the BugCloneBench half, which changed because of fix 4 (the reproduction
path now has its dataset engine): VRR 0 -> 0.792 (42/53, PASS), holdout VRR 0 -> 0.739 (PASS), reduction
FAIL -> 0.995 (PASS), fresh replay and fix verification NOT_MEASURED -> PASS, zero false VERIFIED. The
overall status is still **FAIL** because `core.synthetic_share` is now measured: 0.357 (15/42) against
0.60. This is outside the change and is reported as measured.

## 3. Open points

- **Nine BugCloneBench cases now end `ERROR` ("run ended FAILED")** that ended `CANDIDATE` or
  `NO_REPRODUCTION`/`FLAKY` without the engine: the `--scale-N` variants (`order-overshipment` 5/20,
  `invoice-null-discount` 12, `revenue-double-count` 6/15) and the three `*-flaky-coinflip` cases on
  order, invoice and revenue. The workflow artifact does not keep the worker log, so the cause on
  GitHub is not established. A local rerun of `order-flaky-coinflip` also ended FAILED, but with a
  different, host-specific reason (image build failed for service 'api'). This is not settled here.
- `core.synthetic_share` FAIL (FP-29), see above.
- 9 verified findings on positive scenarios match no planted defect (same count as before); they need
  review and do not count as strict false positives under the suite rules.
- The `invoice-api-error--functional-fuzz-s1` local run with the dataset engine
  ([report](../../benchmarks/results/2026-12-22-discovery-bench-invoice-dataset-control.md)) confirmed
  the planted defect before the full round. It ran on base `9e9870b` with the uncommitted fixes, as the
  report's git commit field shows.
