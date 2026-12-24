# Automated agent review: spec-driven workflow re-checked on main (SDD-03, SDD-05, SDD-09, SDD-12), 2026-12-24

**Report committed** 2026-12-24

> **Automated agent review, pending maintainer acceptance.** An automated agent replayed the workflow
> guard over the whole history of `main`, re-ran the review scan and the spec checks, and compared the
> results with the Master. It is not the independent review of SDD-10 and accepts nothing.
> Results: **SDD-12 pass**, **SDD-09 partial**, **SDD-05 partial**, **SDD-03 fail**.

| Field | Value |
|---|---|
| Requirements | Master §20.6: SDD-03, SDD-05, SDD-09, SDD-12 |
| Earlier records | [evidence-review-sdd.md](evidence-review-sdd.md) (2026-12-02), [wave4-bench-docs-sdd-review.md](wave4-bench-docs-sdd-review.md) (2026-12-17), [sdd-03-05-12-workflow-review-2026-12-21.md](sdd-03-05-12-workflow-review-2026-12-21.md), [sdd-12-regression-backfill-2026-12-21.md](sdd-12-regression-backfill-2026-12-21.md) (2026-12-21) |
| Reviewed tree | `main` at `ea871a15` for the replay and scans; `0d5ed525` (after PR #71, maintainer decisions) for the decision register, the revision manifest and the release gate |
| Executed by | automated agent; not a maintainer review |
| Host | Windows 11 Pro 10.0.26300, Python 3.12 from the repository `.venv` with `PYTHONPATH` set to the worktree sources (Application Control) |
| Raw data | [data/evidence-refresh-2026-12-24/workflow-guard-units-2026-12-24.json](data/evidence-refresh-2026-12-24/workflow-guard-units-2026-12-24.json) |

## Commands

| # | Command | Result |
|---|---|---|
| 1 | `python scripts/spec/workflow_guard.py --base <root commit d2d19f2> --units --json` | exit 1 (historical violations, below); output in the raw data |
| 2 | `python scripts/spec/review_scan.py --only workflow --json` | 1148 commits; 475 behaviour commits (`feat`/`fix`/`perf`) touch source, 266 of them with a test in the same commit; 150 `fix` commits touch source, 101 with a test in the same commit; Master changed in 1 commit (`c48fbf41`, 2026-09-21) |
| 3 | `python -m pytest -q -p no:cacheprovider -m "not integration and not docker and not e2e and not slow" --junitxml …` (2026-12-24, 12:13–12:28Z) | 3865 passed, 0 failed, 24 skipped (engine binary not built on this host, no symlink privilege, no POSIX permission bits), 203 deselected |
| 4 | `python scripts/spec/analyze.py --check` | OK: 26 analyze records current, 0 errors |
| 5 | `python scripts/spec/check_contract_freeze.py` | 0 unregistered breaking, 0 registered, 0 version bumps, 21 additive changes |
| 6 | `python scripts/spec/validate.py` on `0d5ed525` | OK, no warning (the Master revision is approved) |
| 7 | `grep -c` of checklist items in `specs/*/plan.md` | 52 checked, 104 unchecked |

## Replay of the workflow guard (integration units on the first-parent line of `main`)

| Measure | Value |
|---|---|
| Integration units | 163 (96 merges, 67 direct commits) |
| Units changing production source | 92 |
| Units with a violation | 28: SDD-05 in 28, SDD-12 in 11, SDD-03 in 0 |
| Behaviour commits without a test in the same or an earlier commit of their unit (SDD-05) | 115 |
| `fix` commits without a marked regression test in their unit (SDD-12) | 26 |
| `TDD-Exempt` exemptions | 0 |
| Last unit with a violation | `4d24aff` fix(runner): repeat the fault proxy duplicate check under the sandbox lock (wave 4) |
| Units after it that change source | 32 (`592c843` and PRs #1, #18, #23–#69, #28): **all pass** |

The counts of violating units and commits are the same as on 2026-12-21. Everything merged since the
guard was introduced passes it.

## SDD-12: bug fixes are spec-driven with regression tests — **pass**

* The 26 historical fixes the replay reports are exactly the 26 commits of the
  [backfill record](sdd-12-regression-backfill-2026-12-21.md). Each has a regression test that names
  the fix commit (`regression for <sha>`) and carries requirement IDs of the existing spec. All 26 test
  files are on `main` (`git grep` by commit prefix). The 19 Python tests passed in run 3. The
  TypeScript tests passed in the `ci` run of `main` [51583714904](https://github.com/ElmarNazarov/BugClone/actions/runs/51583714904) (TypeScript packages job).
* All other `fix` commits that touch source have a marked regression test in their own unit, and the
  guard now fails a pull request where one is missing.
* Behaviour-changing fixes need a change request first. The Master has not changed since its baseline
  (1 commit). Each backfilled test is linked to an existing requirement whose expected behaviour the fix
  restored, so no fix changed specified behaviour.
* Result: every bug fix on `main` is linked to the spec through a passing, marked regression test.
  **SDD-12: pass**, with this caveat for the maintainer: for 26 fixes the test was added after the fix,
  red-before was shown by re-introducing the defect, and history was not rewritten.

## SDD-09: change requests follow §20.7 — **partial**

What holds:

* The Master has one commit (the baseline). Revision 2.2-draft was approved by the maintainer on
  2026-12-24 (PR #71, `revision-manifest.json`). No scope, threshold or privacy text of the Master was
  changed by an implementation PR.
* DEC-001 to DEC-022 and ADRs 0001–0015 were confirmed by the maintainer on 2026-12-24 (PR #71).
* Public contracts: `check_contract_freeze.py` reports 0 unregistered breaking changes against the v1
  baseline. The 21 changes since the baseline are additive.

What is missing (both are D2 under §20.7 and have no recorded owner decision in the register):

1. **Security exception.** The time-limited acceptance of three CRITICAL CVEs in `worker` and
   `media-tools` (`security/trivyignore.yaml`, until 2027-01-22) was applied on the owner's chat
   instruction of 2026-12-23 and is not in the decision register. It is now proposed as **DEC-023**
   (pending).
2. **Licence.** `psycopg`/`psycopg-binary` (LGPL-3.0-only) ship in the runner image. ADR 0014 does
   not cover LGPL. An amendment is proposed as **DEC-024** (pending). This change removes `sharp`/libvips
   (LGPL) from the web image, so psycopg is the only remaining case.

**SDD-09: partial**. Both items close when the maintainer decides DEC-023 and DEC-024.

## SDD-05: test-first for behaviour and fixes — **partial**

Of the 475 behaviour commits that touch source (review scan), the per-unit replay finds 115, in 28
historical units, without a test in the same or an earlier commit of their unit. Every unit since the guard was introduced passes,
and the guard fails a pull request that adds behaviour without a test. Git history shows the order, not
a failing first run. **Unchanged: partial.** Rewriting history is not possible. Closing this needs a
maintainer decision under §20.7: either accept the 115 commits as a documented baseline deviation, or
require rework.

## SDD-03: specify/clarify/plan/checklist/tasks/analyze before implementation — **fail**

All 26 features have spec (with clarifications), plan (with checklist), tasks and a current
`analyze.md`. The guard rejects source outside an unblocked task of a feature with a consistent analyze
record, and 0 units violate that rule today. But the features were specified and analysed **after** the
implementation they cover, and 104 plan checklist items still have no recorded review. **Unchanged:
fail.** Closing it needs (a) the maintainer's §20.7 decision on the historical order, as for SDD-05,
and (b) a recorded review of the 104 unchecked checklist items: contracts first, tests first, security
notes, documentation and evidence, four per plan.
