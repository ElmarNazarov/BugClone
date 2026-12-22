# §19.8 demo evidence: patch comparison (one capsule, four candidate fixes)

**Report committed** 2026-12-23

**Who and where.** An automated agent ran the new workflow `.github/workflows/demo-fix-compare.yml`
on GitHub-hosted `ubuntu-24.04` runners. The runs used the temporary branch
`tmp/demo-fix-compare-verify`, which only added a `push` trigger to the workflow; that branch was
deleted afterwards and the trigger is not part of this change. This file restates what ran and what
it printed; it is not a maintainer review or approval. All data, identities and keys are synthetic
(the fictional Demo Order System). Raw comparison files:
[data/demo-19-8-fix-compare-2026-12-23/](data/demo-19-8-fix-compare-2026-12-23/).

Scope: Master §19.8 checklist item "patch comparison", §7.7 (fix verdict), specs/019-source-analysis-fix-lab
scenario S1. Requirement IDs exercised: FP-17, FT-12, FR-26, FR-30, T-18.

## 1. What runs

One command on a fresh runner after `just build-images` and `just up`:

```sh
just demo-fix-compare --yes --work-dir build/fix-compare/work --out-dir build/fix-compare/out
```

1. `scripts/demo/run_demo.py` steps through the product API (SDK): the synthetic
   `demo-order-system` report, the reviewed oracle `examples/demo-order-system/oracle.yaml` (API and
   database checks), the reproduction to `VERIFIED_REPRODUCTION` and the export of its Bug Capsule
   (`EXPORT_CAPSULE` approved by the operator flag `--yes` for exactly the printed scopes).
2. Each candidate of `scripts/demo/fix-candidates/demo-order-system/candidates.json` becomes a commit
   (bugged commit + one patch, fictional identity, fixed dates), is uploaded as a
   `workspace_snapshot` source and is compared with `POST /capsules/{id}/verify-fix`. Each comparison
   is its own `VERIFY_FIX` run: baseline re-check on the bugged revision, the capsule's failing bundle
   3 times on the candidate, the capsule's negative-control dataset on the candidate.
3. Every run report is read with the product CLI (`bugclone report <run> --format json|markdown`).
   Verdict and reasons are the worker's (`bugclone_oracle.explain_fix_verdict`); the script and the
   workflow only compare them with the expectation recorded per candidate.

## 2. Green runs

