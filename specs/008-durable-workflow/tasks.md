---
feature: 008-durable-workflow
---

# Tasks: Durable reproduce workflow, run lifecycle and recovery

## Tasks

### FLOW-01 Run state machine and activity receipts

- **Requirements:** FR-39, G-07, T-19, T-20, T-21, T-22, T-28, T-29, T-25
- **Depends on:** none
- **Files:** workers/orchestrator/, apps/api/src/bugclone_api/services/runs.py
- **Verify:** `uv run python -m pytest workers/orchestrator -q`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: G-07, T-21, T-25, T-28, T-29 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)

### FLOW-02 Outbox, reconciler and idempotency

- **Requirements:** NFR-15, NFR-03, T-20
- **Depends on:** FLOW-01
- **Files:** apps/api/, workers/orchestrator/
- **Verify:** `uv run python -m pytest apps/api workers/orchestrator -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `docs/evidence/evidence-benchmarks.md`; details in [analyze.md](analyze.md)

### FLOW-03 SSE progress with resumable sequences

- **Requirements:** NFR-04
- **Depends on:** FLOW-01
- **Files:** apps/api/
- **Verify:** `uv run python -m pytest apps/api -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `apps/api/tests/test_events.py::test_json_polling_fallback_pages_by_sequence`; details in [analyze.md](analyze.md)

### FLOW-04 Budgets before each activity

- **Requirements:** NFR-07, T-22
- **Depends on:** FLOW-01
- **Files:** workers/orchestrator/
- **Verify:** `uv run python -m pytest workers/orchestrator -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `workers/orchestrator/tests/test_lifecycle.py::test_exhausted_candidate_budget_ends_the_run_as_budget_exhausted`; details in [analyze.md](analyze.md)

### FLOW-05 Resume and failure recovery drills

- **Requirements:** NFR-12, NFR-17, T-19, T-28
- **Depends on:** FLOW-02
- **Files:** workers/orchestrator/, apps/api/tests/, workers/orchestrator/tests/, benchmarks/runner/tests/, tests/contract/, packages/artifact-store/tests/, packages/sdk-python/tests/, adapters/llm/tests/, packages/engine-rs/, packages/engine-bridge/tests/, adapters/datastores/tests/, packages/privacy/tests/, tests/e2e/
- **Verify:** `uv run python -m pytest tests/reliability -m docker -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `workers/orchestrator/tests/test_cli.py::test_temporal_worker_reports_blocked_with_remediation_when_temporalio_is_missing`; details in [analyze.md](analyze.md)