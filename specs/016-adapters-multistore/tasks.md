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
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/open-tasks-013-022-2026-12-21.md), e.g. `packages/adapter-sdk/tests/test_app_manifest.py::test_corrupt_and_hostile_yaml_is_corrupt_artifact`; details in [analyze.md](analyze.md)

### ADAPT-02 Framework templates

- **Requirements:** FP-02, FT-01
- **Depends on:** ADAPT-01
- **Files:** adapters/apps/, examples/
- **Verify:** `uv run python -m pytest adapters/apps -m docker -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/open-tasks-013-022-2026-12-21.md), e.g. `adapters/apps/tests/test_detection.py::test_demo_manifest_selects_adapter`; details in [analyze.md](analyze.md)

### ADAPT-03 MySQL, SQLite and MongoDB adapters

- **Requirements:** FP-03, FP-04, FP-05, FT-02, FT-03
- **Depends on:** ADAPT-01
- **Files:** adapters/datastores/
- **Verify:** `uv run python -m pytest adapters/datastores -m docker -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/open-tasks-013-022-2026-12-21.md), e.g. `adapters/datastores/tests/test_mysql_unit.py::test_recorded_introspection`; details in [analyze.md](analyze.md)

### ADAPT-04 Composite multi-store datasets

- **Requirements:** FP-06, FT-04
- **Depends on:** ADAPT-03
- **Files:** adapters/datastores/, packages/domain/
- **Verify:** `uv run python -m pytest adapters/datastores/tests/test_composite_unit.py adapters/datastores/tests/test_docker_composite.py packages/domain/tests/test_logical_entity_map.py -q`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: FP-06, FT-04 (run recorded in docs/evidence/open-tasks-013-022-2026-12-21.md); see [analyze.md](analyze.md)
