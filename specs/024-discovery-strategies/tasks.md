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
- **Status:** planned

### DSTRAT-02 Invariant registry

- **Requirements:** BD-10, DT-06, DT-07
- **Depends on:** none
- **Files:** packages/discovery/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** planned

### DSTRAT-03 Multi-user, async and differential scenarios

- **Requirements:** BD-11, BD-12, BD-13, DT-08, DT-09, DT-10
- **Depends on:** DSTRAT-02
- **Files:** packages/discovery/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** planned

### DSTRAT-04 Coverage prioritisation and classification

- **Requirements:** BD-14, BD-15, DT-11, DT-03, DT-12, DT-14
- **Depends on:** DSTRAT-01
- **Files:** packages/discovery/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** planned

### DSTRAT-05 Cross-profile conformance

- **Requirements:** BD-23, DT-17
- **Depends on:** DSTRAT-03, DSTRAT-04
- **Files:** packages/discovery/
- **Verify:** `uv run python -m pytest packages/discovery -q`
- **Status:** planned
