---
feature: 014-quality-attributes
generated_by: scripts/spec/analyze.py
inputs_sha256: 0174ce62e681b624947d3dee0a79306c186ec96224b20a2fdba98ad087187f3e
result: consistent
---

# Analyze: Non-functional quality attributes and measurements

Automated cross-artifact consistency check (Master §20.3 analyze step) of `spec.md`, `plan.md`,
`tasks.md` and `specs/traceability.yaml`, produced by `scripts/spec/analyze.py`. It is a script
output, not a maintainer review. It was produced after implementation had started, so it does
not show that the analyze step preceded production code (SDD-03).

Test results used: `sdd-junit-2026-12-21.xml` (2026-12-21T15:14:34.739624+04:00: 3135 tests, 3132 passed, 0 failed, 0 errors, 3 skipped); `apps/web:web1.xml` (2026-12-21T18:50:05.765Z: 186 tests, 186 passed, 0 failed, 0 errors, 0 skipped); `apps/web/e2e:web-e2e.xml` (2026-12-21T18:47:16.997Z: 69 tests, 69 passed, 0 failed, 0 errors, 0 skipped); `apps/capture-extension:cap1.xml` (2026-12-21T18:52:07.347Z: 105 tests, 105 passed, 0 failed, 0 errors, 0 skipped); `packages/browser-runner:br1.xml` (2026-12-21T18:49:55.759Z: 87 tests, 87 passed, 0 failed, 0 errors, 0 skipped); `bound-unit.xml` (2026-12-21T22:49:03.975353+04:00: 312 tests, 312 passed, 0 failed, 0 errors, 0 skipped); `infra-docker.xml` (2026-12-21T22:49:02.531344+04:00: 19 tests, 19 passed, 0 failed, 0 errors, 0 skipped); `docker-browsers.xml` (2026-12-21T22:45:24.896780+04:00: 10 tests, 10 passed, 0 failed, 0 errors, 0 skipped); recorded in docs/evidence/open-tasks-013-022-2026-12-21.md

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
| NFRQ-02 Latency and throughput benchmarks | done | done | NFR-02, NFR-03, NFR-04, NFR-05 | - |
| NFRQ-03 Limits and budgets verification | done | done | NFR-06, NFR-07, NFR-08, NFR-10, NFR-14, T-02, T-22, T-27 | - |
| NFRQ-04 Engine performance comparison | done | done | NFR-11 | - |
| NFRQ-05 Reliability drills | done | done | NFR-12, NFR-13, NFR-15, NFR-16, NFR-17, NFR-19, T-19, T-20, T-22, T-28 | - |
| NFRQ-06 Integrity and compatibility | done | done | NFR-18, NFR-20, NFR-21, NFR-22, T-11, T-12, T-14, T-24, T-29 | - |
| NFRQ-07 Security and privacy proofs | done | done | NFR-23, NFR-24, NFR-25, NFR-26, T-01, T-06, T-10, T-25 | - |
| NFRQ-08 Accessibility, localisation, demo data and licensing | done | done | NFR-27, NFR-28, NFR-29, NFR-30, T-26 | - |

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
