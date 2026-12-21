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
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/fp-06-orchestrator-barrier-2026-12-22.md), e.g. `packages/adapter-sdk/tests/test_app_manifest.py::test_corrupt_and_hostile_yaml_is_corrupt_artifact`; details in [analyze.md](analyze.md)

### ADAPT-02 Framework templates

- **Requirements:** FP-02, FT-01
- **Depends on:** ADAPT-01
- **Files:** adapters/apps/, examples/
- **Verify:** `uv run python -m pytest adapters/apps -m docker -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/fp-06-orchestrator-barrier-2026-12-22.md), e.g. `adapters/apps/tests/test_detection.py::test_demo_manifest_selects_adapter`; details in [analyze.md](analyze.md)

### ADAPT-03 MySQL, SQLite and MongoDB adapters

- **Requirements:** FP-03, FP-04, FP-05, FT-02, FT-03
- **Depends on:** ADAPT-01
- **Files:** adapters/datastores/
- **Verify:** `uv run python -m pytest adapters/datastores -m docker -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/fp-06-orchestrator-barrier-2026-12-22.md), e.g. `adapters/datastores/tests/test_docker_mysql.py::test_introspection_matches_recorded_structure`; details in [analyze.md](analyze.md)

### ADAPT-04 Composite multi-store datasets

- **Requirements:** FP-06, FT-04
- **Depends on:** ADAPT-03
- **Files:** adapters/datastores/, packages/domain/
- **Verify:** `uv run python -m pytest adapters/datastores/tests/test_composite_unit.py adapters/datastores/tests/test_docker_composite.py packages/domain/tests/test_logical_entity_map.py -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/fp-06-orchestrator-barrier-2026-12-22.md), e.g. `packages/domain/tests/test_composite_app_spec.py::test_app_spec_declares_a_composite_dataset_and_keeps_old_hashes`; details in [analyze.md](analyze.md)

### ADAPT-05 Composite dataset in the reproduction path

- **Requirements:** FP-06, FT-04
- **Depends on:** ADAPT-04
- **Files:** packages/domain/, packages/adapter-sdk/, workers/runner-launcher/, workers/orchestrator/, adapters/dependencies/, adapters/datastores/tests/test_docker_composite_redis.py
- **Verify:** `uv run python -m pytest workers/orchestrator/tests/test_composite_restore.py workers/runner-launcher/tests/test_composite_runner.py adapters/dependencies/tests/test_redis_composite.py packages/domain/tests/test_composite_app_spec.py -q` and the Docker test `workers/orchestrator/tests/test_composite_docker.py`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/fp-06-orchestrator-barrier-2026-12-22.md), e.g. `workers/runner-launcher/tests/test_composite_runner.py::test_compiler_holds_every_service_that_is_not_a_composite_store`; details in [analyze.md](analyze.md)
