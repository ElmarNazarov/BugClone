---
feature: 004-runtime-isolation
---

# Tasks: App runtime, launch policy and sandbox isolation

## Tasks

### RUNTIME-01 AppSpec derivation and approval preview

- **Requirements:** FR-10, G-02, T-05, T-31
- **Depends on:** none
- **Files:** adapters/apps/, workers/runner-launcher/
- **Verify:** `uv run python -m pytest adapters/apps workers/runner-launcher -q`
- **Status:** planned

### RUNTIME-02 Compose policy compiler

- **Requirements:** FR-11, T-05, T-31
- **Depends on:** RUNTIME-01
- **Files:** workers/runner-launcher/
- **Verify:** `uv run python -m pytest workers/runner-launcher tests/security -q`
- **Status:** planned

### RUNTIME-03 Isolated networks, storage and phase separation

- **Requirements:** FR-12, FR-13, NFR-23, T-06, T-22, T-31
- **Depends on:** RUNTIME-02
- **Files:** workers/runner-launcher/
- **Verify:** `uv run python -m pytest tests/integration -m docker -q`
- **Status:** planned

### RUNTIME-04 Startup monitor and healthchecks

- **Requirements:** FR-14, T-11
- **Depends on:** RUNTIME-03
- **Files:** workers/runner-launcher/
- **Verify:** `uv run python -m pytest workers/runner-launcher -q`
- **Status:** planned

### RUNTIME-05 HTTP mocks for external dependencies

- **Requirements:** FR-15, T-06
- **Depends on:** RUNTIME-03
- **Files:** adapters/dependencies/
- **Verify:** `uv run python -m pytest adapters/dependencies -q`
- **Status:** planned

### RUNTIME-06 Limits, cancellation, cleanup and reaper

- **Requirements:** FR-16, NFR-06, NFR-13, G-07, T-22, T-21, T-25
- **Depends on:** RUNTIME-03
- **Files:** workers/runner-launcher/
- **Verify:** `uv run python -m pytest tests/integration -m docker -q`
- **Status:** planned

### RUNTIME-07 Ready snapshot pinning

- **Requirements:** FR-17, T-16, T-17, T-24, T-32
- **Depends on:** RUNTIME-04
- **Files:** workers/runner-launcher/, packages/domain/
- **Verify:** `uv run python -m pytest workers/runner-launcher -q`
- **Status:** planned
