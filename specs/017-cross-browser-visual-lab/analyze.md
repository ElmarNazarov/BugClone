---
feature: 017-cross-browser-visual-lab
generated_by: scripts/spec/analyze.py
inputs_sha256: 443e63e73d857e36ff5aa76ae86c60d52e67c78e2b30e40cb93dd82ae45d3f0c
result: consistent
---

# Analyze: Cross-browser reproduction, recorder and visual evidence lab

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
| VISUAL-01 Cross-browser profiles | done | done | FP-07, FT-05 | - |
| VISUAL-02 Consent recorder | done | done | FP-08, FT-07 | - |
| VISUAL-03 Visual evidence lab | done | done | FP-09, FT-06 | - |
| VISUAL-04 English completeness and Russian translation | done | done | FP-31, FT-26 | - |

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
