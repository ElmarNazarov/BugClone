# Automated agent review: spec-driven workflow (SDD-03, SDD-05, SDD-06, SDD-09, SDD-10, SDD-12)

**Report committed** 2026-12-01

> **Automated agent review, pending maintainer acceptance.** An automated agent collected the facts
> below from the repository and its git history; it is not the independent review SDD-10 asks for
> and accepts nothing. Results per requirement are in the last column of the summary.

| Field | Value |
|---|---|
| Requirements | Master §20.6: SDD-03, SDD-05, SDD-06, SDD-09, SDD-10, SDD-12 |
| Reviewed tree | `wave3/evidence` at `aa409e1` (base `main` `071ddf8`), 467 non-merge commits, all dated 2026-12-20 in the original scan |
| Executed by | automated agent (wave-3 evidence task); not a maintainer review |
| Commands | `uv run python scripts/spec/review_scan.py --json` (output: [data/review-scan-2026-12-01.json](data/review-scan-2026-12-01.json)); `uv run python scripts/spec/check_traceability.py --json`; `git log`; reading `AGENTS.md`, `.github/pull_request_template.md`, `specs/0*/` |

## Summary

| ID | Requirement (Master §20.6, abridged) | Observation | Result |
|---|---|---|---|
| SDD-03 | specify / clarify / plan / checklist / tasks / analyze before production implementation | All 26 features have `spec.md`, `plan.md`, `tasks.md`; every spec has a *Clarifications* section and every plan a *Checklist* section. No feature has an *analyze* (cross-artifact consistency) record. Plan checklists: 52 items checked, 104 unchecked. Tasks: 121, of which 5 `done`, 6 `in_progress`, 110 `planned`. Feature status: 1 `in_progress`, 25 `specified`. The feature specs were written in 2 commits and not updated since, while 217 `feat` commits implemented code. | **fail** — artifacts exist, but the checklists, task states and missing analyze step do not show the gates were completed before implementation |
| SDD-05 | test-first for behavioural logic and defect fixes | Of 245 `feat`/`fix` commits that change source files, 63 change test files in the same commit; 88 separate `test:` commits exist. 1627 tests carry requirement markers (`check_traceability.py`). Git history cannot show whether a test failed before the implementation. | **partial** — tests exist for most behaviour, test-first order is not demonstrable |
| SDD-06 | AGENTS.md forbids silent requirement changes and fabricated tests, requires reading spec/constitution/plan/tasks, keeps scope, no unauthorised actions | `AGENTS.md` states all six rules checked by the scan (no silent requirement changes; no fabricated tests, results or evidence; read spec, constitution, plan and tasks; change control for scope; no verdict from model output; no simulated success, no weakened security). | **pass** |
| SDD-09 | change requests follow §20.7; no scope/threshold/privacy/contract change without an approved revision/ADR | The Master changed in exactly one commit (`31304a9`, its addition); `revision-manifest.json` names revision `2.2-draft`, `approved: false`. 20 decision/gap ids in `docs/specifications/decisions.md`, 14 ADRs; ADRs and decisions changed in 3 commits. `validate.py` verifies the Master digest. No change to a threshold or scope was found by this review, but it did not diff every contract. | **partial** — no silent Master change; the baseline revision itself is not approved (SDD-01) |
| SDD-10 | independent code/spec review and convergence report with evidence for every claimed function; tasks not marked done by file presence | No review or convergence report exists in the repository apart from the automated documents in `docs/evidence/`. Task states are conservative (110 of 121 still `planned`), so none is marked done by file presence — but none is marked done by evidence either. | **fail** — no independent review or convergence report yet |
| SDD-12 | bugfix/maintenance is spec-driven with a regression test | 51 `fix` commits change source files; 13 of them change tests in the same commit. The PR template asks for requirement IDs, the change-control level and tests. | **partial** — regression tests are not demonstrable for 38 fixes from history alone |

## Notes on method

* "Same commit" counting is a lower bound: work that put its tests in a neighbouring `test:` commit
  counts as "without tests". The list of commits without test changes is in the scan output
  (`behaviour_commits_without_tests`).
* This tree was built by automated agents in parallel waves; commit order across waves does not
  reflect a single developer's workflow.
* The facts are reproducible with the commands above at the stated commit.

## Proposed follow-ups (for the maintainer)

1. Approve or revise the Master revision (SDD-01); SDD-09 cannot be met against an unapproved
   baseline.
2. Bring feature status, plan checklists and task states up to date from evidence (not from file
   presence), and add an *analyze* record per feature (SDD-03, SDD-10).
3. Commission the independent review and convergence report of SDD-10 (a human or a separate
   reviewer with the evidence in this folder as input).
4. For future fixes, keep the regression test in the same commit or PR as the fix, so SDD-05/12
   can be verified from history.
