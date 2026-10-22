---
feature: 016-adapters-multistore
---

# Tasks: Generalized adapter system and multi-store reconstruction

## Tasks

### ADAPT-01 Adapter contracts and conformance suite

- **Requirements:** FP-01, FT-01
- **Depends on:** none
- **Files:** packages/adapter-sdk/
- **Verify:** `uv run python -m pytest packages/adapter-sdk -q`
- **Status:** planned

### ADAPT-02 Framework templates

- **Requirements:** FP-02, FT-01
- **Depends on:** ADAPT-01
- **Files:** adapters/apps/, examples/
- **Verify:** `uv run python -m pytest adapters/apps -m docker -q`
- **Status:** planned

### ADAPT-03 MySQL, SQLite and MongoDB adapters

- **Requirements:** FP-03, FP-04, FP-05, FT-02, FT-03
- **Depends on:** ADAPT-01
- **Files:** adapters/datastores/
- **Verify:** `uv run python -m pytest adapters/datastores -m docker -q`
- **Status:** planned

### ADAPT-04 Composite multi-store datasets

- **Requirements:** FP-06, FT-04
- **Depends on:** ADAPT-03
- **Files:** adapters/datastores/, packages/engine-rs/
- **Verify:** `uv run python -m pytest tests/integration -m docker -q`
- **Status:** planned
