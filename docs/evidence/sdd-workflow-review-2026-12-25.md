# Automated agent review: spec-driven workflow after the confirmed decisions (SDD-03, SDD-05, SDD-09), 2026-12-25

**Report committed** 2026-12-25

> **Automated agent review, pending maintainer acceptance.** An automated agent replayed the workflow
> guard over the whole first-parent history of `main`, compared the result with the historical
> deviation set that decision DEC-025 accepts, re-ran the contract and spec checks, and compared the
> decision record with §20.7. The maintainer confirmed DEC-023 to DEC-027 on 2026-12-24. This document
> is not the independent review of SDD-10 and accepts nothing.
> Results: **SDD-03 pass**, **SDD-05 pass**, **SDD-09 pass**.

| Field | Value |
|---|---|
| Requirements | internal specification §20.6: SDD-03 (specify/clarify/plan/checklist/tasks/analyze before production implementation; open blockers forbid starting tasks), SDD-05 (test first for behaviour and defect fixes; exceptions only documented throwaway spikes or non-behavioural changes), SDD-09 (change requests follow §20.7; no scope, threshold, privacy or public-contract change in an implementation PR without an approved revision/ADR) |
| Earlier records | [evidence-review-sdd.md](evidence-review-sdd.md), [wave4-bench-docs-sdd-review.md](wave4-bench-docs-sdd-review.md), [sdd-03-05-12-workflow-review-2026-12-21.md](sdd-03-05-12-workflow-review-2026-12-21.md), [sdd-workflow-review-2026-12-24.md](sdd-workflow-review-2026-12-24.md) (SDD-03 fail, SDD-05 partial, SDD-09 partial: each waited for a maintainer decision) |
| Decisions | DEC-025 (historical SDD baseline deviation), DEC-023 (security exception), DEC-024 (LGPL amendment), DEC-027 (risk approval), all D2, confirmed by the maintainer on 2026-12-24: `specs/decision-confirmations.json` (entry of 2026-12-24 naming DEC-001 to DEC-027 and ADRs 0001 to 0015), merged in PR #77 (`9ffb2926`) |
| Tree | replay up to `main` `af1d2d63`; PR #77, merged afterwards as `9ffb2926`, changes only `specs/decision-confirmations.json` and `specs/requirements.yaml` (no production source) |
| Executed by | automated agent; not a maintainer review |
| Host | Windows 11 Pro 10.0.26300, Python 3.12 from the repository `.venv` with `PYTHONPATH` set to the worktree sources (Application Control); internal specification checkout through `BUGCLONE_INTERNAL_DIR` |
| Raw data | [data/evidence-review-2026-12-25/workflow-guard-units-2026-12-25.json](data/evidence-review-2026-12-25/workflow-guard-units-2026-12-25.json); baseline for the comparison: [data/evidence-refresh-2026-12-24/workflow-guard-units-2026-12-24.json](data/evidence-refresh-2026-12-24/workflow-guard-units-2026-12-24.json) (the set named by DEC-025) |

## Commands

| # | Command | Result |
|---|---|---|
| 1 | `python scripts/spec/workflow_guard.py --base d2d19f2f (root commit) --head origin/main --units --json` (2026-12-24T23:48Z UTC) | exit 1 (historical violations only, below) |
| 2 | Comparison of command 1 with the 2026-12-24 raw data, per unit and per violation (unit, rule, commit, file, message) | **identical**: same 28 units, 0 violations added, 0 removed |
| 3 | `grep` of checklist items in `specs/*/plan.md`; `git diff --stat d7adf302 origin/main -- specs/*/plan.md` | 52 checked, 104 unchecked in 26 plans; no plan changed since the tree of the 2026-12-24 review, so these are the same 104 items |
| 4 | `python scripts/spec/analyze.py --check` | OK: 26 analyze records current, 0 errors |
| 5 | `python scripts/spec/check_contract_freeze.py` (and `--json`) | 0 unregistered breaking, 0 registered, 0 version bumps, 22 additive changes |
| 6 | `python scripts/spec/check_contract_drift.py` | OK |
| 7 | SHA-256 of the internal Master (UTF-8, CRLF normalised to LF) compared with `specs/revision-manifest.json` | `ba1494fa…8f2481` = manifest; revision 2.2-draft, `approved: true` by the maintainer on 2026-12-24 |
| 8 | `python scripts/spec/check_traceability.py --release` (before this change) | 6 gaps, all "evidence not accepted": NFR-26, NFR-30, SDD-03, SDD-05, SDD-09, SDD-10 |

## Replay of the workflow guard

