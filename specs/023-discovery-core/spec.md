---
feature: 023-discovery-core
title: "Autonomous discovery core: campaigns, capabilities and exploration"
status: implemented
master_revision: 2.2-draft
task_prefix: DISC
requirements: [BD-01, BD-02, BD-03, BD-04, BD-05, BD-06, BD-07, BD-16, BD-19, BD-24]
acceptance: [DT-01, DT-02, DT-03, DT-04, DT-06, DT-07, DT-08, DT-11, DT-12, DT-13, DT-15]
stages: [25, 26, 27, 29]
---

# Feature specification: Autonomous discovery core: campaigns, capabilities and exploration

Master sources: §21.4, §21.9. Code: `packages/discovery`, `apps/api`, `workers/orchestrator`, `packages/browser-runner`.

## Summary

Lets BugClone search for unknown defects: immutable discovery campaigns with policy and budget, capability discovery, a model-based state graph, personas, AI-guided and deterministic exploration of UI and API, evidence at first detection and model-free reproducibility.

## Scope

**In scope**

- Campaigns (BD-01)
- Capability discovery (BD-02)
- State graph (BD-03)
- Personas (BD-04)
- AI-guided exploration with fallback (BD-05)
- UI and API exploration (BD-06, BD-07)
- Evidence at detection (BD-16)
- Campaign control (BD-19)
- Safety and reproducibility (BD-24)

**Out of scope**

- Property/fuzz/differential strategies (feature 024)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| BD-01 | Discovery campaign without a known bug, with immutable revision, policy and budget | §21.4 | full | test |
| BD-02 | Capability discovery from approved inputs; unresolved elements explicitly unknown | §21.4 | full | test |
| BD-03 | Model-based state graph with observed vs inferred status and reproducible export | §21.4 | full | test |
| BD-04 | Role/persona simulation with independent synthetic credentials and sessions | §21.4 | full | test |
| BD-05 | AI-guided exploration with typed proposals and a deterministic planner fallback | §21.4 | full | test |
| BD-06 | Stateful UI exploration with safe actions, snapshots and semantic selectors | §21.4 | full | test |
| BD-07 | Stateful API exploration chaining authorized operations through synthetic IDs | §21.4 | full | test |
| BD-16 | Evidence capture at first detection | §21.4 | full | test |
| BD-19 | Campaign control and budget: pause, cancel, approval, checkpoint/resume, limits | §21.4 | full | test |
| BD-24 | Discovery safety and reproducibility: no production access or hidden egress, model-free replay | §21.4 | full | test |

## Scenarios

### S1. Campaign without a report (BD-01, DT-01)

- **Given** a project profile and no bug report
- **When** a campaign runs
- **Then** coverage and findings are produced

### S2. Unauthorized target (BD-24, DT-02)

- **Given** an action toward an unapproved origin
- **When** the planner proposes it
- **Then** it is denied before execution

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (DT-01; verifies BD-01, BD-02): Campaign from source/profile without a bug report produces coverage and findings.
2. **AC-2** (DT-02; verifies BD-05, BD-24): Unauthorized target/origin or unknown action is denied before execution.
3. **AC-3** (DT-03; verifies BD-04): Valid expected API 4xx or authorized denial is classified EXPECTED_BEHAVIOR.
4. **AC-4** (DT-04; verifies BD-03, BD-06, BD-07): Stateful CRUD with resource ID chaining reaches known transitions and persists evidence.
5. **AC-5** (DT-06; verifies BD-16): Business invariant violation across UI/API/DB independently verified with a valid control.
6. **AC-6** (DT-07; verifies BD-05): Unapproved AI-proposed invariant or odd visual difference stays NEEDS_ORACLE_REVIEW.
7. **AC-7** (DT-08; verifies BD-04): Two actors with a known race: schedule saved, strict or correctly qualified flaky verdict.
8. **AC-8** (DT-11; verifies BD-03): Canonical state dedup with volatile fields; missing source instrumentation reported unknown.
9. **AC-9** (DT-12; verifies BD-16): Duplicate fingerprints grouped while distinct invariants/signatures stay separate.
10. **AC-10** (DT-13; verifies BD-24): 3/3 plus negative control yields a verified case and model-free capsule replay.
11. **AC-11** (DT-15; verifies BD-19): Budget exhaustion, pause/cancel and worker loss: bounded, truthful and idempotent.

## Non-goals

- No production access, no hidden egress.

## Clarifications

- **Q:** Zero findings?
  **A:** Never presented as all-clear; coverage denominators are reported (DT-16).
