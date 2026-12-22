---
feature: 023-discovery-core
---

# Tasks: Autonomous discovery core: campaigns, capabilities and exploration

## Tasks

### DISC-01 Campaign model and capability discovery

- **Requirements:** BD-01, BD-02, DT-01
- **Depends on:** none
- **Files:** packages/discovery/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/discovery/tests/test_docker_e2e.py::test_docker_campaign_finds_both_planted_defects_and_hands_one_off`; details in [analyze.md](analyze.md)

### DISC-02 State graph and personas

- **Requirements:** BD-03, BD-04, DT-04, DT-11, DT-03, DT-08
- **Depends on:** DISC-01
- **Files:** packages/discovery/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/discovery/tests/test_engine.py::test_same_seed_reproduces_findings_coverage_and_graph`; details in [analyze.md](analyze.md)

### DISC-03 Exploration planners for UI and API

- **Requirements:** BD-05, BD-06, BD-07, DT-02, DT-07, DT-04
- **Depends on:** DISC-02
- **Files:** packages/discovery/, packages/browser-runner/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/discovery/tests/test_engine.py::test_unsupported_strategies_and_capabilities_are_reported_not_faked`; details in [analyze.md](analyze.md)

### DISC-04 Evidence, control and safety

- **Requirements:** BD-16, BD-19, BD-24, DT-06, DT-12, DT-15, DT-02, DT-13
- **Depends on:** DISC-03
- **Files:** packages/discovery/, workers/orchestrator/
- **Verify:** `uv run python -m pytest packages/discovery workers/orchestrator -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/orchestrator/tests/test_discovery_link.py::test_discovery_verify_run_verifies_the_finding_against_its_lab_reference`; details in [analyze.md](analyze.md)