| Measure | Value |
|---|---|
| Integration units on the first-parent line | 169 (165 on 2026-12-24, plus PRs #74, #72, #75, #76) |
| Units changing production source | 93 |
| Units with a violation | 28: SDD-05 in 28, SDD-12 in 11, **SDD-03 in 0** |
| Behaviour commits without a test in the same or an earlier commit of their unit (SDD-05) | 115, all in the 28 units |
| `fix` commits without a marked regression test in their unit (SDD-12) | 26 (backfilled; SDD-12 accepted by the maintainer on 2026-12-24) |
| `TDD-Exempt` exemptions | 0 |
| Last unit with a violation | `d8b3064d` fix(runner): repeat the fault proxy duplicate check under the sandbox lock |
| Units after it | 78, of which 33 change production source: **0 violations** |
| Units since the 2026-12-24 review | #74 (evidence, 0 source commits), #72 (external validation, 2 source commits checked), #75 and #76 (images and Compose, 0 source commits): all pass |

**Violations outside the DEC-025 deviation set: 0.** The 115 SDD-05 commits in 28 units are exactly
those that DEC-025 lists, and command 2 shows the same commits and files. The guard runs on every pull
request (`ci` workflow, job "Spec guard and contracts":
`workflow_guard.py --base "$BASE_SHA" --head "$HEAD_SHA"`). It fails a PR when a behaviour commit has
no test in the same or an earlier commit, when production source lies outside a task of a feature
with a consistent analyze record, or when the task is blocked.

## SDD-03: specify/clarify/plan/checklist/tasks/analyze before implementation — **pass**

* All 26 features have `spec.md` (with clarifications), `plan.md` (with checklist), `tasks.md` and a
  current `analyze.md` (command 4).
* The guard rejects production source that no unblocked task of a feature with a consistent
  analyze record owns. 0 of 169 units violate that rule (command 1), and the 33 source-changing
  units after the last historical violation all pass.
* The historical order (features specified and analysed after the code they cover) and the 104
  unchecked plan checklist items are the deviation that DEC-025 accepts, without rework. Command 3
  shows they are the same 104 items as in the 2026-12-24 review, with no plan changed since.
* Under §20.7 an approved, recorded deviation is how a requirement can be met for history that
  cannot be rewritten. DEC-025 names SDD-03 and SDD-05 and states that the guard enforces both for
  every change from 2026-12-24 on, which the replay confirms.

## SDD-05: test first for behaviour and defect fixes — **pass**

* 115 historical behaviour commits in 28 units lack a preceding test. They are exactly the DEC-025
  set (command 2), accepted as a documented deviation, and their behaviour is covered by today's
  tests: the unit and contract suites passed on 2026-12-25 (3 885 passed, 0 failed; see the
  [SDD-10 record](sdd-10-convergence-review-2026-12-25.md)). The regressions they could hide are
  covered by the backfilled regression tests of the accepted SDD-12 record.
* Every later unit that changes production source passes the test-first check, and no
  `TDD-Exempt` exemption was used.
* Limit: git history shows that a test came in the same or an earlier commit. It does not show a
  failing first run ("red before green"). Each PR author records that, and the guard cannot check it.

## SDD-09: change requests follow §20.7 — **pass**

| Check | Result |
|---|---|
| Master | unchanged since its baseline (command 7: digest equals the approved manifest); revision 2.2-draft approved by the maintainer on 2026-12-24 |
| Decisions and ADRs | all 27 decisions (DEC-001 to DEC-027) and all 15 ADRs (0001 to 0015, the complete `docs/adr/` set) confirmed by the maintainer (`specs/decision-confirmations.json`, entry of 2026-12-24) |
| D2 items open on 2026-12-24 | the CVE security exception (now DEC-023) and the LGPL licence (now DEC-024): both confirmed. The Temporal 1.29 to 1.31 minor skip of PR #76 is part of the confirmed DEC-027 |
| Public contracts | 0 unregistered breaking changes against the v1 baseline (command 5). The 22 changes are additive, which ADR 0013 allows within a major version: 21 as on 2026-12-24, plus the CLI parameter `source add --upload` (PR #72). Generated schemas match the models (command 6) |
| Implementation PRs since the last review | #72 (CLI `--upload`, export hint, docs), #75 (image bumps), #76 (Temporal 1.31.7): no scope, threshold or privacy text changed (Master unchanged). The security-relevant changes are covered by DEC-023/DEC-027 |

One observation, not a gap: the rows of DEC-023 to DEC-027 in the internal register
(`docs/specifications/decisions.md`) still contain the words "pending maintainer confirmation". Its
change log and the public `specs/decision-confirmations.json` record the confirmation of 2026-12-24,
and rows of earlier confirmed decisions keep their proposal wording in the same way (for example
DEC-015: "a maintainer confirms or reverts it").

## Not done

* `tests/contract/test_spec_tooling.py::test_master_parser_counts_real_master` skipped in the
  unit run because the test removes `BUGCLONE_INTERNAL_DIR` and the worktree has no `internal/`
  directory. Command 7 checks the same digest by hand.
