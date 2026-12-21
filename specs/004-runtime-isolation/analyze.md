---
feature: 004-runtime-isolation
generated_by: scripts/spec/analyze.py
inputs_sha256: a07900f1c80f0355e712e6464d0101209e9d8c89661f512aaf620ae677b4d99c
result: consistent
---

# Analyze: App runtime, launch policy and sandbox isolation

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
| RUNTIME-01 AppSpec derivation and approval preview | in_progress | in_progress | FR-10, T-05, T-31 | G-02 |
| RUNTIME-02 Compose policy compiler | done | done | FR-11, T-05, T-31 | - |
| RUNTIME-03 Isolated networks, storage and phase separation | in_progress | in_progress | FR-12, FR-13, NFR-23, T-06, T-31 | T-22 |
| RUNTIME-04 Startup monitor and healthchecks | done | done | FR-14, T-11 | - |
| RUNTIME-05 HTTP mocks for external dependencies | in_progress | in_progress | T-06 | FR-15 |
| RUNTIME-06 Limits, cancellation, cleanup and reaper | in_progress | in_progress | FR-16, NFR-06, NFR-13 | G-07, T-21, T-22, T-25 |
| RUNTIME-07 Ready snapshot pinning | in_progress | in_progress | FR-17, T-16, T-24 | T-17, T-32 |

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
