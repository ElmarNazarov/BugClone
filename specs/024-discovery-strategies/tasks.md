---
feature: 024-discovery-strategies
---

# Tasks: Discovery strategies, invariants and coverage

## Tasks

### DSTRAT-01 Property generation and fuzzing

- **Requirements:** BD-08, BD-09, DT-05, DT-03
- **Depends on:** none
- **Files:** packages/discovery/, packages/engine-rs/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/discovery/tests/test_engine.py::test_boundary_campaign_distinguishes_rejected_input_from_crashes`; details in [analyze.md](analyze.md)

### DSTRAT-02 Invariant registry

- **Requirements:** BD-10, DT-06, DT-07
- **Depends on:** none
- **Files:** packages/discovery/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/discovery/tests/test_model.py::test_store_invariants_compile_to_read_only_counts`; details in [analyze.md](analyze.md)

### DSTRAT-03 Multi-user, async and differential scenarios

- **Requirements:** BD-11, BD-12, BD-13, DT-08, DT-09, DT-10
- **Depends on:** DSTRAT-02
- **Files:** packages/discovery/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/discovery/tests/test_docker_e2e.py::test_docker_campaign_finds_both_planted_defects_and_hands_one_off`; details in [analyze.md](analyze.md)

### DSTRAT-04 Coverage prioritisation and classification

- **Requirements:** BD-14, BD-15, DT-11, DT-03, DT-12, DT-14
- **Depends on:** DSTRAT-01
- **Files:** packages/discovery/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/discovery/tests/test_engine.py::test_one_operator_confirms_an_earlier_reservation_after_a_later_one`; details in [analyze.md](analyze.md)

### DSTRAT-06 Exploration order for two-step workflows

- **Requirements:** BD-14, DT-11
- **Depends on:** DSTRAT-04
- **Files:** packages/discovery/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/discovery/tests/test_engine.py::test_one_operator_confirms_an_earlier_reservation_after_a_later_one`; details in [analyze.md](analyze.md)

### DSTRAT-05 Cross-profile conformance

- **Requirements:** BD-23, DT-17
- **Depends on:** DSTRAT-03, DSTRAT-04
- **Files:** packages/discovery/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/discovery/tests/test_conformance.py::test_api_profile_finds_a_server_error_and_stays_silent_on_a_healthy_api`; details in [analyze.md](analyze.md)
