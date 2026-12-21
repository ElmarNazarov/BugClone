---
feature: 002-projects-access-audit
generated_by: scripts/spec/analyze.py
inputs_sha256: 76351f012e62993a82c29572b794f1bbdb32824c37abcc4bafcf93b013a4da18
result: consistent
---

# Analyze: Projects, roles, cases, sources, interface parity and audit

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
