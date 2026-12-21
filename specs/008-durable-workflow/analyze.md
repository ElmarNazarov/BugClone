---
feature: 008-durable-workflow
generated_by: scripts/spec/analyze.py
inputs_sha256: 430122244a0bbc6a1d4354c840f5fe5f59bc94c291e78bbcba780f0d85295dfc
result: consistent
---

# Analyze: Durable reproduce workflow, run lifecycle and recovery

Automated cross-artifact consistency check (Master §20.3 analyze step) of `spec.md`, `plan.md`,
`tasks.md` and `specs/traceability.yaml`, produced by `scripts/spec/analyze.py`. It is a script
output, not a maintainer review. It was produced after implementation had started, so it does
not show that the analyze step preceded production code (SDD-03).

Test results used: `packages/engine-rs:cargo-test.txt` (no timestamp: 85 tests, 85 passed, 0 failed, 0 errors, 0 skipped); `open-tasks-006-012-junit.xml` (2026-12-21T23:00:28.889405+04:00: 3190 tests, 3183 passed, 1 failed, 0 errors, 6 skipped); recorded in docs/evidence/open-tasks-006-012-2026-12-21.md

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
| FLOW-01 Run state machine and activity receipts | done | done | G-07, FR-39, T-19, T-20, T-21, T-22, T-25, T-28, T-29 | - |
| FLOW-02 Outbox, reconciler and idempotency | done | done | NFR-03, NFR-15, T-20 | - |
| FLOW-03 SSE progress with resumable sequences | done | done | NFR-04 | - |
| FLOW-04 Budgets before each activity | done | done | NFR-07, T-22 | - |
| FLOW-05 Resume and failure recovery drills | done | done | NFR-12, NFR-17, T-19, T-28 | - |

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
