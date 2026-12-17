---
feature: 017-cross-browser-visual-lab
generated_by: scripts/spec/analyze.py
inputs_sha256: 546ba3ae3db4ef2be102f06d2444d2203d1b3583f9c776ad7109897e06b6bb54
result: consistent
---

# Analyze: Cross-browser reproduction, recorder and visual evidence lab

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
| VISUAL-01 Cross-browser profiles | in_progress | in_progress | - | FP-07 (3 traced, none passing), FT-05 (3 traced, none passing) |
| VISUAL-02 Consent recorder | in_progress | in_progress | - | FP-08 (2 traced, none passing), FT-07 (2 traced, none passing) |
| VISUAL-03 Visual evidence lab | done | done | FP-09, FT-06 | - |
| VISUAL-04 English completeness and Russian translation | in_progress | in_progress | - | FP-31 (3 traced, none passing), FT-26 (1 traced, none passing) |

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
