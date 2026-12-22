---
feature: 026-benchmark-final-release
generated_by: scripts/spec/analyze.py
inputs_sha256: 0f31e961bafbc363314f2921018acdd16d7830ab527624ada609540147b76b27
result: consistent
---

# Analyze: Full benchmark, compatibility freeze and final release

Automated cross-artifact consistency check (Master §20.3 analyze step) of `spec.md`, `plan.md`,
`tasks.md` and `specs/traceability.yaml`, produced by `scripts/spec/analyze.py`. It is a script
output, not a maintainer review. It was produced after implementation had started, so it does
not show that the analyze step preceded production code (SDD-03).

Test results used: `apps/web:web-vitest.xml` (2026-12-21T19:16:44.019Z: 186 tests, 186 passed, 0 failed, 0 errors, 0 skipped); `sdd-junit-2026-12-21.xml` (2026-12-21T15:14:34.739624+04:00: 3135 tests, 3132 passed, 0 failed, 0 errors, 3 skipped); `ga03-junit.xml` (2026-12-21T23:17:04.166114+04:00: 441 tests, 441 passed, 0 failed, 0 errors, 0 skipped); recorded in docs/evidence/fp29-bugclone-bench-2026-12-22.md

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
| GA-01 Portable multi-runtime capsule acceptance | done | done | FP-28, FT-24 | - |
| GA-02 Locked benchmark and methodology | done | done | FP-29, FT-25 | - |
| GA-03 Final release and independent installs | in_progress | in_progress | G-08, T-30, FT-27 | FP-30 |
| GA-04 Accessibility, localisation and governance evidence | done | done | FP-31, FP-32, FT-23, FT-26 | - |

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
