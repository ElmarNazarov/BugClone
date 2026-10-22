---
feature: 007-capsule-replay
---

# Tasks: Portable Bug Capsule and model-free replay

## Tasks

### CAPSULE-01 Capsule builder and manifest

- **Requirements:** FR-36, NFR-10, T-16, T-32
- **Depends on:** none
- **Files:** packages/capsule/
- **Verify:** `uv run python -m pytest packages/capsule -q`
- **Status:** planned

### CAPSULE-02 Inspect and verify

- **Requirements:** FR-36, NFR-20, T-16, T-32, T-24, T-29
- **Depends on:** CAPSULE-01
- **Files:** packages/capsule/, apps/cli/
- **Verify:** `uv run python -m pytest packages/capsule apps/cli -q`
- **Status:** planned

### CAPSULE-03 Model-free replay

- **Requirements:** FR-37, G-05, T-17, T-24, T-32
- **Depends on:** CAPSULE-02
- **Files:** apps/cli/, packages/capsule/
- **Verify:** `uv run python -m pytest tests/e2e -q`
- **Status:** planned

### CAPSULE-04 Reports, generated tests and README

- **Requirements:** FR-38, T-17, T-18
- **Depends on:** CAPSULE-01
- **Files:** workers/orchestrator/
- **Verify:** `uv run python -m pytest workers/orchestrator -q`
- **Status:** planned
