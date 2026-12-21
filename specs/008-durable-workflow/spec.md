---
feature: 008-durable-workflow
title: "Durable reproduce workflow, run lifecycle and recovery"
status: implemented
master_revision: 2.2-draft
task_prefix: FLOW
requirements: [G-07, FR-39, NFR-03, NFR-04, NFR-07, NFR-12, NFR-15, NFR-17]
acceptance: [T-19, T-20, T-21, T-22, T-25, T-28, T-29]
stages: [0, 2, 3, 4, 8, 9, 10, 11, 12, 13, 14, 15, 16]
---

# Feature specification: Durable reproduce workflow, run lifecycle and recovery

Master sources: §2.1, §4.5, §13.1, §13.2, §14.4. Code: `workers/orchestrator`, `apps/api`, `packages/domain`.

## Summary

Runs the reproduce workflow durably: persisted job handles, progress over SSE, cancellation, retry and resume with idempotent activities, budgets checked before each activity, and recovery from process, database and worker failures. The local durable executor is the default; Temporal is optional.

## Scope

**In scope**

- Run state machine, progress events, cancel/retry/resume (FR-39)
- Outbox and reconciler linking exactly one workflow per logical run (T-28)
- Idempotency keys and request hashes (NFR-15), job handle latency (NFR-03), SSE (NFR-04)
- Budgets (NFR-07), resume after interruption (NFR-12) and failure recovery (NFR-17)

**Out of scope**

- Cluster-scale scheduling (feature 022)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| G-07 | Controlled execution, roles, audit, provenance, cancellation, limits and data deletion | §2.1 | core | test, demo |
| FR-39 | Job state, progress, cancel, retry and resume with idempotent activities | §4.5 | core | test |
| NFR-03 | 95% of queued runs receive a persisted job handle within 2 s | §13.1 | core | benchmark, test |
| NFR-04 | SSE progress propagation p95 <= 2 s; reconnect without missing available sequences | §13.1 | core | benchmark, test |
| NFR-07 | Run budget defaults (30 min, 100 candidates, 20 LLM calls, 100k tokens) enforced before each activity | §13.1 | core | test |
| NFR-12 | Resume after worker interruption within 2 min without losing accepted candidates | §13.1 | core | test, drill |
| NFR-15 | No duplicate run for the same project, idempotency key and request hash; conflict on a different request | §13.2 | core | test |
| NFR-17 | Explicit recovery from process kill, PostgreSQL outage, object storage outage and worker loss | §13.2 | core | test, drill |

## Scenarios

### S1. Crash after acceptance (FR-39, T-19)

- **Given** a worker crashes after accepting a candidate
- **When** it restarts
- **Then** the run resumes from the receipt without duplicates

### S2. Outbox gap (FR-39, T-28)

- **Given** the API crashes between commit and workflow start
- **When** the reconciler runs
- **Then** exactly one workflow is linked

### S3. Cancel (FR-39, T-22)

- **Given** a running job
- **When** the user cancels
- **Then** resources are cleaned up and terminal metadata plus a partial report are stored

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (T-19; verifies FR-39, NFR-12, NFR-17): Process crash after candidate acceptance resumes from the receipt without duplicate records.
2. **AC-2** (T-20; verifies FR-39, NFR-15): Duplicate start request: same hash returns the same run ID, a different hash conflicts.
3. **AC-3** (T-21; verifies G-07, FR-39): Expired approval or changed spec is denied and requires a new human review.
4. **AC-4** (T-22; verifies G-07, FR-39, NFR-07): Cancellation, over-budget and cleanup TTL terminate resources with terminal metadata and partial report.
5. **AC-5** (T-25; verifies G-07): Retention, deletion and revoked downloads reject protected access and report cleanup scope.
6. **AC-6** (T-28; verifies FR-39, NFR-17): Outbox/workflow-start crash gap: the reconciler links exactly one logical workflow.
7. **AC-7** (T-29; verifies FR-39): Source or manifest revision change after approval invalidates the old approval.
8. **AC-8** (G-07): Controlled execution, roles, audit, provenance, cancellation, limits and data deletion — demonstrated by test, demo; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
9. **AC-9** (NFR-03): 95% of queued runs receive a persisted job handle within 2 s — demonstrated by benchmark, test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
10. **AC-10** (NFR-04): SSE progress propagation p95 <= 2 s; reconnect without missing available sequences — demonstrated by benchmark, test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
11. **AC-11** (NFR-12): Resume after worker interruption within 2 min without losing accepted candidates — demonstrated by test, drill; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
12. **AC-12** (NFR-17): Explicit recovery from process kill, PostgreSQL outage, object storage outage and worker loss — demonstrated by test, drill; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- Temporal is not required for local mode (ADR 0003).

## Clarifications

- **Q:** Why is Temporal optional?
  **A:** The temporalio native bridge is blocked on the reference Windows host; the Temporal worker runs in Linux containers (ADR 0003, ADR 0010).
