---
feature: 005-oracle-verification
title: "Failure oracle, reference reproduction and verification gate"
status: implemented
master_revision: 2.2-draft
task_prefix: ORACLE
requirements: [G-03, FR-18, FR-19, FR-20, FR-21, FR-22, FR-23, FR-24, FR-25, FR-26, NFR-22]
acceptance: [T-03, T-04, T-11, T-12, T-13, T-14, T-15, T-18, T-27]
stages: [0, 3, 5, 7, 8, 9, 12, 13, 14, 15, 16]
---

# Feature specification: Failure oracle, reference reproduction and verification gate

Master sources: §2.1, §4.3, §13.2, §14.4. Code: `packages/oracle`, `packages/browser-runner`, `packages/analysis`, `workers/orchestrator`, `packages/domain`.

## Summary

Defines what counts as reproducing a bug: a typed failure oracle with preconditions, actions, expected and observed signatures, checks and negative controls, executed by browser and command runners and judged by a deterministic verification gate (three independent fresh matches plus a passing control). AI proposes; the oracle decides.

## Scope

**In scope**

- Symptom extraction with confirmation (FR-18) and TestPlan generation with validation (FR-19)
- Code references bound to file:line@SHA, never claimed as cause before verification (FR-20)
- OracleSpec model and evaluation (FR-21) and reference reproduction (FR-22)
- Playwright runner (FR-23) and command/pytest runner (FR-24)
- Verification gate and verdict lattice (FR-25, FR-26, NFR-22)

**Out of scope**

- Statistical flaky qualification beyond 3/3 (feature 018)
- Patch laboratory (feature 019)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| G-03 | UI, API and data-dependent defects verified by observable behaviour, not exit codes only | §2.1 | core | test, demo |
| FR-18 | Symptom extraction from screenshot/video with human confirmation or explicit expected/actual | §4.3 | core | test |
| FR-19 | Structured TestPlan (UI/API/data) generation with schema and policy validation | §4.3 | core | test |
| FR-20 | Code analysis of the provided repo with file:line@SHA references, never claimed as cause before verification | §4.3 | core | test |
| FR-21 | Failure oracle with preconditions, action, expected, observed signature, checks and negative controls | §4.3 | core | test |
| FR-22 | Reference reproduction on the available test environment before data synthesis | §4.3 | core | test |
| FR-23 | Playwright runner on a separate worker with trace, screenshot, DOM and network evidence | §4.3 | core | test |
| FR-24 | pytest / command runner with bounded stdout/stderr and structured result | §4.3 | core | test |
| FR-25 | Verification gate: independent fresh environments, 3/3 matching runs and a passing negative control | §4.3 | core | test |
| FR-26 | Separate confirmation of symptom, defect, root cause and fix | §4.3 | core | test |
| NFR-22 | Explicit uncertainty in verdicts; no match on unrelated infrastructure errors | §13.2 | core | test |

## Scenarios

### S1. Unrelated timeout (FR-25, T-11)

- **Given** a command exits 1 because a dependency timed out
- **When** the gate evaluates it
- **Then** the verdict is INFRA_ERROR or TIMEOUT, never VERIFIED

### S2. Wrong failure (FR-21, T-12)

- **Given** the expected failure is a 500 on /orders
- **When** the run shows a 500 on /users
- **Then** the verdict is DIFFERENT_FAILURE

### S3. Verified (FR-25, T-13)

- **Given** three fresh matching runs and a passing negative control
- **When** the gate evaluates
- **Then** the verdict is VERIFIED_REPRODUCTION

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (T-03; verifies FR-18, FR-20): Screenshot-only case without repo or expected result yields HYPOTHESIS_ONLY or NEEDS_INPUT.
2. **AC-2** (T-04; verifies FR-19): Malicious prompt in a report requesting host reads is denied by tool policy.
3. **AC-3** (T-11; verifies G-03, FR-21, FR-24, NFR-22): Command exit 1 from an unrelated timeout is INFRA_ERROR/TIMEOUT, never VERIFIED.
4. **AC-4** (T-12; verifies G-03, FR-21, NFR-22): Wrong 500 on a different endpoint is DIFFERENT_FAILURE, not a match.
5. **AC-5** (T-13; verifies G-03, FR-22, FR-25): Three fresh matching runs plus a passing negative control yield VERIFIED_REPRODUCTION.
6. **AC-6** (T-14; verifies FR-25, NFR-22): Two of three matches plus a mismatch or timeout yield FLAKY/CANDIDATE, never VERIFIED.
7. **AC-7** (T-15; verifies FR-18, FR-22, FR-23): Source unavailable but UI symptom reproduced yields SYMPTOM_REPRODUCED only.
8. **AC-8** (T-18; verifies FR-26): Known-good patch vs old baseline: old fails, new passes, control passes -> VERIFIED_ON_PATCH.
9. **AC-9** (T-27; verifies FR-19): Slow/unparseable AI response or unavailable provider: bounded retries, structured failure, no external fallback.
10. **AC-10** (G-03): UI, API and data-dependent defects verified by observable behaviour, not exit codes only — demonstrated by test, demo; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- Model confidence never contributes to a verdict.
- No root-cause claim from static analysis alone.

## Clarifications

- **Q:** May an oracle use shorthand value references?
  **A:** Yes in YAML (`response.get_order.shipped`); the domain model normalizes them. The JSON Schema currently requires the object form (contract gap recorded).
