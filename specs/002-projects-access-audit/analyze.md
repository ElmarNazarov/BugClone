---
feature: 002-projects-access-audit
generated_by: scripts/spec/analyze.py
inputs_sha256: 383e5e750fb30937cd112d76dcf6b4c654d041a7c892ce1f2f1e074d93793768
result: consistent
---

# Analyze: Projects, roles, cases, sources, interface parity and audit

Automated cross-artifact consistency check (Master §20.3 analyze step) of `spec.md`, `plan.md`,
`tasks.md` and `specs/traceability.yaml`, produced by `scripts/spec/analyze.py`. It is a script
output, not a maintainer review. It was produced after implementation had started, so it does
not show that the analyze step preceded production code (SDD-03).

Test results used: `final-unit.xml` (2026-12-22T04:24:58.448757+04:00: 3427 tests, 3404 passed, 0 failed, 0 errors, 23 skipped); `apps/capture-extension:capture-junit-merged.xml` (2026-12-21T19:41:17.273Z: 105 tests, 105 passed, 0 failed, 0 errors, 0 skipped); `apps/web/e2e:web-e2e-junit.xml` (2026-12-21T18:59:43.417Z: 69 tests, 69 passed, 0 failed, 0 errors, 0 skipped); `unit-junit-merged.xml` (2026-12-21T23:41:13.214985+04:00: 3310 tests, 3303 passed, 1 failed, 0 errors, 6 skipped); `docker-junit.xml` (2026-12-21T22:58:39.904458+04:00: 34 tests, 33 passed, 0 failed, 0 errors, 1 skipped); `packages/engine-rs:cargo-test.txt` (no timestamp: 85 tests, 85 passed, 0 failed, 0 errors, 0 skipped); `open-tasks-006-012-junit.xml` (2026-12-21T23:00:28.889405+04:00: 3190 tests, 3183 passed, 1 failed, 0 errors, 6 skipped); `apps/web:web1.xml` (2026-12-21T18:50:05.765Z: 186 tests, 186 passed, 0 failed, 0 errors, 0 skipped); `apps/web/e2e:web-e2e.xml` (2026-12-21T18:47:16.997Z: 69 tests, 69 passed, 0 failed, 0 errors, 0 skipped); `apps/capture-extension:cap1.xml` (2026-12-21T18:52:07.347Z: 105 tests, 105 passed, 0 failed, 0 errors, 0 skipped); `packages/browser-runner:br1.xml` (2026-12-21T18:49:55.759Z: 87 tests, 87 passed, 0 failed, 0 errors, 0 skipped); `bound-unit.xml` (2026-12-21T22:49:03.975353+04:00: 312 tests, 312 passed, 0 failed, 0 errors, 0 skipped); `infra-docker.xml` (2026-12-21T22:49:02.531344+04:00: 19 tests, 19 passed, 0 failed, 0 errors, 0 skipped); `docker-browsers.xml` (2026-12-21T22:45:24.896780+04:00: 10 tests, 10 passed, 0 failed, 0 errors, 0 skipped); `fp06-junit.xml` (2026-12-21T23:18:09.826217+04:00: 274 tests, 274 passed, 0 failed, 0 errors, 0 skipped); `fp06-orchestrator-junit.xml` (2026-12-22T00:01:34.096504+04:00: 463 tests, 428 passed, 0 failed, 4 errors, 31 skipped); `fp06-orchestrator-docker-junit.xml` (2026-12-22T00:08:53.320024+04:00: 12 tests, 11 passed, 1 failed, 0 errors, 0 skipped); `fp06-orchestrator-docker2-junit.xml` (2026-12-22T00:20:15.010812+04:00: 1 tests, 1 passed, 0 failed, 0 errors, 0 skipped); `junit-disc.xml` (2026-12-21T23:05:51.813118+04:00: 500 tests, 500 passed, 0 failed, 0 errors, 0 skipped); `junit-e2e.xml` (2026-12-21T23:25:19.023760+04:00: 2 tests, 2 passed, 0 failed, 0 errors, 0 skipped); `junit-aio.xml` (2026-12-21T23:39:54.285676+04:00: 3 tests, 3 passed, 0 failed, 0 errors, 0 skipped); `junit-link.xml` (2026-12-22T00:44:56.242817+04:00: 23 tests, 23 passed, 0 failed, 0 errors, 0 skipped); `junit-recall.xml` (2026-12-22T01:32:09.468631+04:00: 344 tests, 342 passed, 0 failed, 0 errors, 2 skipped); `apps/web:web-vitest.xml` (2026-12-21T19:16:44.019Z: 186 tests, 186 passed, 0 failed, 0 errors, 0 skipped); `sdd-junit-2026-12-21.xml` (2026-12-21T15:14:34.739624+04:00: 3135 tests, 3132 passed, 0 failed, 0 errors, 3 skipped); `ga03-junit.xml` (2026-12-21T23:17:04.166114+04:00: 441 tests, 441 passed, 0 failed, 0 errors, 0 skipped); `packages/sdk-typescript:sdk-ts-junit.xml` (2026-12-23T08:10:40.150Z: 38 tests, 38 passed, 0 failed, 0 errors, 0 skipped); `apps/web:web-junit.xml` (2026-12-23T08:10:50.470Z: 19 tests, 19 passed, 0 failed, 0 errors, 0 skipped); `selectors-py-junit.xml` (2026-12-23T12:09:24.364978+04:00: 114 tests, 96 passed, 0 failed, 0 errors, 18 skipped); recorded in docs/evidence/traceability-selectors-2026-12-23.md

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
| ACCESS-01 Project, membership and role model with permission checks | done | done | G-07, FR-01, T-01, T-21, T-22, T-25 | - |
| ACCESS-02 Case and source registration endpoints | done | done | FR-02, FR-07, T-03, T-20, T-29 | - |
| ACCESS-03 Audit log, retention classes and deletion receipts | done | done | FR-43, T-25 | - |
| ACCESS-04 Tokens, expiry, revocation, TLS and OIDC | done | done | FR-47, NFR-25, T-01, T-21, T-25 | - |
| ACCESS-05 Interface parity across CLI, SDK, REST and Web | done | done | G-06, FR-40, T-01, T-20, T-26 | - |
| ACCESS-06 Metadata read latency benchmark | done | done | NFR-02 | - |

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
