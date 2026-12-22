---
feature: 025-discovery-verification-platform
title: "Discovery verification, product interfaces and benchmark"
status: implemented
master_revision: 2.2-draft
task_prefix: DVER
requirements: [BD-16, BD-17, BD-18, BD-19, BD-20, BD-21, BD-22, BD-23, BD-24]
acceptance: [DT-02, DT-06, DT-12, DT-13, DT-15, DT-16, DT-17, DT-18]
stages: [25, 26, 27, 29]
---

# Feature specification: Discovery verification, product interfaces and benchmark

Master sources: §21.4, §21.9. Code: `packages/discovery`, `workers/orchestrator`, `apps/web`, `apps/cli`, `mcp/server`, `benchmarks/runner`.

## Summary

Turns discovery findings into verified cases (fresh repeat plus control), reduces them into capsules, exposes discovery through UI, API, CLI, SDK, MCP and CI gates, and measures it with a locked discovery benchmark.

## Scope

**In scope**

- Evidence and bridge (BD-16, BD-17)
- Reduction and capsule (BD-18)
- Control and budget (BD-19)
- Product interfaces (BD-20)
- CI integration (BD-21)
- Benchmark (BD-22)
- Conformance and safety (BD-23, BD-24)

**Out of scope**

- Full product benchmark (feature 026)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| BD-16 | Evidence capture at first detection | §21.4 | full | test |
| BD-17 | Finding-to-case bridge with fresh repeat and negative control | §21.4 | full | test |
| BD-18 | Automatic reduction and capsule for verified findings | §21.4 | full | test |
| BD-19 | Campaign control and budget: pause, cancel, approval, checkpoint/resume, limits | §21.4 | full | test |
| BD-20 | Discovery UX, API, CLI, SDK and MCP with the same scoped access | §21.4 | full | test |
| BD-21 | Discovery CI integration gated by user-selected severity and policy | §21.4 | full | test |
| BD-22 | Discovery benchmark with locked fixtures and ground truth | §21.4 | full | benchmark |
| BD-23 | Cross-profile discovery conformance with explicit unsupported results | §21.4 | full | test |
| BD-24 | Discovery safety and reproducibility: no production access or hidden egress, model-free replay | §21.4 | full | test |

## Scenarios

### S1. Verified finding (BD-17, DT-13)

- **Given** a finding
- **When** 3/3 fresh repeats and a control pass
- **Then** a verified case and a model-free capsule are produced

### S2. CI gate (BD-21, DT-16)

- **Given** a CI policy with a severity threshold
- **When** discovery runs in CI
- **Then** the gate follows the policy and zero findings are not all-clear

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (DT-02; verifies BD-24): Unauthorized target/origin or unknown action is denied before execution.
2. **AC-2** (DT-06; verifies BD-16): Business invariant violation across UI/API/DB independently verified with a valid control.
3. **AC-3** (DT-12; verifies BD-16): Duplicate fingerprints grouped while distinct invariants/signatures stay separate.
4. **AC-4** (DT-13; verifies BD-17, BD-18, BD-24): 3/3 plus negative control yields a verified case and model-free capsule replay.
5. **AC-5** (DT-15; verifies BD-19): Budget exhaustion, pause/cancel and worker loss: bounded, truthful and idempotent.
6. **AC-6** (DT-16; verifies BD-20, BD-21): MCP/UI/CLI/SDK, CI gate and schedules: unauthorized denied, zero findings is not all-clear.
7. **AC-7** (DT-17; verifies BD-23): Per-profile positive and negative discovery demonstrations; unsupported controls blocked.
8. **AC-8** (DT-18; verifies BD-22): Locked discovery benchmark without strict false VERIFIED in the negative suite.
9. **AC-9** (BD-22): Discovery benchmark with locked fixtures and ground truth — demonstrated by benchmark; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- No VERIFIED_DEFECT without the full gate (DT-14).

## Clarifications

- **Q:** Benchmark data?
  **A:** Locked fixtures with ground truth, synthetic only.
- **Q:** Which negative control verifies a handed-off finding (BD-17, §21.7 step 7)?
  **A:** First the recorded sequence without its violating step. When that control still shows every
  failed check of the reference failure (the violation does not need the step: a data-caused failure such
  as an API invariant probed on a stored record), the invariant's recipe applies as the Master describes
  ("known-valid input ... excluding the violation"): the same oracle on a dataset in which no approved
  trigger predicate holds (`generated:negative` from the app manifest's reference trigger). If no such
  dataset exists or it does not pass, the finding stays unverified; the gate is not relaxed.
