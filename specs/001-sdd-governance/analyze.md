---
feature: 001-sdd-governance
generated_by: scripts/spec/analyze.py
inputs_sha256: 56c682e2ff5e0207d4537f2ae9dd2ba7c259c0c588e34602fa6dcd6a76159c93
result: findings
---

# Analyze: Spec-Driven Development governance and spec guard

Automated cross-artifact consistency check (Master §20.3 analyze step) of `spec.md`, `plan.md`,
`tasks.md` and `specs/traceability.yaml`, produced by `scripts/spec/analyze.py`. It is a script
output, not a maintainer review. It was produced after implementation had started, so it does
not show that the analyze step preceded production code (SDD-03).

Test results used: `final-unit.xml` (2026-12-22T04:24:58.448757+04:00: 3427 tests, 3404 passed, 0 failed, 0 errors, 23 skipped); `apps/capture-extension:capture-junit-merged.xml` (2026-12-21T19:41:17.273Z: 105 tests, 105 passed, 0 failed, 0 errors, 0 skipped); `apps/web/e2e:web-e2e-junit.xml` (2026-12-21T18:59:43.417Z: 69 tests, 69 passed, 0 failed, 0 errors, 0 skipped); `unit-junit-merged.xml` (2026-12-21T23:41:13.214985+04:00: 3310 tests, 3303 passed, 1 failed, 0 errors, 6 skipped); `docker-junit.xml` (2026-12-21T22:58:39.904458+04:00: 34 tests, 33 passed, 0 failed, 0 errors, 1 skipped); `packages/engine-rs:cargo-test.txt` (no timestamp: 85 tests, 85 passed, 0 failed, 0 errors, 0 skipped); `open-tasks-006-012-junit.xml` (2026-12-21T23:00:28.889405+04:00: 3190 tests, 3183 passed, 1 failed, 0 errors, 6 skipped); `apps/web:web1.xml` (2026-12-21T18:50:05.765Z: 186 tests, 186 passed, 0 failed, 0 errors, 0 skipped); `apps/web/e2e:web-e2e.xml` (2026-12-21T18:47:16.997Z: 69 tests, 69 passed, 0 failed, 0 errors, 0 skipped); `apps/capture-extension:cap1.xml` (2026-12-21T18:52:07.347Z: 105 tests, 105 passed, 0 failed, 0 errors, 0 skipped); `packages/browser-runner:br1.xml` (2026-12-21T18:49:55.759Z: 87 tests, 87 passed, 0 failed, 0 errors, 0 skipped); `bound-unit.xml` (2026-12-21T22:49:03.975353+04:00: 312 tests, 312 passed, 0 failed, 0 errors, 0 skipped); `infra-docker.xml` (2026-12-21T22:49:02.531344+04:00: 19 tests, 19 passed, 0 failed, 0 errors, 0 skipped); `docker-browsers.xml` (2026-12-21T22:45:24.896780+04:00: 10 tests, 10 passed, 0 failed, 0 errors, 0 skipped); `fp06-junit.xml` (2026-12-21T23:18:09.826217+04:00: 274 tests, 274 passed, 0 failed, 0 errors, 0 skipped); `fp06-orchestrator-junit.xml` (2026-12-22T00:01:34.096504+04:00: 463 tests, 428 passed, 0 failed, 4 errors, 31 skipped); `fp06-orchestrator-docker-junit.xml` (2026-12-22T00:08:53.320024+04:00: 12 tests, 11 passed, 1 failed, 0 errors, 0 skipped); `fp06-orchestrator-docker2-junit.xml` (2026-12-22T00:20:15.010812+04:00: 1 tests, 1 passed, 0 failed, 0 errors, 0 skipped); `junit-disc.xml` (2026-12-21T23:05:51.813118+04:00: 500 tests, 500 passed, 0 failed, 0 errors, 0 skipped); `junit-e2e.xml` (2026-12-21T23:25:19.023760+04:00: 2 tests, 2 passed, 0 failed, 0 errors, 0 skipped); `junit-aio.xml` (2026-12-21T23:39:54.285676+04:00: 3 tests, 3 passed, 0 failed, 0 errors, 0 skipped); `junit-link.xml` (2026-12-22T00:44:56.242817+04:00: 23 tests, 23 passed, 0 failed, 0 errors, 0 skipped); `junit-recall.xml` (2026-12-22T01:32:09.468631+04:00: 344 tests, 342 passed, 0 failed, 0 errors, 2 skipped); `apps/web:web-vitest.xml` (2026-12-21T19:16:44.019Z: 186 tests, 186 passed, 0 failed, 0 errors, 0 skipped); `sdd-junit-2026-12-21.xml` (2026-12-21T15:14:34.739624+04:00: 3135 tests, 3132 passed, 0 failed, 0 errors, 3 skipped); `ga03-junit.xml` (2026-12-21T23:17:04.166114+04:00: 441 tests, 441 passed, 0 failed, 0 errors, 0 skipped); recorded in docs/evidence/final-task-derivation-2026-12-22.md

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
| task states match the evidence | warning | GOV-01: recorded in_progress, evidence says done |

## Tasks

| Task | Recorded | Evidence says | Proven IDs | IDs without passing evidence |
|---|---|---|---|---|
| GOV-01 Baseline the Master revision and manifest | in_progress | done | SDD-01 | - |
| GOV-02 Generate the requirement index and traceability map | in_progress | in_progress | SDD-02 | SDD-11 |
| GOV-03 Author feature specs, plans and tasks for every feature group | in_progress | in_progress | - | SDD-03, SDD-12 |
| GOV-04 Contract drift check and compatibility policy | done | done | NFR-21, SDD-04 | - |
| GOV-05 Spec guard and traceability scanner | done | done | SDD-05, SDD-08 | - |
| GOV-06 Agent rules, PR template and change control | in_progress | in_progress | SDD-06 | SDD-07, SDD-09 |
| GOV-07 Independent review and convergence report per stage | in_progress | in_progress | - | SDD-10, SDD-11 |
| GOV-08 Workflow guard for pull requests | done | done | SDD-03, SDD-05, SDD-12 | - |
| GOV-09 Convergence report | done | done | SDD-10 | - |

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

* **warning** (task states match the evidence): GOV-01: recorded in_progress, evidence says done