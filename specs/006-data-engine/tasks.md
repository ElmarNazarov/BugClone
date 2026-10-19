---
feature: 006-data-engine
---

# Tasks: Constraint graph, reduction and synthetic data engine

## Tasks

### DATA-01 PostgreSQL introspection

- **Requirements:** FR-27, T-07
- **Depends on:** none
- **Files:** adapters/datastores/
- **Verify:** `uv run python -m pytest adapters/datastores -m docker -q`
- **Status:** planned

### DATA-02 Constraint graph and closure

- **Requirements:** FR-28, NFR-09, T-07
- **Depends on:** DATA-01
- **Files:** packages/engine-rs/
- **Verify:** `cargo test --manifest-path packages/engine-rs/Cargo.toml`
- **Status:** planned

### DATA-03 Dependency-aware reduction

- **Requirements:** FR-29, NFR-11, T-08
- **Depends on:** DATA-02
- **Files:** packages/engine-rs/, packages/engine-bridge/
- **Verify:** `cargo test --manifest-path packages/engine-rs/Cargo.toml`
- **Status:** planned

### DATA-04 Seeded synthetic generation

- **Requirements:** FR-30, FR-32, G-04, T-09, T-07, T-08
- **Depends on:** DATA-02
- **Files:** packages/engine-rs/
- **Verify:** `cargo test --manifest-path packages/engine-rs/Cargo.toml`
- **Status:** planned

### DATA-05 Candidate loop and content addressing

- **Requirements:** FR-31, NFR-16, T-07, T-13, T-19
- **Depends on:** DATA-03, DATA-04
- **Files:** workers/orchestrator/, packages/engine-bridge/
- **Verify:** `uv run python -m pytest workers/orchestrator packages/engine-bridge -q`
- **Status:** planned

### DATA-06 Sanitization, leakage gates and data modes

- **Requirements:** FR-33, FR-34, T-10
- **Depends on:** DATA-04
- **Files:** packages/privacy/
- **Verify:** `uv run python -m pytest packages/privacy tests/security -q`
- **Status:** planned

### DATA-07 Dataset report

- **Requirements:** FR-35, T-08
- **Depends on:** DATA-05
- **Files:** workers/orchestrator/
- **Verify:** `uv run python -m pytest workers/orchestrator -q`
- **Status:** planned