| Run | Head (temporary branch) | Job time | Result |
|---|---|---|---|
| [51169890021](https://github.com/ElmarNazarov/BugClone/actions/runs/51169890021) | `1e7e414` | 8.5 min | success, 4/4 candidates as expected |
| [51171785190](https://github.com/ElmarNazarov/BugClone/actions/runs/51171785190) | `c2eacd2` | 7.0 min | success, 4/4 candidates as expected |

`c2eacd2` is an empty commit on top of `1e7e414`. The feature branch carries the same tree minus the
temporary trigger. Both runs produced the same candidate commits (reproducible SHAs) and the same
verdicts:

| Candidate | Patch | Commit | Fix verdict (both runs) | Runs on patch | Negative control on patch | Reason reported by the product |
|---|---|---|---|---|---|---|
| `remaining-check` | the demo's known-good fix | `6347c6ec845b` | **VERIFIED_ON_PATCH** | PASS ×3 | PASS | 3 run(s) pass on the patch, the negative control passes and the baseline still fails |
| `symptom-only` | API clamps the shown quantity, shipment still stored | `10f9026e47f5` | **REGRESSION_FOUND** | DIFFERENT_FAILURE ×3 | PASS | 3 run(s) on the patch still fail (DIFFERENT_FAILURE ×3) |
| `breaks-accepted-shipments` | remaining check + closing query with a wrong column | `045f436d1329` | **REGRESSION_FOUND** | PASS ×3 | FAIL | negative control fails on the patch (DIFFERENT_FAILURE) |
| `irrelevant` | rewords the `ORDER_NOT_OPEN` message | `7a8a7968e40d` | **REGRESSION_FOUND** | MATCHED_FAILURE ×3 | PASS | 3 run(s) on the patch still fail (MATCHED_FAILURE ×3) |

Capsules: `01a29f99-0bcb-…` (`sha256:88a87877…`, run 51169890021) and `01a29fa0-56e1-…`
(`sha256:3022bbd4…`, run 51171785190); each run builds its own stack, case and capsule. The workflow
step "Assert the expected fix verdict of every candidate" checked each verdict by candidate id, that
all four runs completed, and that the four comparisons used four distinct runs and sources.

The `symptom-only` candidate passes the API check and fails the database check, so its failure
signature differs from the capsule's (`DIFFERENT_FAILURE`); it is still a failure on the patch.
`breaks-accepted-shipments` is the case "passes the primary oracle, fails a negative check": the
failing bundle passes, but on the negative-control dataset (a valid shipment) the patch answers 500.

## 3. First run: two findings, both fixed or recorded

Run [51167665108](https://github.com/ElmarNazarov/BugClone/actions/runs/51167665108) (head `d418180`)
failed; its comparison is kept in
[data/…/run-51167665108](data/demo-19-8-fix-compare-2026-12-23/run-51167665108/comparison.md).

1. **`breaks-accepted-shipments` was `INCONCLUSIVE`** ("negative control did not pass on the patch",
   control `INFRA_ERROR`: "request 'get_order' (observe) failed: http_error / protocol_error"). The
   demo app's uvicorn closes a kept-alive connection after the 500 of an unhandled exception, and the
   sandbox executor sent the next request on that closed connection. Product fix (test first): the
   executor no longer keeps connections alive between oracle requests
   (`workers/runner-launcher/src/bugclone_runner/sandbox_exec/executor.py`, test
   `test_a_server_error_that_closes_the_connection_does_not_fail_the_next_request`, which reproduced
   the same `http_error` before the fix).
2. **`symptom-only` was `VERIFIED_ON_PATCH`** under the deterministic analysis plan (`plan_source:
   analysis`, the default of `just demo` for this case). That plan's oracle checks only the API
   representation (`inv-shipped-le-ordered`), which the symptom-only patch satisfies. This is the
   product's correct answer for that oracle, not a demo defect: a fix verdict is only as strong as the
   oracle. The demo now reproduces with the reviewed oracle (`--plan approved-oracle`, default of
   `fix_compare.py`), which also checks the database. Recorded in `scripts/demo/README.md`.

A third, cosmetic finding: the report's `kind` is the lowercase enum value `verify_fix`; the demo's
check was corrected.

## 4. Product change: fix verdict reasons in the run report

Before this change `GET /runs/{id}/report` of a `VERIFY_FIX` run showed a generic summary ("Run
finished with status COMPLETED, verdict NOT_EVALUATED.") and an empty verification block; the
reasons existed only in the worker. The run now records the verdict and reasons as the report
`summary` and `verification.reasons`, plus the outcomes on the patch, the matches with the reference
failure and the patch's negative control (no contract change). The CLI (`bugclone report`), the SDK
and the Web UI's verification tab read the same report. Test:
`workers/orchestrator/tests/test_replay.py::test_verify_fix_report_explains_each_fix_verdict`.

## 5. Local checks (Windows 11 host, 2026-12-23)

* `scripts/spec/validate.py`: OK (warning: Master revision not approved, draft baseline).
* `scripts/spec/check_traceability.py`: OK, with the warnings "FP-17: 6 test(s) outside declared
  test_selectors" and "FT-12: 6 test(s) …" (the new tests in `workers/orchestrator/tests`,
  `workers/runner-launcher/tests` and `tests/e2e`). The selectors are left unchanged: changing the
  019 entries of `specs/traceability.yaml` makes `specs/019-source-analysis-fix-lab/analyze.md`
  stale, and re-deriving it needs a full recorded test run (CI run 51173689745 failed on exactly that).
* `scripts/spec/workflow_guard.py --base origin/main`: OK.
* pytest (`-m "not integration and not docker and not e2e and not slow"`):
  `workers/orchestrator/tests` 219 passed, 3 skipped (engine binary not built on this host);
  `workers/runner-launcher/tests` 355 passed; `tests/e2e` 36 passed; `mcp/server/tests` 66 passed;
  `apps/cli/tests` 178 passed.
* ruff check / format and `mypy --strict scripts/demo/fix_compare.py`: clean.

## 6. Limits

* One demo app and one defect class (cumulative invariant over API + database). The candidates are
  hand-written review-only patches; nothing is applied to a working branch or merged.
* The expectations in `candidates.json` are the demo's assertions, not verdicts. A future change in
  the oracle or the dataset engine that changes a verdict fails the workflow instead of being hidden.
* The rendered pytest runtime exported in capsules (`bugclone_oracle/render/_pytest_runtime.py`) still
  uses a keep-alive `httpx.Client`; the connection fix above covers the sandbox executor only.
