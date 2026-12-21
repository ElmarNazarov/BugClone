# Automated agent record: DiscoveryBench hand-off to verification (BD-22)

**Run recorded** 2026-12-21

> **Automated agent record, pending maintainer acceptance.** An automated agent looked for why
> DiscoveryBench findings did not reach `VERIFIED_DEFECT`, fixed the product defects it found (not the
> thresholds, the suite or its ground truth), reran the full suite and let `scripts/spec/analyze.py`
> derive the task states. It accepts nothing and records no maintainer decision.

| Field | Value |
|---|---|
| Scope | BD-22 (DiscoveryBench), BD-17/BD-18 (hand-off, capsule), BD-21 (CI gate), BD-23 (conformance); tasks DSTRAT-05, DVER-02, DVER-04, DVER-05 |
| Earlier record | [wave4-bench-docs-benchmarks.md](wave4-bench-docs-benchmarks.md); full round before the fixes: `benchmark-full` run 50875827446 on `606aeb6` |
| Tree | branch `fix/discovery-handoff`, PR #38; full round on `a482338` (`main` `75aec14` merged in) |
| Executed by | automated agent; not a maintainer review |
| Host | GitHub-hosted Ubuntu 24.04 runners for the full round; Windows 11 Pro 10.0.26300, Python 3.12, Docker Desktop 29.7.2 for the local runs |

## 1. Findings

The starting point was 14 of 47 scenarios run, recall 0. On `main` after PRs #30-#32 the warehouse
hand-off did complete (local diagnostic: a `wh-allocation` campaign handed off its strict candidate,
and the `DISCOVERY_VERIFY` run verified it 3/3 with a passing negative control). Rerunning the suite
showed these product defects:

1. **A verified finding never named its capsule (BD-18).** The verification run packaged a capsule,
   but `sync_finding` did not link it, so `FindingOut.capsule_id` stayed empty. The bench replays a
   verified finding from its capsule, so the replay gate measured 0/24 in run 50875827446. **Fixed:**
   the finding now names the capsule its own verification run produced (same project, not revoked,
   sealed manifest).
2. **Registering one invariant version from concurrent requests answered `409 CONFLICT`.** Two
   scenarios of one application running at the same time (`wh-allocation` beside
   `wh-duplicate-event`) made one of them end `ERROR`. **Fixed:** the insert runs in a savepoint; on the
   unique-key race the stored record is returned (a different content stays `IDEMPOTENCY_CONFLICT`).
3. **API invariants were never handed off.** The oracle of an API invariant declared
   `invariant_violation`, a category its HTTP status checks cannot produce (the signature classifies a
   failed `http_status` check as `http_error`). The triage replay of the very failure the campaign saw
   therefore ended `DIFFERENT_FAILURE` ("kind differs") and the candidate was never handed off: the
   cause of the `api_error` class 0/3. **Fixed:** the reference category is the first oracle-defined
   category every check kind can produce (`contract_violation` for status rules).
4. **A campaign reported `COMPLETED` before the verification run of its hand-off existed.** The case
   and reviewed plan were created during `VERIFYING`, but the `DISCOVERY_VERIFY` run was left to an
   outbox event. A client that saw `COMPLETED` (the bench runner, the CLI gate) read a candidate
   without a reproduction run; in the local round five verification runs stayed `WAITING_APPROVAL`
   because nothing followed them. **Fixed:** the hand-off enqueues the run itself; the outbox event
   stays idempotent.

Not fixed (product work, reported, no threshold or suite change):

5. **The allocation overcommit is not found by the strategies the `wh-allocation` arms run** (0/9).
   It needs two reservations of one order confirmed one after the other. `model_based`,
   `coverage_guided` and `property_based` always bind a path resource to the newest resource the episode
   owns, so the first reservation is never confirmed after the second; only `multi_actor` reaches the
   sequence (two accounts of one role), and the scenarios' actor profiles name one operator. In the
   local replica a 400-action `model_based` campaign confirmed 12 times, always the newest reservation
   or a seeded one. The `wh-both-defects` scenarios (`multi_actor` with `operator-01` and
   `operator-02`) find and verify it.
