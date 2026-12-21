# Automated agent review: workflow guard and history replay (SDD-03, SDD-05, SDD-12)

**Report committed** 2026-12-21

> **Automated agent review, pending maintainer acceptance.** An automated agent added a pull-request
> workflow guard, replayed it over the git history and collected the facts below. It is not the
> independent review SDD-10 asks for and accepts nothing. Results per requirement are in section 4.

| Field | Value |
|---|---|
| Requirements | Master §20.6: SDD-03, SDD-05, SDD-12 |
| Earlier records | [evidence-review-sdd.md](evidence-review-sdd.md) (2026-12-01), [wave4-bench-docs-sdd-review.md](wave4-bench-docs-sdd-review.md) (2026-12-17) |
| Reviewed tree | branch `fix/sdd-gaps` at `6084eef` (base `main` `2779338`) plus the task-state and analyze refresh committed with this report |
| Executed by | automated agent; not a maintainer review |
| Host | Windows 11 Pro 10.0.26300, Python 3.12.9 (uv workspace) |

## 1. Why the earlier records were fail / partial

| ID | Earlier result | Reason given |
|---|---|---|
| SDD-03 | fail (2026-12-01, 2026-12-17) | the specify/clarify/plan/checklist/tasks/analyze artifacts were written after the code; 104 of 156 plan checklist items unchecked; nothing stops a change outside a specified feature |
| SDD-05 | partial (2026-12-01) | about a quarter to a third of behaviour commits carry tests in the same commit; test-first order not demonstrable; nothing enforces it |
| SDD-12 | partial (2026-12-01) | 13 of 51 fix commits carry tests in the same commit; nothing enforces a regression test |

The common agent-side gap was that no control existed: the rules were stated in `AGENTS.md`,
the Constitution and the PR template, but no check failed a pull request that broke them, and the
history could only be counted commit by commit, not per pull request.

## 2. What was changed

| Change | Where |
|---|---|
| Workflow guard: per pull request, a `feat`/`fix`/`perf` commit that changes production source must have a test change in the same or an earlier commit of the PR (SDD-05); a `fix` must have a changed test with a requirement marker, or a `Regression-Test: <path>` trailer naming an existing marked test (SDD-12); every changed source file must be named by the `Files:` of an unblocked task of a feature that is not blocked and has a consistent `analyze.md` (SDD-03). A `TDD-Exempt: <reason>` trailer documents an allowed exception and is listed, never hidden. `--units` replays the rule over history. | [scripts/spec/workflow_guard.py](../../scripts/spec/workflow_guard.py), tests in [tests/contract/test_workflow_guard.py](../../tests/contract/test_workflow_guard.py) (16 tests) |
| CI: the guard runs in the `spec` job of `ci.yml` on every pull request (`--base` = PR base SHA, `--head` = PR head SHA, full history fetched) | [.github/workflows/ci.yml](../../.github/workflows/ci.yml) |
| `just spec-workflow`, PR template checkbox, tooling README | [justfile](../../justfile), [.github/pull_request_template.md](../../.github/pull_request_template.md), [scripts/spec/README.md](../../scripts/spec/README.md) |
| Feature spec first: scope, scenarios S5/S6, clarification and tasks GOV-08/GOV-09 in 001 (committed before the code in this branch) | [specs/001-sdd-governance/](../../specs/001-sdd-governance/spec.md) |
| GOV-03 named a placeholder path (`specs/NNN-*/`) and was therefore derived `planned` although all 26 feature specs exist; it now names `specs/` and is `in_progress` (no passing test inside `specs/` proves SDD-03/SDD-12) | [specs/001-sdd-governance/tasks.md](../../specs/001-sdd-governance/tasks.md) |
| Test selectors: 47 trace entries gained the directories where their marked tests live; `check_traceability.py` warnings "test(s) outside declared test_selectors" went from 47 to 0; the plans' selector lines and analyze records follow | [specs/traceability.yaml](../../specs/traceability.yaml) |

## 3. What was run

