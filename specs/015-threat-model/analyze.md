---
feature: 015-threat-model
generated_by: scripts/spec/analyze.py
inputs_sha256: 6278d81e1d6ecab1cab3d78f9f4790d2006321abc2c2d67896b75a57dc42c4d6
result: consistent
---

# Analyze: Threat model mitigations and security negative tests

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
| THREAT-01 Prompt-injection and tool policy | done | done | T-04, T-05, T-11, T-13, T-14, TH-01, TH-16, TH-17 | - |
| THREAT-02 Build and runtime isolation threats | done | done | T-05, T-06, T-22, T-25, T-27, T-31, TH-02, TH-03, TH-08, TH-09, TH-14 | - |
| THREAT-03 Exfiltration and secret leakage | done | done | T-06, T-10, TH-04, TH-05, TH-13 | - |
| THREAT-04 Malformed input and tampering | done | done | T-02, T-16, T-24, TH-06, TH-12 | - |
| THREAT-05 Isolation, approvals and remote MCP | done | done | T-01, T-21, T-23, T-29, TH-07, TH-11, TH-15 | - |
| THREAT-06 Supply chain controls | done | done | TH-10 | - |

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
