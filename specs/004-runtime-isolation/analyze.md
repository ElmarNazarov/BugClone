---
feature: 004-runtime-isolation
generated_by: scripts/spec/analyze.py
inputs_sha256: 2138bcf2cd47e021b7b0d224d4338ba5e0d5507fcf728ee6e8613f7a5ab2786e
result: consistent
---

# Analyze: App runtime, launch policy and sandbox isolation

Automated cross-artifact consistency check (Master §20.2 analyze step) of `spec.md`, `plan.md`,
`tasks.md` and `specs/traceability.yaml`, produced by `scripts/spec/analyze.py`. It is a script
output, not a maintainer review. It was produced after implementation had started, so it does
not show that the analyze step preceded production code (SDD-03).

Test results used: `e94-8-full-junit.xml` (2026-12-17T13:42:14.273937+04:00: 2840 tests, 2835 passed, 2 failed, 0 errors, 3 skipped); recorded in docs/evidence/wave4-bench-docs-sdd-review.md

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
| [x] | Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) | automated: every declared ID has a task |
| [x] | Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) | automated: every acceptance ID has a trace entry |
| [ ] | Contracts changed first and `just spec-contract-check` is green. | no automated criterion: needs a recorded review (left as written) |
| [ ] | Tests written before behavioural code and marked with `@pytest.mark.req`. | no automated criterion: needs a recorded review (left as written) |
| [ ] | Security notes reviewed against docs/security-model.md. | no automated criterion: needs a recorded review (left as written) |
| [ ] | Documentation and CHANGELOG updated; evidence recorded for non-test methods. | no automated criterion: needs a recorded review (left as written) |

## Findings

None.
