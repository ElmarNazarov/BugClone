---
feature: 011-operations-llm-admin
---

# Tasks: Telemetry, model providers, budgets and worker administration

## Tasks

### OPS-01 Telemetry with redaction and opt-in export

- **Requirements:** FR-44, T-19, T-22
- **Depends on:** none
- **Files:** apps/api/, workers/orchestrator/, infrastructure/
- **Verify:** `uv run python -m pytest tests/contract -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/api/tests/test_audit.py::test_verified_audit_export_is_stored_as_artifact`; details in [analyze.md](analyze.md)

### OPS-02 Model providers, local mode and budgets

- **Requirements:** FR-45, NFR-14, T-27
- **Depends on:** none
- **Files:** adapters/llm/
- **Verify:** `uv run python -m pytest adapters/llm -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `adapters/llm/tests/test_llm_config.py::test_default_is_mock_without_egress`; details in [analyze.md](analyze.md)

### OPS-03 Worker administration, quotas and fairness

- **Requirements:** FR-46, NFR-05, T-19, T-25
- **Depends on:** none
- **Files:** apps/api/, workers/orchestrator/
- **Verify:** `uv run python -m pytest apps/api workers/orchestrator -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/api/tests/test_artifacts.py::test_without_validator_uploads_stay_quarantined`; details in [analyze.md](analyze.md)
