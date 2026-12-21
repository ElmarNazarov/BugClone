---
feature: 006-data-engine
generated_by: scripts/spec/analyze.py
inputs_sha256: 252ce608a36c357cc2b8a47921246ab03860770910ed2537abbf386d193adefb
result: consistent
---

# Analyze: Constraint graph, reduction and synthetic data engine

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
| DATA-01 PostgreSQL introspection | done | done | FR-27, T-07 | - |
| DATA-02 Constraint graph and closure | done | done | FR-28, NFR-09, T-07 | - |
| DATA-03 Dependency-aware reduction | done | done | FR-29, NFR-11, T-08 | - |
| DATA-04 Seeded synthetic generation | done | done | G-04, FR-30, FR-32, T-07, T-08, T-09 | - |
| DATA-05 Candidate loop and content addressing | done | done | FR-31, NFR-16, T-07, T-13, T-19 | - |
| DATA-06 Sanitization, leakage gates and data modes | done | done | FR-33, FR-34, T-10 | - |
| DATA-07 Dataset report | done | done | FR-35, T-08 | - |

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
