---
feature: 004-runtime-isolation
generated_by: scripts/spec/analyze.py
inputs_sha256: 35984165cbef0b6a8008c4b30361b1cf6c7af693ac5efff927ebb34f47492a36
result: consistent
---

# Analyze: App runtime, launch policy and sandbox isolation

Automated cross-artifact consistency check (Master §20.3 analyze step) of `spec.md`, `plan.md`,
`tasks.md` and `specs/traceability.yaml`, produced by `scripts/spec/analyze.py`. It is a script
output, not a maintainer review. It was produced after implementation had started, so it does
not show that the analyze step preceded production code (SDD-03).

Test results used: `junit-disc.xml` (2026-12-21T23:05:51.813118+04:00: 500 tests, 500 passed, 0 failed, 0 errors, 0 skipped); `junit-e2e.xml` (2026-12-21T23:25:19.023760+04:00: 2 tests, 2 passed, 0 failed, 0 errors, 0 skipped); `junit-aio.xml` (2026-12-21T23:39:54.285676+04:00: 3 tests, 3 passed, 0 failed, 0 errors, 0 skipped); `junit-link.xml` (2026-12-22T00:44:56.242817+04:00: 23 tests, 23 passed, 0 failed, 0 errors, 0 skipped); `junit-recall.xml` (2026-12-22T01:32:09.468631+04:00: 344 tests, 342 passed, 0 failed, 0 errors, 2 skipped); `final-unit.xml` (2026-12-22T04:24:58.448757+04:00: 3427 tests, 3404 passed, 0 failed, 0 errors, 23 skipped); `apps/capture-extension:capture-junit-merged.xml` (2026-12-21T19:41:17.273Z: 105 tests, 105 passed, 0 failed, 0 errors, 0 skipped); `apps/web/e2e:web-e2e-junit.xml` (2026-12-21T18:59:43.417Z: 69 tests, 69 passed, 0 failed, 0 errors, 0 skipped); `unit-junit-merged.xml` (2026-12-21T23:41:13.214985+04:00: 3310 tests, 3303 passed, 1 failed, 0 errors, 6 skipped); `docker-junit.xml` (2026-12-21T22:58:39.904458+04:00: 34 tests, 33 passed, 0 failed, 0 errors, 1 skipped); `packages/engine-rs:cargo-test.txt` (no timestamp: 85 tests, 85 passed, 0 failed, 0 errors, 0 skipped); `open-tasks-006-012-junit.xml` (2026-12-21T23:00:28.889405+04:00: 3190 tests, 3183 passed, 1 failed, 0 errors, 6 skipped); `apps/web:web1.xml` (2026-12-21T18:50:05.765Z: 186 tests, 186 passed, 0 failed, 0 errors, 0 skipped); `apps/web/e2e:web-e2e.xml` (2026-12-21T18:47:16.997Z: 69 tests, 69 passed, 0 failed, 0 errors, 0 skipped); `apps/capture-extension:cap1.xml` (2026-12-21T18:52:07.347Z: 105 tests, 105 passed, 0 failed, 0 errors, 0 skipped); `packages/browser-runner:br1.xml` (2026-12-21T18:49:55.759Z: 87 tests, 87 passed, 0 failed, 0 errors, 0 skipped); `bound-unit.xml` (2026-12-21T22:49:03.975353+04:00: 312 tests, 312 passed, 0 failed, 0 errors, 0 skipped); `infra-docker.xml` (2026-12-21T22:49:02.531344+04:00: 19 tests, 19 passed, 0 failed, 0 errors, 0 skipped); `docker-browsers.xml` (2026-12-21T22:45:24.896780+04:00: 10 tests, 10 passed, 0 failed, 0 errors, 0 skipped); `fp06-junit.xml` (2026-12-21T23:18:09.826217+04:00: 274 tests, 274 passed, 0 failed, 0 errors, 0 skipped); `fp06-orchestrator-junit.xml` (2026-12-22T00:01:34.096504+04:00: 463 tests, 428 passed, 0 failed, 4 errors, 31 skipped); `fp06-orchestrator-docker-junit.xml` (2026-12-22T00:08:53.320024+04:00: 12 tests, 11 passed, 1 failed, 0 errors, 0 skipped); `fp06-orchestrator-docker2-junit.xml` (2026-12-22T00:20:15.010812+04:00: 1 tests, 1 passed, 0 failed, 0 errors, 0 skipped); `junit-disc.xml` (2026-12-21T23:05:51.813118+04:00: 500 tests, 500 passed, 0 failed, 0 errors, 0 skipped); `junit-e2e.xml` (2026-12-21T23:25:19.023760+04:00: 2 tests, 2 passed, 0 failed, 0 errors, 0 skipped); `junit-aio.xml` (2026-12-21T23:39:54.285676+04:00: 3 tests, 3 passed, 0 failed, 0 errors, 0 skipped); `junit-link.xml` (2026-12-22T00:44:56.242817+04:00: 23 tests, 23 passed, 0 failed, 0 errors, 0 skipped); `junit-recall.xml` (2026-12-22T01:32:09.468631+04:00: 344 tests, 342 passed, 0 failed, 0 errors, 2 skipped); `apps/web:web-vitest.xml` (2026-12-21T19:16:44.019Z: 186 tests, 186 passed, 0 failed, 0 errors, 0 skipped); `sdd-junit-2026-12-21.xml` (2026-12-21T15:14:34.739624+04:00: 3135 tests, 3132 passed, 0 failed, 0 errors, 3 skipped); `ga03-junit.xml` (2026-12-21T23:17:04.166114+04:00: 441 tests, 441 passed, 0 failed, 0 errors, 0 skipped); `fp06-junit.xml` (2026-12-21T23:18:09.826217+04:00: 274 tests, 274 passed, 0 failed, 0 errors, 0 skipped); `fp06-orchestrator-junit.xml` (2026-12-22T00:01:34.096504+04:00: 463 tests, 428 passed, 0 failed, 4 errors, 31 skipped); `fp06-orchestrator-docker-junit.xml` (2026-12-22T00:08:53.320024+04:00: 12 tests, 11 passed, 1 failed, 0 errors, 0 skipped); `fp06-orchestrator-docker2-junit.xml` (2026-12-22T00:20:15.010812+04:00: 1 tests, 1 passed, 0 failed, 0 errors, 0 skipped); `apps/web:web-vitest.xml` (2026-12-21T19:16:44.019Z: 186 tests, 186 passed, 0 failed, 0 errors, 0 skipped); `sdd-junit-2026-12-21.xml` (2026-12-21T15:14:34.739624+04:00: 3135 tests, 3132 passed, 0 failed, 0 errors, 3 skipped); `ga03-junit.xml` (2026-12-21T23:17:04.166114+04:00: 441 tests, 441 passed, 0 failed, 0 errors, 0 skipped); `apps/capture-extension:capture-junit-merged.xml` (2026-12-21T19:41:17.273Z: 105 tests, 105 passed, 0 failed, 0 errors, 0 skipped); `apps/web/e2e:web-e2e-junit.xml` (2026-12-21T18:59:43.417Z: 69 tests, 69 passed, 0 failed, 0 errors, 0 skipped); `unit-junit-merged.xml` (2026-12-21T23:41:13.214985+04:00: 3310 tests, 3303 passed, 1 failed, 0 errors, 6 skipped); `docker-junit.xml` (2026-12-21T22:58:39.904458+04:00: 34 tests, 33 passed, 0 failed, 0 errors, 1 skipped); `packages/engine-rs:cargo-test.txt` (no timestamp: 85 tests, 85 passed, 0 failed, 0 errors, 0 skipped); `open-tasks-006-012-junit.xml` (2026-12-21T23:00:28.889405+04:00: 3190 tests, 3183 passed, 1 failed, 0 errors, 6 skipped); `apps/web:web1.xml` (2026-12-21T18:50:05.765Z: 186 tests, 186 passed, 0 failed, 0 errors, 0 skipped); `apps/web/e2e:web-e2e.xml` (2026-12-21T18:47:16.997Z: 69 tests, 69 passed, 0 failed, 0 errors, 0 skipped); `apps/capture-extension:cap1.xml` (2026-12-21T18:52:07.347Z: 105 tests, 105 passed, 0 failed, 0 errors, 0 skipped); `packages/browser-runner:br1.xml` (2026-12-21T18:49:55.759Z: 87 tests, 87 passed, 0 failed, 0 errors, 0 skipped); `bound-unit.xml` (2026-12-21T22:49:03.975353+04:00: 312 tests, 312 passed, 0 failed, 0 errors, 0 skipped); `infra-docker.xml` (2026-12-21T22:49:02.531344+04:00: 19 tests, 19 passed, 0 failed, 0 errors, 0 skipped); `docker-browsers.xml` (2026-12-21T22:45:24.896780+04:00: 10 tests, 10 passed, 0 failed, 0 errors, 0 skipped); `sdd-junit-2026-12-21.xml` (2026-12-21T15:14:34.739624+04:00: 3135 tests, 3132 passed, 0 failed, 0 errors, 3 skipped); `e94-8-full-junit.xml` (2026-12-17T13:42:14.273937+04:00: 2840 tests, 2835 passed, 2 failed, 0 errors, 3 skipped); `s17f-unit.xml` (2026-12-22T16:33:32.604450+04:00: 831 tests, 824 passed, 1 failed, 0 errors, 6 skipped); `s17f-setup.xml` (2026-12-22T16:38:26.526576+04:00: 5 tests, 5 passed, 0 failed, 0 errors, 0 skipped); `packages/sdk-typescript:sdk-ts-junit.xml` (2026-12-23T08:10:40.150Z: 38 tests, 38 passed, 0 failed, 0 errors, 0 skipped); `apps/web:web-junit.xml` (2026-12-23T08:10:50.470Z: 19 tests, 19 passed, 0 failed, 0 errors, 0 skipped); `selectors-py-junit.xml` (2026-12-23T12:09:24.364978+04:00: 114 tests, 96 passed, 0 failed, 0 errors, 18 skipped); recorded in docs/evidence/traceability-selectors-2026-12-23.md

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
| RUNTIME-01 AppSpec derivation and approval preview | done | done | G-02, FR-10, T-05, T-31 | - |
| RUNTIME-02 Compose policy compiler | done | done | FR-11, T-05, T-31 | - |
| RUNTIME-03 Isolated networks, storage and phase separation | done | done | FR-12, FR-13, NFR-23, T-06, T-22, T-31 | - |
| RUNTIME-04 Startup monitor and healthchecks | done | done | FR-14, T-11 | - |
| RUNTIME-05 HTTP mocks for external dependencies | done | done | FR-15, T-06 | - |
| RUNTIME-06 Limits, cancellation, cleanup and reaper | done | done | G-07, FR-16, NFR-06, NFR-13, T-21, T-22, T-25 | - |
| RUNTIME-07 Ready snapshot pinning | done | done | FR-17, T-16, T-17, T-24, T-32 | - |
| RUNTIME-08 extra_hosts mapping form checked like the list form | done | done | FR-11, T-05 | - |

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
