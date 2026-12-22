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
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/analysis/tests/test_analysis_degraded_inputs.py::test_without_source_the_analysis_keeps_to_the_ui_symptom`; details in [analyze.md](analyze.md)

### ORACLE-02 Commit-bound code references

- **Requirements:** FR-20, T-03
- **Depends on:** ORACLE-01
- **Files:** packages/analysis/
- **Verify:** `uv run python -m pytest packages/analysis -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/analysis/tests/test_analysis_codeindex.py::test_routes_for_all_supported_frameworks`; details in [analyze.md](analyze.md)

### ORACLE-03 Oracle model and evaluator

- **Requirements:** FR-21, G-03, T-11, T-12, T-13
- **Depends on:** none
- **Files:** packages/oracle/, packages/domain/
- **Verify:** `uv run python -m pytest packages/oracle -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/oracle/tests/test_evaluator.py::test_t12_server_error_on_a_different_endpoint_is_a_different_failure`; details in [analyze.md](analyze.md)

### ORACLE-04 Reference reproduction

- **Requirements:** FR-22, T-13, T-15
- **Depends on:** ORACLE-03
- **Files:** workers/orchestrator/, packages/oracle/tests/test_verification.py
- **Verify:** `uv run python -m pytest workers/orchestrator -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/orchestrator/tests/test_e2e_docker.py::test_demo_order_system_reproduces_replays_and_verifies_the_fix`; details in [analyze.md](analyze.md)

### ORACLE-05 Playwright and command runners

- **Requirements:** FR-23, FR-24, T-15, T-11
- **Depends on:** ORACLE-03
- **Files:** packages/browser-runner/, workers/orchestrator/, packages/oracle/tests/test_docker.py
- **Verify:** `pnpm -r test`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/orchestrator/tests/test_lifecycle.py::test_transient_infrastructure_failure_is_retried_not_judged`; details in [analyze.md](analyze.md)

### ORACLE-06 Verification gate and verdict lattice

- **Requirements:** FR-25, FR-26, NFR-22, T-13, T-14, T-18, T-11, T-12
- **Depends on:** ORACLE-03, ORACLE-05
- **Files:** packages/oracle/
- **Verify:** `uv run python -m pytest packages/oracle tests/e2e -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/oracle/tests/test_evaluator.py::test_t12_server_error_on_a_different_endpoint_is_a_different_failure`; details in [analyze.md](analyze.md)
