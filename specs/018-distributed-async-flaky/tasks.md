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
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `adapters/dependencies/tests/test_deps_http_stub.py::test_stateful_payment_scenario_and_sequences`; details in [analyze.md](analyze.md)

### ASYNC-02 WebSocket and async oracle

- **Requirements:** FP-11, FT-10
- **Depends on:** none
- **Files:** packages/oracle/
- **Verify:** `uv run python -m pytest packages/oracle -q`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: FP-11, FT-10 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)

### ASYNC-03 Broker and Redis adapters

- **Requirements:** FP-12, FP-13, FT-09, FT-10
- **Depends on:** ASYNC-01
- **Files:** adapters/dependencies/
- **Verify:** `uv run python -m pytest adapters/dependencies -m docker -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `adapters/dependencies/tests/test_deps_events.py::test_resent_confirm_shipment_processed_twice_matches_declared_bug`; details in [analyze.md](analyze.md)

### ASYNC-04 Fault scenarios and flaky diagnosis

- **Requirements:** FP-14, FP-15, FT-09, FT-11
- **Depends on:** ASYNC-02, ASYNC-03
- **Files:** workers/orchestrator/, packages/oracle/
- **Verify:** `uv run python -m pytest workers/orchestrator packages/oracle -q`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: FT-09 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)
