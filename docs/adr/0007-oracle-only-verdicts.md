# 0007. Verdicts come only from the deterministic oracle and verification gate

* **Status:** accepted
* **Date:** 2026-12-20
* **Decision level:** D1 (Constitution principle I)
* **Requirements:** FR-21, FR-25, FR-26, NFR-22, TH-17, T-11, T-12, T-13, T-14, DT-14

## Context

Language models are useful for reading reports, proposing plans and explaining results, but their
confidence is not evidence. A false confirmation is a release blocker.

## Decision

* `bugclone_oracle.aggregate_verification` is the only function that assigns `VERIFIED_*` verdicts.
* `VERIFIED_REPRODUCTION` requires three independent fresh environments with matching observed
  signatures **and** a passing negative control; anything less yields `CANDIDATE`, `FLAKY`,
  `DIFFERENT_FAILURE`, `INFRA_ERROR`, `TIMEOUT`, `SYMPTOM_REPRODUCED`, `HYPOTHESIS_ONLY` or
  `NEEDS_INPUT` as defined in the Master.
* Model output is typed (TestPlan, hypotheses) and validated; it never contains or sets a verdict.
* Symptom, defect, root cause and fix are confirmed separately (FR-26).

## Alternatives considered

| Option | Why not chosen |
|---|---|
| LLM-as-judge with threshold | Unfalsifiable; violates TH-17. |
| Single matching run | Flaky failures would be reported as verified. |

## Consequences

Reproduction takes at least four sandbox runs; budgets and parallelism are sized accordingly.

## Verification

Verdict lattice property tests, T-11..T-15 acceptance tests, discovery negative suite (DT-14, DT-18).
