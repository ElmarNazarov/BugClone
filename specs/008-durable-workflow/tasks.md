---
feature: 008-durable-workflow
---

# Tasks: Durable reproduce workflow, run lifecycle and recovery

## Tasks

### FLOW-01 Run state machine and activity receipts

- **Requirements:** FR-39, G-07, T-19, T-20, T-21, T-22, T-28, T-29, T-25
- **Depends on:** none
- **Files:** workers/orchestrator/
- **Verify:** `uv run python -m pytest workers/orchestrator -q`
- **Status:** planned

### FLOW-02 Outbox, reconciler and idempotency

- **Requirements:** NFR-15, NFR-03, T-20
- **Depends on:** FLOW-01
- **Files:** apps/api/, workers/orchestrator/
- **Verify:** `uv run python -m pytest apps/api workers/orchestrator -q`
- **Status:** planned

### FLOW-03 SSE progress with resumable sequences

- **Requirements:** NFR-04
- **Depends on:** FLOW-01
- **Files:** apps/api/
- **Verify:** `uv run python -m pytest apps/api -q`
- **Status:** planned

### FLOW-04 Budgets before each activity

- **Requirements:** NFR-07, T-22
- **Depends on:** FLOW-01
- **Files:** workers/orchestrator/
- **Verify:** `uv run python -m pytest workers/orchestrator -q`
- **Status:** planned

### FLOW-05 Resume and failure recovery drills

- **Requirements:** NFR-12, NFR-17, T-19, T-28
- **Depends on:** FLOW-02
- **Files:** workers/orchestrator/, tests/reliability/
- **Verify:** `uv run python -m pytest tests/reliability -m docker -q`
- **Status:** planned
