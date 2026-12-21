---
feature: 024-discovery-strategies
generated_by: scripts/spec/analyze.py
inputs_sha256: 4ef79d2c5fff7650fdd3edf111266e11202d1c1e5b97073599b5b74d88b7046a
result: consistent
---

# Analyze: Discovery strategies, invariants and coverage

Automated cross-artifact consistency check (Master §20.3 analyze step) of `spec.md`, `plan.md`,
`tasks.md` and `specs/traceability.yaml`, produced by `scripts/spec/analyze.py`. It is a script
output, not a maintainer review. It was produced after implementation had started, so it does
not show that the analyze step preceded production code (SDD-03).

Test results used: `sdd-junit-2026-12-21.xml` (2026-12-21T15:14:34.739624+04:00: 3135 tests, 3132 passed, 0 failed, 0 errors, 3 skipped); `apps/web:web1.xml` (2026-12-21T18:50:05.765Z: 186 tests, 186 passed, 0 failed, 0 errors, 0 skipped); `apps/web/e2e:web-e2e.xml` (2026-12-21T18:47:16.997Z: 69 tests, 69 passed, 0 failed, 0 errors, 0 skipped); `apps/capture-extension:cap1.xml` (2026-12-21T18:52:07.347Z: 105 tests, 105 passed, 0 failed, 0 errors, 0 skipped); `packages/browser-runner:br1.xml` (2026-12-21T18:49:55.759Z: 87 tests, 87 passed, 0 failed, 0 errors, 0 skipped); `bound-unit.xml` (2026-12-21T22:49:03.975353+04:00: 312 tests, 312 passed, 0 failed, 0 errors, 0 skipped); `infra-docker.xml` (2026-12-21T22:49:02.531344+04:00: 19 tests, 19 passed, 0 failed, 0 errors, 0 skipped); `docker-browsers.xml` (2026-12-21T22:45:24.896780+04:00: 10 tests, 10 passed, 0 failed, 0 errors, 0 skipped); `packages/engine-rs:cargo-test.txt` (no timestamp: 85 tests, 85 passed, 0 failed, 0 errors, 0 skipped); `open-tasks-006-012-junit.xml` (2026-12-21T23:00:28.889405+04:00: 3190 tests, 3183 passed, 1 failed, 0 errors, 6 skipped); `fp06-junit.xml` (2026-12-21T23:18:09.826217+04:00: 274 tests, 274 passed, 0 failed, 0 errors, 0 skipped); `junit-disc.xml` (2026-12-21T23:05:51.813118+04:00: 500 tests, 500 passed, 0 failed, 0 errors, 0 skipped); `junit-e2e.xml` (2026-12-21T23:25:19.023760+04:00: 2 tests, 2 passed, 0 failed, 0 errors, 0 skipped); `junit-aio.xml` (2026-12-21T23:39:54.285676+04:00: 3 tests, 3 passed, 0 failed, 0 errors, 0 skipped); `junit-link.xml` (2026-12-22T00:44:56.242817+04:00: 23 tests, 23 passed, 0 failed, 0 errors, 0 skipped); recorded in docs/evidence/discovery-handoff-2026-12-21.md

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
| DSTRAT-01 Property generation and fuzzing | done | done | BD-08, BD-09, DT-03, DT-05 | - |
| DSTRAT-02 Invariant registry | done | done | BD-10, DT-06, DT-07 | - |
| DSTRAT-03 Multi-user, async and differential scenarios | done | done | BD-11, BD-12, BD-13, DT-08, DT-09, DT-10 | - |
| DSTRAT-04 Coverage prioritisation and classification | done | done | BD-14, BD-15, DT-03, DT-11, DT-12, DT-14 | - |
| DSTRAT-05 Cross-profile conformance | done | done | BD-23, DT-17 | - |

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
