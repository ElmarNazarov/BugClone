---
feature: 018-distributed-async-flaky
---

# Tasks: Distributed dependencies, async events and flaky diagnosis

## Tasks

### ASYNC-01 Stateful HTTP stubs

- **Requirements:** FP-10, FT-08
- **Depends on:** none
- **Files:** adapters/dependencies/
- **Verify:** `uv run python -m pytest adapters/dependencies -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `adapters/dependencies/tests/test_deps_http_stub.py::test_stateful_payment_scenario_and_sequences`; details in [analyze.md](analyze.md)

### ASYNC-02 WebSocket and async oracle

- **Requirements:** FP-11, FT-10
- **Depends on:** none
- **Files:** packages/oracle/, adapters/dependencies/tests/test_deps_events.py, adapters/dependencies/tests/test_deps_websocket.py
- **Verify:** `uv run python -m pytest packages/oracle -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `adapters/dependencies/tests/test_deps_events.py::test_resent_confirm_shipment_processed_twice_matches_declared_bug`; details in [analyze.md](analyze.md)

### ASYNC-03 Broker and Redis adapters

- **Requirements:** FP-12, FP-13, FT-09, FT-10
- **Depends on:** ASYNC-01
- **Files:** adapters/dependencies/
- **Verify:** `uv run python -m pytest adapters/dependencies -m docker -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `adapters/dependencies/tests/test_deps_events.py::test_resent_confirm_shipment_processed_twice_matches_declared_bug`; details in [analyze.md](analyze.md)

### ASYNC-04 Fault scenarios and flaky diagnosis

- **Requirements:** FP-14, FP-15, FT-09, FT-11
- **Depends on:** ASYNC-02, ASYNC-03
- **Files:** workers/orchestrator/, packages/oracle/
- **Verify:** `uv run python -m pytest workers/orchestrator packages/oracle -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/orchestrator/tests/test_capsule_extras.py::test_a_rebuilt_capsule_packages_the_experiments_of_its_run`; details in [analyze.md](analyze.md)

### ASYNC-05 Oracle-declared fault proxies in reproduction, replay and fix verification

- **Requirements:** FP-14, FT-09
- **Depends on:** ASYNC-04
- **Files:** packages/domain/, workers/runner-launcher/, workers/orchestrator/, examples/demo-events/, scripts/demo/check_fault_evidence.py
- **Verify:** `uv run python -m pytest packages/domain/tests/test_oracle_fault_proxies.py workers/orchestrator/tests/test_fault_proxies_in_runs.py tests/e2e/test_events_example.py -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/demo-19-8-events-fault-proxy-2026-12-23.md), e.g. `workers/runner-launcher/tests/test_fault_proxy_docker.py::test_attached_proxy_faults_callers_and_detaches_cleanly`; details in [analyze.md](analyze.md)
