---
feature: 005-oracle-verification
generated_by: scripts/spec/analyze.py
inputs_sha256: 756b4ca98ee37fa5d9a20883e8d982f0df3ee0152c20616ff8702fa4233bae19
result: consistent
---

# Analyze: Failure oracle, reference reproduction and verification gate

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
| ORACLE-01 Symptom extraction and TestPlan generation | done | done | FR-18, FR-19, T-03, T-04, T-15, T-27 | - |
| ORACLE-02 Commit-bound code references | done | done | FR-20, T-03 | - |
| ORACLE-03 Oracle model and evaluator | done | done | G-03, FR-21, T-11, T-12, T-13 | - |
| ORACLE-04 Reference reproduction | done | done | FR-22, T-13, T-15 | - |
| ORACLE-05 Playwright and command runners | done | done | FR-23, FR-24, T-11, T-15 | - |
| ORACLE-06 Verification gate and verdict lattice | done | done | FR-25, FR-26, NFR-22, T-11, T-12, T-13, T-14, T-18 | - |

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
