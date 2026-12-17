---
feature: 002-projects-access-audit
generated_by: scripts/spec/analyze.py
inputs_sha256: 253d7aa1ee72784bc574a8ef5d3202919721b5b7bd6eda7b3c056b8d7f99e940
result: consistent
---

# Analyze: Projects, roles, cases, sources, interface parity and audit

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
| ACCESS-01 Project, membership and role model with permission checks | in_progress | in_progress | FR-01, T-01, T-21, T-22, T-25 | G-07 |
| ACCESS-02 Case and source registration endpoints | in_progress | in_progress | FR-02, FR-07, T-20, T-29 | T-03 |
| ACCESS-03 Audit log, retention classes and deletion receipts | done | done | FR-43, T-25 | - |
| ACCESS-04 Tokens, expiry, revocation, TLS and OIDC | done | done | FR-47, NFR-25, T-01, T-21, T-25 | - |
| ACCESS-05 Interface parity across CLI, SDK, REST and Web | in_progress | in_progress | FR-40, T-01, T-20 | G-06, T-26 (2 traced, none passing) |
| ACCESS-06 Metadata read latency benchmark | done | done | NFR-02 | - |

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
