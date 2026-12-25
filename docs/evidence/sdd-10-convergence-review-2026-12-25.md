# Automated agent record: convergence report regenerated on main for the maintainer's review (SDD-10), 2026-12-25

**Report committed** 2026-12-25

> **Automated agent record, pending maintainer acceptance.** An automated agent re-ran the unit and
> contract suites on `main` and regenerated the convergence report. Under decision DEC-026 (confirmed
> by the maintainer on 2026-12-24), the independent code/spec review of SDD-10 is the **maintainer's
> review of this convergence report**. That review is done by the project owner, not by a third party.
> **The maintainer's acceptance of this record is that review.** Result: **pass**, on the condition
> that the maintainer accepts this record only after reviewing the report.

| Field | Value |
|---|---|
| Requirement | internal specification §20.6: SDD-10 (independent code/spec review and a convergence report that shows evidence for every claimed function; tasks are not marked done because a file or lines of code exist) |
| Decision | DEC-026 (D2): for 1.0 the independent code/spec review is a maintainer review of the convergence report, recorded honestly as a review by the project owner, not by a third party. A third-party review may be added after 1.0 without blocking it. Confirmed on 2026-12-24 (`specs/decision-confirmations.json`, PR #77) |
| Earlier records | [evidence-review-sdd.md](evidence-review-sdd.md) (fail), [wave4-bench-docs-sdd-review.md](wave4-bench-docs-sdd-review.md), [sdd-10-convergence-review-2026-12-21.md](sdd-10-convergence-review-2026-12-21.md), [sdd-10-convergence-review-2026-12-24.md](sdd-10-convergence-review-2026-12-24.md) (partial: no independent review) |
| Tree | `main` at `af1d2d63` for the test run; PR #77 (`9ffb2926`) changes only `specs/`; this change adds evidence documents and updates `NOTICE`, `THIRD-PARTY-NOTICES.md` and ADR 0014 (no code) |
| Executed by | automated agent; not a maintainer review |
| Host | Windows 11 Pro 10.0.26300, Python 3.12 from the repository `.venv` with `PYTHONPATH` set to the worktree sources |
| Report | [convergence-report-2026-12-25.md](convergence-report-2026-12-25.md) |
| Saved results | [data/sdd-test-results-2026-12-25.json](data/sdd-test-results-2026-12-25.json) (passing test keys of run 1; no output, no host name) |

## Commands

| # | Command | Result |
|---|---|---|
| 1 | `python -m pytest -q -p no:cacheprovider -m "not integration and not docker and not e2e and not slow" --junitxml …` (2026-12-24T23:47:53Z to 23:58:16Z UTC, 2026-12-25 local time) | 3 910 collected: **3 885 passed, 0 failed**, 25 skipped, 203 deselected. Skips: engine binary not built on this host, no symlink privilege, no POSIX permission bits, and one test that needs `internal/` inside the worktree (`test_master_parser_counts_real_master`; its digest check was done by hand in the [workflow review](sdd-workflow-review-2026-12-25.md)) |
| 2 | `python scripts/spec/analyze.py --results <run 1> --save-results docs/evidence/data/sdd-test-results-2026-12-25.json` | saved. With run 1 alone, 22 claims lack proof (the same 22 as on 2026-12-24) because their IDs are proven only by TypeScript, Playwright, Rust or Docker tests |
| 3 | `python scripts/spec/convergence.py --results docs/evidence/data/sdd-test-results-2026-12-25.json --results <13 recorded *results*.json under docs/evidence/data/> --results-ref docs/evidence/sdd-10-convergence-review-2026-12-25.md --out docs/evidence/convergence-report-2026-12-25.md` | **146 claims, 146 supported, 0 unsupported: converged** |
| 4 | `python scripts/spec/analyze.py --check` | OK, 26 records current, 0 errors |
| 5 | `ci` on `main` `af1d2d63`, [51650967250](https://github.com/ElmarNazarov/BugClone/actions/runs/51650967250) | success: Python lint, types and tests; TypeScript packages; Rust engine; Spec guard and contracts |

The 13 recorded result files of command 3 are the top-level `docs/evidence/data/*results*.json`
files, except the superseded unit runs of 2026-12-21 and 2026-12-24 (`sdd-test-results-*`):
`demo-19-8-events-fault-proxy-results-2026-12-23.json`, `discovery-handoff-results-2026-12-21.json`,
`discovery-recall-results-2026-12-22.json`, `final-unit-results-2026-12-22.json`,
`fp-06-composite-results-2026-12-21.json`, `fp-06-orchestrator-barrier-results-2026-12-22.json`,
`fp29-ga-test-results-2026-12-21.json`, `open-tasks-001-005-test-results-2026-12-21.json`,
`open-tasks-006-012-test-results-2026-12-21.json`, `open-tasks-013-022-results-2026-12-21.json`,
`section-17-followup-results-2026-12-22.json`, `traceability-selectors-results-2026-12-23.json`,
`wave4-test-results-2026-12-17.json`.

The 22 claims proven by recorded results, not by this run: tasks ACCESS-05, INTAKE-04, DATA-02,
DATA-04, MCP-01, WEBUI-01, WEBUI-02, WEBUI-03, NFRQ-08, VISUAL-01, VISUAL-02, VISUAL-04, TEAM-02,
GA-04, and the features 002, 003, 006, 009, 013, 014, 017 and 022 that contain them. Their proof comes
from the Vitest, Playwright, cargo and Docker runs recorded between 2026-12-17 and 2026-12-23, listed
with dates in the report header. The TypeScript and Rust suites passed again on `main` in command 5,
which saves no per-test results for the report.

## Result

| Part | Finding |
|---|---|
| (a) independent code/spec review | Under DEC-026, the maintainer's review of the convergence report. It happens when the maintainer accepts this record (the command is in the pull request that adds it). The reviewer is the project owner, not someone independent of the project, and no third-party review exists. Inputs for the review: the [report](convergence-report-2026-12-25.md), `specs/*/analyze.md`, `docs/evidence/` |
| (b) convergence report | exists and converges: all 146 claims (123 tasks recorded done, 23 features implemented, 0 requirements in a claiming state) have a passing test within the task's files or recorded `pass` evidence. The report checks that evidence exists. Whether it is adequate is the reviewer's question |
| (c) not done because a file exists | met: `analyze.py` derives a task as `done` only from passing tests for every listed ID, and `--check` is green |

Related context, not part of SDD-10: GA external validation on a clean runner and on services of the
maintainer's other projects is in [external-validation-2026-12-24.md](external-validation-2026-12-24.md)
(fresh-install [51599438404](https://github.com/ElmarNazarov/BugClone/actions/runs/51599438404) and
external-validation [51599438360](https://github.com/ElmarNazarov/BugClone/actions/runs/51599438360),
success). An automated agent ran it as an external user, on the maintainer's instruction. It is
evidence for FP-30/FT-26.

**SDD-10: pass**, with this stated plainly: the review half of SDD-10 is the maintainer's own review,
under DEC-026, and it takes place in the act of accepting this record. A maintainer who has not
reviewed the convergence report should not accept it.
