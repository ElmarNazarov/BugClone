---
feature: 025-discovery-verification-platform
generated_by: scripts/spec/analyze.py
inputs_sha256: d8473ac6b7434507b97d22e96f98fd0d1445b0e4bd3bf2760ac95ce5bdc2b356
result: consistent
---

# Analyze: Discovery verification, product interfaces and benchmark

Automated cross-artifact consistency check (Master §20.3 analyze step) of `spec.md`, `plan.md`,
`tasks.md` and `specs/traceability.yaml`, produced by `scripts/spec/analyze.py`. It is a script
output, not a maintainer review. It was produced after implementation had started, so it does
not show that the analyze step preceded production code (SDD-03).

Test results used: `sdd-junit-2026-12-21.xml` (2026-12-21T15:14:34.739624+04:00: 3135 tests, 3132 passed, 0 failed, 0 errors, 3 skipped); recorded in docs/evidence/sdd-10-convergence-review-2026-12-21.md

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
| DVER-01 Finding-to-case bridge | done | done | BD-16, BD-17, DT-06, DT-12, DT-13 | - |
| DVER-02 Reduction and capsule for findings | in_progress | in_progress | DT-13 | BD-18 |
| DVER-03 Campaign control and safety | done | done | BD-19, BD-24, DT-02, DT-13, DT-15 | - |
| DVER-04 Interfaces and CI gate | in_progress | in_progress | BD-20, DT-16 | BD-21 |
| DVER-05 Discovery benchmark and conformance | in_progress | in_progress | BD-22, DT-18 | BD-23, DT-17 |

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
