---
feature: 001-sdd-governance
generated_by: scripts/spec/analyze.py
inputs_sha256: d1ad6f4a467e38c5742aaeeb7b8363bd3fb2c614eda55e75b88158bcbcbd2856
result: consistent
---

# Analyze: Spec-Driven Development governance and spec guard

Automated cross-artifact consistency check (Master §20.3 analyze step) of `spec.md`, `plan.md`,
`tasks.md` and `specs/traceability.yaml`, produced by `scripts/spec/analyze.py`. It is a script
output, not a maintainer review. It was produced after implementation had started, so it does
not show that the analyze step preceded production code (SDD-03).

Test results used: `apps/capture-extension:capture-junit-merged.xml` (2026-12-21T19:41:17.273Z: 105 tests, 105 passed, 0 failed, 0 errors, 0 skipped); `apps/web/e2e:web-e2e-junit.xml` (2026-12-21T18:59:43.417Z: 69 tests, 69 passed, 0 failed, 0 errors, 0 skipped); `unit-junit-merged.xml` (2026-12-21T23:41:13.214985+04:00: 3310 tests, 3303 passed, 1 failed, 0 errors, 6 skipped); `docker-junit.xml` (2026-12-21T22:58:39.904458+04:00: 34 tests, 33 passed, 0 failed, 0 errors, 1 skipped); recorded in docs/evidence/open-tasks-001-005-2026-12-21.md

## Checks

| Check | Result | Detail |
|---|---|---|
| spec front matter = traceability mapping | ok | consistent |
| declared requirements stated in spec ## Requirements | ok | consistent |
| acceptance groups referenced in the spec body | ok | consistent |
| every declared ID covered by a task | ok | consistent |
| task IDs declared by the spec | ok | consistent |
| task dependencies resolve | ok | consistent |
| task files exist | ok | consistent |
| plan test selectors = traceability selectors | ok | consistent |
| trace selectors exist | ok | consistent |
| checked plan items hold | ok | consistent |
| tasks recorded done have passing evidence | ok | consistent |
| task states match the evidence | ok | consistent |

## Tasks

| Task | Recorded | Evidence says | Proven IDs | IDs without passing evidence |
|---|---|---|---|---|
| GOV-01 Baseline the Master revision and manifest | in_progress | in_progress | - | SDD-01 |
| GOV-02 Generate the requirement index and traceability map | in_progress | in_progress | SDD-02 | SDD-11 |
| GOV-03 Author feature specs, plans and tasks for every feature group | in_progress | in_progress | - | SDD-03, SDD-12 |
| GOV-04 Contract drift check and compatibility policy | done | done | NFR-21, SDD-04 | - |
| GOV-05 Spec guard and traceability scanner | done | done | SDD-05, SDD-08 | - |
| GOV-06 Agent rules, PR template and change control | in_progress | in_progress | SDD-06 | SDD-07, SDD-09 |
| GOV-07 Independent review and convergence report per stage | in_progress | in_progress | - | SDD-10, SDD-11 |
| GOV-08 Workflow guard for pull requests | done | done | SDD-03, SDD-05, SDD-12 | - |
| GOV-09 Convergence report | done | done | SDD-10 | - |

## Plan checklist

| State | Item | How it was checked |
|---|---|---|
| [x] | Every requirement in the spec front matter is covered by at least one task. | automated: every declared ID has a task |
| [x] | Acceptance groups are mapped in `specs/traceability.yaml`. | automated: every acceptance ID has a trace entry |
| [ ] | Contracts changed first and `just spec-contract-check` is green. | no automated criterion: needs a recorded review (left as written) |
| [ ] | Tests written before behavioural code and marked with `@pytest.mark.req`. | no automated criterion: needs a recorded review (left as written) |
| [ ] | Security notes reviewed against docs/security-model.md. | no automated criterion: needs a recorded review (left as written) |
| [ ] | Documentation and CHANGELOG updated; evidence recorded for non-test methods. | no automated criterion: needs a recorded review (left as written) |

## Findings

None.