| # | Command | Result |
|---|---|---|
| 1 | `uv run python -m pytest tests/contract/test_workflow_guard.py tests/contract/test_convergence.py -q` | 21 passed |
| 2 | `uv run python -m pytest -q -p no:cacheprovider -m "not docker and not e2e and not slow and not integration" --junitxml <scratch>/sdd-junit-2026-12-21.xml` (2026-12-21 11:14:34Z-11:22:49Z, tree `6084eef`) | 3135 collected: 3132 passed, 0 failed, 3 skipped (symbolic links not permitted on this host), 167 deselected |
| 3 | `uv run python scripts/spec/workflow_guard.py --base <root commit> --units --json` (output: [data/workflow-guard-units-2026-12-21.json](data/workflow-guard-units-2026-12-21.json)) | counts in section 4 |
| 4 | `uv run python scripts/spec/workflow_guard.py --base 2779338` (this branch) | OK: 0 commits change production source |
| 5 | `uv run python scripts/spec/review_scan.py --only workflow --json` | 790 commits; 384 `feat`/`fix` commits touch source, 182 with tests in the same commit; 98 `fix` commits touch source, 51 with tests in the same commit |
| 6 | `uv run python scripts/spec/analyze.py --results docs/evidence/data/sdd-test-results-2026-12-21.json --update-tasks --write` (task changes kept for 001 and 018 only), then `--check` | 26 analyze records, all `consistent`, 0 errors |
| 7 | `uv run python scripts/spec/validate.py`, `check_traceability.py`, `check_contract_drift.py` | OK (one warning: the Master revision is not approved); 0 warnings; OK |

Docker, end-to-end, slow and integration suites, Rust (`cargo test`) and TypeScript (Vitest,
Playwright) suites were **not** run for this report.

## 4. Results

The replay checks every integration unit on the first-parent line of `main` separately: a merge is
checked as its pull request (`M^1..M^2`), a direct commit on its own. Feature specs are read from the
current tree, so the SDD-03 part of the replay says whether today's specs cover the code, not whether
they existed when the code was written.

| Measure | Value |
|---|---|
| Integration units | 117 (45 merges, 72 direct commits) |
| Units changing production source | 63 (35 merges, 28 direct commits) |
| Units with a violation | 28 (18 merges, 10 direct commits): SDD-05 in 28, SDD-12 in 11, SDD-03 in 0 |
| Behaviour commits (`feat`/`fix`/`perf`) changing source | 387, of which 115 have no test in the same or an earlier commit of their unit |
| `fix` commits changing source | 98, of which 26 have no marked regression test in their unit |
| Last unit with a violation | `4d24aff` fix(runner): repeat the fault proxy duplicate check under the sandbox lock (wave 4) |
| Units after it that change source | 3 (`592c843`, PR #1, PR #18): all pass; GitHub PRs #1-#22 all pass |
| Tracked production source files | 693, each named by a task of a feature; 0 blocked tasks; 26 of 26 features have `analyze.md` with result `consistent` |
| Plan checklists | 52 items checked (automated criteria), 104 unchecked (contracts first, tests first, security notes, docs/evidence: need a recorded review) |

| ID | Finding | Result |
|---|---|---|
| SDD-03 | The control now exists and runs on every pull request: production source can change only inside an unblocked task of a feature with a consistent analyze record. All 26 features have spec (with clarifications), plan (with checklist), tasks and analyze; every tracked source file belongs to a task. But the features were specified and analysed **after** their implementation (spec commits and analyze records postdate the code), and 104 checklist items across the 26 plans still have no recorded review. History cannot be changed by an agent. | **fail** — the lifecycle was not completed before the delivered implementation; future work is now gated |
| SDD-05 | 272 of 387 behaviour commits have their test in the same or an earlier commit of their pull request or as a direct commit; every unit since wave 4 passes; the guard now fails a PR that adds behaviour without a preceding or accompanying test. Order is demonstrable, a failing first run is not: git history does not record test outcomes. | **partial** — enforced from now on; 115 historical commits in 28 units did not follow the order |
| SDD-12 | 72 of 98 `fix` commits have a marked regression test in their unit; the guard now requires one (or a named existing marked test) for every `fix`. | **partial** — enforced from now on; 26 historical fixes in 11 units had no linked regression test |

## 5. What stays for the maintainer

1. Decide how to treat the historical deviations of SDD-03 (and the 115/26 commits of SDD-05/SDD-12):
   a change request under Master §20.7 that accepts them as a documented baseline deviation, or a
   requirement to rework; an agent cannot decide this.
2. Review the four unchecked checklist items of each plan (contracts first, tests first, security
   notes, documentation and evidence) and record the decision next to each item.
3. Accept or reject this evidence (agents never set `accepted: true`).
4. Optional: make the `spec` job of `ci.yml` a required status check on `main` (repository setting).
