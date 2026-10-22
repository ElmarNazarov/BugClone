---
feature: 012-release-docs-extensibility
---

# Tasks: Documentation, demos, packages and adapter extensibility

## Tasks

### REL-01 Documentation set and compatibility matrix

- **Requirements:** FR-48, NFR-28, G-08, T-30, T-32
- **Depends on:** none
- **Files:** docs/
- **Verify:** `uv run python scripts/dev/docs_check.py`
- **Status:** in_progress

### REL-02 Adapter protocol and SDK

- **Requirements:** FR-49
- **Depends on:** none
- **Files:** packages/adapter-sdk/
- **Verify:** `uv run python -m pytest packages/adapter-sdk -q`
- **Status:** planned

### REL-03 Release dry run, SBOM inventory and scans

- **Requirements:** NFR-26
- **Depends on:** none
- **Files:** scripts/dev/release_dry_run.py, .github/workflows/
- **Verify:** `uv run python scripts/dev/release_dry_run.py`
- **Status:** in_progress

### REL-04 Licensing and demo data audit

- **Requirements:** NFR-29, NFR-30
- **Depends on:** none
- **Files:** examples/, docs/
- **Verify:** `uv run python scripts/dev/release_dry_run.py`
- **Status:** planned
