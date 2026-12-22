---
feature: 025-discovery-verification-platform
---

# Tasks: Discovery verification, product interfaces and benchmark

## Tasks

### DVER-01 Finding-to-case bridge

- **Requirements:** BD-16, BD-17, DT-06, DT-12, DT-13
- **Depends on:** none
- **Files:** workers/orchestrator/, packages/discovery/
- **Verify:** `uv run python -m pytest workers/orchestrator -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/orchestrator/tests/test_discovery_link.py::test_discovery_verify_run_verifies_the_finding_against_its_lab_reference`; details in [analyze.md](analyze.md)

### DVER-02 Reduction and capsule for findings

- **Requirements:** BD-18, DT-13
- **Depends on:** DVER-01
- **Files:** workers/orchestrator/, packages/capsule/
- **Verify:** `uv run python -m pytest workers/orchestrator -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/orchestrator/tests/test_discovery_link.py::test_a_verified_finding_carries_the_capsule_of_its_verification_run`; details in [analyze.md](analyze.md)

### DVER-03 Campaign control and safety

- **Requirements:** BD-19, BD-24, DT-15, DT-02, DT-13
- **Depends on:** none
- **Files:** packages/discovery/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/discovery/tests/test_engine.py::test_pause_and_cancel_stop_between_steps_and_resume_skips_completed_work`; details in [analyze.md](analyze.md)

### DVER-04 Interfaces and CI gate

- **Requirements:** BD-20, BD-21, DT-16
- **Depends on:** DVER-01
- **Files:** apps/cli/, apps/web/, mcp/server/
- **Verify:** `uv run python -m pytest apps/cli mcp/server -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `mcp/server/tests/test_discovery.py::test_discovery_tools_report_unsupported_when_the_api_lacks_the_module`; details in [analyze.md](analyze.md)

### DVER-05 Discovery benchmark and conformance

- **Requirements:** BD-22, BD-23, DT-18, DT-17
- **Depends on:** DVER-04
- **Files:** benchmarks/runner/
- **Verify:** `uv run python -m pytest benchmarks/runner -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `benchmarks/runner/tests/test_cli.py::test_validate_and_schema_check`; details in [analyze.md](analyze.md)

### DVER-06 Dataset negative control for data-caused findings

- **Requirements:** BD-17, DT-13
- **Depends on:** DVER-01
- **Files:** workers/orchestrator/
- **Verify:** `uv run python -m pytest workers/orchestrator -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/orchestrator/tests/test_discovery_link.py::test_discovery_verify_run_verifies_the_finding_against_its_lab_reference`; details in [analyze.md](analyze.md)
