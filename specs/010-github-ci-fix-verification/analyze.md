---
feature: 010-github-ci-fix-verification
generated_by: scripts/spec/analyze.py
inputs_sha256: 39b873f06c510a1bf7153d83673bc19fd6ebec9c347030c1fb7776b5cf4a9438
result: consistent
---

# Analyze: GitHub integration, CI replay action and fix verification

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
| GHCI-01 GitHub issue importer and approval-gated publishing | done | done | FR-42, T-18, T-24, T-29 | - |
| GHCI-02 CI replay action and fix verification | done | done | FR-42, T-18, T-24, T-29 | - |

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
