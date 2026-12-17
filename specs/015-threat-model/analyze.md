---
feature: 015-threat-model
generated_by: scripts/spec/analyze.py
inputs_sha256: 17c2b432d097d2c62618f0561c8947352e9ff9d57bec950273bea335d18e8b5d
result: consistent
---

# Analyze: Threat model mitigations and security negative tests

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
| THREAT-01 Prompt-injection and tool policy | in_progress | in_progress | T-04, T-11, T-13, T-14, TH-01, TH-16, TH-17 | T-05 |
| THREAT-02 Build and runtime isolation threats | in_progress | in_progress | T-05, T-06, T-31, TH-02, TH-03, TH-14 | T-22, T-25, T-27, TH-08, TH-09 |
| THREAT-03 Exfiltration and secret leakage | in_progress | in_progress | T-10, TH-04, TH-05, TH-13 | T-06 |
| THREAT-04 Malformed input and tampering | done | done | T-02, T-16, T-24, TH-06, TH-12 | - |
| THREAT-05 Isolation, approvals and remote MCP | done | done | T-01, T-21, T-23, T-29, TH-07, TH-11, TH-15 | - |
| THREAT-06 Supply chain controls | in_progress | in_progress | - | TH-10 |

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