6. **API-invariant findings fail the negative control** (`invoice-api-error`, 0/3 after fix 3). The
   failure is data-triggered (an invoice line with a NULL discount) and the probe request does not
   depend on the recorded actions, so the sequence negative control ("the recorded sequence without
   its violating step") still fails. The local diagnostic run shows 3/3 matched replays and negative
   control `FAIL`, verdict `CANDIDATE`: the gate refuses correctly. Verifying it needs a dataset
   negative control derived from the invariant's `negative_control_recipe`.
7. **Three infrastructure scenarios end `ERROR`**, as before: `revenue-no-surface` s1/s2 ("the app
   manifest declares no OpenAPI document") and `wh-unavailable-source` ("source rejected:
   VALIDATION_FAILED (HTTP 422)"). The product refuses them correctly; the scorer counts the refusal as
   `ERROR` rather than an answered infra scenario.
8. `order-overshipment--model-based-s1` and `order-overshipment-ui` saw only expected rejections within
   their 25-action budget.

## 2. Changes

| Change | Where |
|---|---|
| Capsule of the verification run linked to a verified finding | `apps/api/src/bugclone_api/services/discovery.py`; test `workers/orchestrator/tests/test_discovery_link.py` (2 tests) |
| Idempotent invariant registration under concurrency | `apps/api/src/bugclone_api/services/discovery.py`; test `apps/api/tests/test_discovery_api.py` |
| API-invariant oracle reference category | `packages/discovery/src/bugclone_discovery/invariants.py`; test `packages/discovery/tests/test_api_invariant_oracle.py` (new) |
| Verification run enqueued in the hand-off | `packages/discovery/src/bugclone_discovery/worker.py`; test `workers/orchestrator/tests/test_discovery_link.py` |
| CI gate policy `--fail-on-severity`, `--known-findings` (BD-21) | `apps/cli/src/bugclone_cli/commands/discovery.py`; tests `apps/cli/tests/test_cli_runs.py` |
| Conformance per discovery profile, positive, negative or unsupported (BD-23, DT-17) | `packages/discovery/tests/test_conformance.py` (new), `benchmarks/runner/tests/test_suites.py` |
| Stack-level capsule replay of a verified finding (Docker) | `workers/orchestrator/tests/test_e2e_discovery_negative_docker.py` |
| Docs and changelog | `docs/discovery.md`, `docs/cli.md`, `CHANGELOG.md` |

Every fix test failed on the unfixed code before the fix was written. No requirement, threshold,
suite, ground truth, trace mapping or `test_selectors` entry was changed.

## 3. What was run

| # | Command | Result |
|---|---|---|
| 1 | `python -m pytest packages/discovery apps/cli mcp/server benchmarks/runner workers/orchestrator/tests/test_discovery_link.py apps/api/tests/test_discovery_api.py --junitxml junit-disc.xml` | 500 passed, 0 skipped, 0 failed |
| 2 | `python -m pytest workers/orchestrator/tests/test_e2e_discovery_negative_docker.py` (Docker, `bugclone/engine:dev`) | 2 passed: verified 3/3 with negative control `PASS`; the finding names its run's capsule, which replays to `VERIFIED_REPRODUCTION` |
| 3 | `python -m pytest packages/discovery/tests/test_api_invariant_oracle.py` | 3 passed (3 failed before fix 3) |
| 4 | `python -m pytest workers/orchestrator/tests/test_discovery_link.py packages/discovery/tests/test_worker.py` | 23 passed (the hand-off test failed before fix 4) |
| 5 | GitHub `benchmark-full` run 50886368329 on `a482338` (12 reproduction + 8 discovery shards) | report [2026-12-21-discovery-bench-full](../../benchmarks/results/2026-12-21-discovery-bench-full.md) |
| 6 | `python -m bugclone_bench run --in-process --suite discovery-bench --case invoice-api-error--functional-fuzz-s1 --approve --approve-build-egress` | report [2026-12-21-discovery-bench-invoice-diag](../../benchmarks/results/2026-12-21-discovery-bench-invoice-diag.md): hand-off and verification run completed, verdict `CANDIDATE` (negative control `FAIL`) |
| 7 | `python scripts/spec/analyze.py --results <runs 1-4> --save-results docs/evidence/data/discovery-handoff-results-2026-12-21.json` | passing test keys kept in [data/discovery-handoff-results-2026-12-21.json](data/discovery-handoff-results-2026-12-21.json) |
| 8 | `python scripts/spec/analyze.py` with the saved results of this and the earlier records, `--results-ref docs/evidence/discovery-handoff-2026-12-21.md --update-tasks --write` | task states below; only the records of features 024 and 025 are committed |
| 9 | `ruff check`, `ruff format --check`, `scripts/spec/validate.py`, `scripts/spec/check_traceability.py`, `scripts/spec/workflow_guard.py --base origin/main` | all OK (pre-existing traceability warnings only) |

A local full round (in-process, three scenarios at a time) was started twice and stopped: the
shared Docker host ran about one campaign every five minutes, and the first attempt still ran the
code before fix 4. The GitHub round (run 5) replaces it; no local full-round numbers are reported.

## 4. DiscoveryBench, full round

| Metric | Before (run 50875827446, `606aeb6`) | After (run 50886368329, `a482338`) | Gate |
|---|---|---|---|
| Scenarios run | 47 of 47 (44 completed, 3 `ERROR`) | 47 of 47 (44 completed, 3 `ERROR`) | |
| Verified recall | 10/24 = 41.7 % | 10/24 = 41.7 % | >= 60 %: FAIL |
| Recall, holdout | 5/10 | 5/10 | |
| Precision (verified findings matching a planted defect) | 15/24 | 15/24 | |
| Strict false positives | 0 over 25 negative scenarios | 0 over 25 | == 0: PASS |
| Capsule replay of verified findings | 0/24 | **24/24** | >= 95 %: FAIL -> **PASS** |
| Candidate to confirmation | 24/27 | 24/27 | |
| Recall by class | api_error 0/3, data_invariant 3/5, retry_idempotency 5/5, state_transition 2/11 | same | |
| Longest campaign | 155 s | 160 s | <= 30 min: PASS |

The recall did not move: the nine `wh-allocation` arms (finding 5) and the three `invoice-api-error`
arms (finding 6) are 12 of the 14 missed defects; the other two are finding 8. The nine "unmatched
verified" findings are the strictly verified `shipped-lte-order-v1` violations in the
`wh-allocation` builds, which are not that scenario's planted defect; they are not counted as false
positives. The BugCloneBench half of the merged report (VRR 0/53) is unchanged from run 50875827446
and outside this change.

## 5. Result per task

| Task | State | How the missing ID is proven now |
|---|---|---|
| DSTRAT-05 | done | BD-23: `packages/discovery/tests/test_conformance.py` (API, DB and event profiles find their defect and stay silent on the fixed build; UI, device and fault profiles are refused as unsupported) |
| DVER-02 | done | BD-18: `test_a_verified_finding_carries_the_capsule_of_its_verification_run` and the Docker capsule replay (run 2) |
| DVER-04 | done | BD-21: `apps/cli/tests/test_cli_runs.py` gate policy tests |
| DVER-05 | done | BD-23, DT-17: conformance tests and `benchmarks/runner/tests/test_suites.py`; BD-22 and DT-18 were already proven |

`done` means only what `analyze.py` checks: every listed ID has a passing test in the task's files.
It is not a maintainer acceptance, and BD-22's release gate (recall >= 60 %) still fails.
