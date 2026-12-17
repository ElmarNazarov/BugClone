# Automated agent review, wave 4: spec-driven workflow (SDD-03, SDD-10)

**Report committed** 2026-12-17

> **Automated agent review, pending maintainer acceptance.** An automated agent (the wave-4
> "bench-docs" implementer) re-ran the review of [evidence-review-sdd.md](evidence-review-sdd.md)
> after adding the analyze step and deriving task states from a test run. It is not the
> independent review SDD-10 asks for and accepts nothing.

| Field | Value |
|---|---|
| Requirements | Master §20.6: SDD-03, SDD-10 (SDD-05, SDD-06, SDD-09, SDD-12 restated from the scan) |
| Reviewed tree | branch `wave4/bench-docs` at `7ff5929`, 641 commits in `git log` (613 counted by the scan, which skips merges) |
| Executed by | automated agent; not a maintainer review |
| Host | Windows 11 Pro 10.0.26300, Python 3.12.9 (uv workspace), Docker Desktop server 29.7.2 |
| Commands | see section 1 |

## 1. What was run

| # | Command | Result |
|---|---|---|
| 1 | `BUGCLONE_ENGINE_IMAGE=bugclone/engine:dev uv run python -m pytest -q -p no:cacheprovider -m "not docker and not e2e and not slow and not integration" --junitxml <scratch>/junit.xml` (09:42:12Z-09:50:04Z, tree at `beb46f9` plus the uncommitted `scripts/spec/analyze.py`) | 2840 collected: 2835 passed, 2 failed, 3 skipped, 147 deselected |
| 2 | the 2 failed tests again, alone | 2 passed |
| 3 | `uv run python scripts/spec/analyze.py --results <scratch>/junit.xml --save-results docs/evidence/data/wave4-test-results-2026-12-17.json --results-ref docs/evidence/wave4-bench-docs-sdd-review.md --update-tasks --write` | 26 analyze records, 0 errors, 0 other findings |
| 4 | `uv run python scripts/spec/analyze.py --check`; `uv run python scripts/spec/validate.py`; `uv run python scripts/spec/check_traceability.py` | OK; OK (one warning: the Master revision is not approved); OK with 0 warnings |
| 5 | `uv run python scripts/spec/review_scan.py --only workflow --json` | counts in section 3 |

The two failures of run 1:

* `tests/contract/test_dev_scripts.py::test_repository_documentation_passes` failed on a link to this
  branch's benchmark evidence document, which was written after the run had started; it passed once
  the file existed (run 2).
* `workers/orchestrator/tests/test_durability.py::test_queue_overload_is_bounded_by_slots_and_project_caps_and_drains_cleanly`
  failed once with `bugclone.app.yaml references paths missing from the snapshot` while a benchmark
  run used Docker on the same host; it passed alone (run 2). It is recorded here as a failure of
  run 1, not as a pass; no task depends on it alone.

The passing tests of run 1 are kept in
[data/wave4-test-results-2026-12-17.json](data/wave4-test-results-2026-12-17.json) (test keys
only, no output and no host name), so the task states can be re-derived with
`analyze.py --results docs/evidence/data/wave4-test-results-2026-12-17.json`.

## 2. How task states were derived

`scripts/spec/analyze.py` (new, with contract tests in `tests/contract/test_spec_tooling.py`):

* a task is `done` only when **every** requirement and acceptance ID it lists has a test that
  **passed in run 1** inside the task's files or the test directory of their package, or a recorded
  evidence item with result `pass` in `specs/requirements.yaml`; an `- **Evidence:**` line names a
  passing test or the evidence and points at the feature's `analyze.md`;
* `in_progress` when a file of the task exists but some ID lacks such a test; the evidence line names
  the IDs without one;
* `planned` when no file of the task exists;
* Docker, end-to-end, slow and integration tests were not part of run 1, and Rust and TypeScript test
  results were not given, so IDs proven only by such tests keep their task `in_progress`;
* a feature is `implemented` when all its tasks are `done`, `in_progress` when any has started; no
  feature was set to `verified` or `accepted`.

Task file lists that named paths which never existed (`tests/integration/`, `tests/security/`,
`tests/reliability/`, `apps/api/src/bugclone_api/auth/`, `.../audit/`) now name the real locations.
The plans' `Test selectors (traceability)` lines now equal the selectors of `specs/traceability.yaml`,
whose never-created selectors were removed (commit `494350c`).

## 3. Results

| ID | Finding | Result |
|---|---|---|
| SDD-03 | All 26 features have `spec.md`, `plan.md`, `tasks.md` and now an `analyze.md` (automated cross-artifact check: 0 errors, 0 warnings). Tasks: 121, of which 61 `done`, 59 `in_progress`, 1 `planned` (before: 5, 6, 110). Features: 4 `implemented`, 22 `in_progress` (before: 25 `specified`, 1 `in_progress`). Plan checklists: 52 items checked, 104 unchecked — unchanged: the two items per plan that a script can decide (task coverage, acceptance mapping) hold and now carry their reference; the other four (contracts first, tests first, security notes reviewed, docs and evidence updated) need a recorded review and stay unchecked. All analyze records and task states were produced **after** production implementation. | **fail** — the artifacts are now consistent and the states follow evidence, but the lifecycle steps were not completed before implementation, and this review cannot change that |
| SDD-10 | Task states follow passing tests, not file presence (section 2). No independent code/spec review or convergence report exists; this document and the analyze records are automated outputs. | **partial** — "not done by file presence" is met; the independent review and convergence report are missing |
| SDD-05 | 312 `feat`/`fix`/`perf`/`refactor` commits touch source files; 115 of them change tests in the same commit; 104 separate `test` commits. Test-first order is not demonstrable from history. | **partial** (unchanged) |
| SDD-06 | `AGENTS.md` states all 6 rules the scan checks. | **pass** (unchanged) |
| SDD-09 | The Master changed in one commit (`31304a9`), revision `2.2-draft`, `approved: false`; 21 decision and gap ids (DEC-014, the benchmark suites layout, added in wave 4 for maintainer confirmation), 14 ADRs. | **partial** (unchanged) |
| SDD-12 | 74 `fix` commits touch source files, 30 of them change tests in the same commit. | **partial** |

## 4. Proposed follow-ups (for the maintainer)

1. Commission the independent review and convergence report of SDD-10, with the analyze records and
   this folder as input.
2. Decide the four checklist items per plan that no script can decide, and record the decision next
   to each item.
3. Run the Docker, end-to-end, Rust and TypeScript suites with JUnit output after the wave-4 merge and
   re-run `analyze.py --results ... --update-tasks --write`; tasks whose IDs are proven only by those
   suites can then become `done`.
4. Confirm or revert DEC-014 (benchmark suites layout).
