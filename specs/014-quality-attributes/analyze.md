---
feature: 014-quality-attributes
generated_by: scripts/spec/analyze.py
inputs_sha256: 9ce464772da05d75764c048fbe1b72e16c4eae17664a657c12c2db4f599747dc
result: consistent
---

# Analyze: Non-functional quality attributes and measurements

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
| NFRQ-01 Reference host profile and capacity checks | done | done | NFR-01, NFR-09 | - |
| NFRQ-02 Latency and throughput benchmarks | in_progress | in_progress | NFR-02, NFR-03, NFR-04 | NFR-05 |
| NFRQ-03 Limits and budgets verification | done | done | NFR-06, NFR-07, NFR-08, NFR-10, NFR-14, T-02, T-22, T-27 | - |
| NFRQ-04 Engine performance comparison | done | done | NFR-11 | - |
| NFRQ-05 Reliability drills | done | done | NFR-12, NFR-13, NFR-15, NFR-16, NFR-17, NFR-19, T-19, T-20, T-22, T-28 | - |
| NFRQ-06 Integrity and compatibility | done | done | NFR-18, NFR-20, NFR-21, NFR-22, T-11, T-12, T-14, T-24, T-29 | - |
| NFRQ-07 Security and privacy proofs | done | done | NFR-23, NFR-24, NFR-25, NFR-26, T-01, T-06, T-10, T-25 | - |
| NFRQ-08 Accessibility, localisation, demo data and licensing | in_progress | in_progress | NFR-28, NFR-29 | NFR-27 (11 traced, none passing), NFR-30, T-26 (2 traced, none passing) |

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
