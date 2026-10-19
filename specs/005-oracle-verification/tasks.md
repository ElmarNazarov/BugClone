---
feature: 005-oracle-verification
---

# Tasks: Failure oracle, reference reproduction and verification gate

## Tasks

### ORACLE-01 Symptom extraction and TestPlan generation

- **Requirements:** FR-18, FR-19, T-03, T-15, T-04, T-27
- **Depends on:** none
- **Files:** packages/analysis/
- **Verify:** `uv run python -m pytest packages/analysis -q`
- **Status:** planned

### ORACLE-02 Commit-bound code references

- **Requirements:** FR-20, T-03
- **Depends on:** ORACLE-01
- **Files:** packages/analysis/
- **Verify:** `uv run python -m pytest packages/analysis -q`
- **Status:** planned

### ORACLE-03 Oracle model and evaluator

- **Requirements:** FR-21, G-03, T-11, T-12, T-13
- **Depends on:** none
- **Files:** packages/oracle/, packages/domain/
- **Verify:** `uv run python -m pytest packages/oracle -q`
- **Status:** planned

### ORACLE-04 Reference reproduction

- **Requirements:** FR-22, T-13, T-15
- **Depends on:** ORACLE-03
- **Files:** workers/orchestrator/
- **Verify:** `uv run python -m pytest workers/orchestrator -q`
- **Status:** planned

### ORACLE-05 Playwright and command runners

- **Requirements:** FR-23, FR-24, T-15, T-11
- **Depends on:** ORACLE-03
- **Files:** packages/browser-runner/, workers/orchestrator/
- **Verify:** `pnpm -r test`
- **Status:** planned

### ORACLE-06 Verification gate and verdict lattice

- **Requirements:** FR-25, FR-26, NFR-22, T-13, T-14, T-18, T-11, T-12
- **Depends on:** ORACLE-03, ORACLE-05
- **Files:** packages/oracle/
- **Verify:** `uv run python -m pytest packages/oracle tests/e2e -q`
- **Status:** planned
