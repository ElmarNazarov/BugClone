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
- **Status:** planned

### DISC-02 State graph and personas

- **Requirements:** BD-03, BD-04, DT-04, DT-11, DT-03, DT-08
- **Depends on:** DISC-01
- **Files:** packages/discovery/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** planned

### DISC-03 Exploration planners for UI and API

- **Requirements:** BD-05, BD-06, BD-07, DT-02, DT-07, DT-04
- **Depends on:** DISC-02
- **Files:** packages/discovery/, packages/browser-runner/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** planned

### DISC-04 Evidence, control and safety

- **Requirements:** BD-16, BD-19, BD-24, DT-06, DT-12, DT-15, DT-02, DT-13
- **Depends on:** DISC-03
- **Files:** packages/discovery/, workers/orchestrator/
- **Verify:** `uv run python -m pytest packages/discovery workers/orchestrator -q`
- **Status:** planned
