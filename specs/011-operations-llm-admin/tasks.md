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
- **Status:** planned

### OPS-02 Model providers, local mode and budgets

- **Requirements:** FR-45, NFR-14, T-27
- **Depends on:** none
- **Files:** adapters/llm/
- **Verify:** `uv run python -m pytest adapters/llm -q`
- **Status:** planned

### OPS-03 Worker administration, quotas and fairness

- **Requirements:** FR-46, NFR-05, T-19, T-25
- **Depends on:** none
- **Files:** apps/api/, workers/orchestrator/
- **Verify:** `uv run python -m pytest apps/api workers/orchestrator -q`
- **Status:** planned
