---
feature: 012-release-docs-extensibility
---

# Tasks: Documentation, demos, packages and adapter extensibility

## Tasks

### REL-01 Documentation set and compatibility matrix

- **Requirements:** FR-48, NFR-28, G-08, T-30, T-32
- **Depends on:** none
- **Files:** docs/, scripts/dev/docs_check.py, tests/contract/test_dev_scripts.py, tests/e2e/test_stack_tooling.py, packages/capsule/src/bugclone_capsule/readme.py
- **Verify:** `uv run python scripts/dev/docs_check.py`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `tests/contract/test_dev_scripts.py::test_rust_tests_skip_without_engine_sources`; details in [analyze.md](analyze.md)

### REL-02 Adapter protocol and SDK

- **Requirements:** FR-49
- **Depends on:** none
- **Files:** packages/adapter-sdk/
- **Verify:** `uv run python -m pytest packages/adapter-sdk -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/adapter-sdk/tests/test_app_manifest.py::test_unsupported_schema_version_is_schema_mismatch`; details in [analyze.md](analyze.md)

### REL-03 Release dry run, SBOM inventory and scans

- **Requirements:** NFR-26
- **Depends on:** none
- **Files:** scripts/dev/release_dry_run.py, .github/workflows/
- **Verify:** `uv run python scripts/dev/release_dry_run.py`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: NFR-26 (run recorded in docs/evidence/final-task-derivation-2026-12-22.md); see [analyze.md](analyze.md)

### REL-04 Licensing and demo data audit

- **Requirements:** NFR-29, NFR-30
- **Depends on:** none
- **Files:** examples/, docs/
- **Verify:** `uv run python scripts/dev/release_dry_run.py`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: NFR-30 (run recorded in docs/evidence/final-task-derivation-2026-12-22.md); see [analyze.md](analyze.md)
