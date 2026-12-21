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
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/open-tasks-006-012-2026-12-21.md), e.g. `adapters/datastores/tests/test_postgres_unit.py::test_adapter_satisfies_protocol_and_query_is_one_select`; details in [analyze.md](analyze.md)

### DATA-02 Constraint graph and closure

- **Requirements:** FR-28, NFR-09, T-07
- **Depends on:** DATA-01
- **Files:** packages/engine-rs/
- **Verify:** `cargo test --manifest-path packages/engine-rs/Cargo.toml`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/open-tasks-006-012-2026-12-21.md), e.g. `packages/engine-rs/crates/constraints/tests/properties.rs::tarjan_equals_mutual_reachability`; details in [analyze.md](analyze.md)

### DATA-03 Dependency-aware reduction

- **Requirements:** FR-29, NFR-11, T-08
- **Depends on:** DATA-02
- **Files:** packages/engine-rs/, packages/engine-bridge/
- **Verify:** `cargo test --manifest-path packages/engine-rs/Cargo.toml`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/open-tasks-006-012-2026-12-21.md), e.g. `packages/engine-rs/crates/reducer/tests/properties.rs::row_pass_after_attribute_changes_tests_single_removals_only`; details in [analyze.md](analyze.md)

### DATA-04 Seeded synthetic generation

- **Requirements:** FR-30, FR-32, G-04, T-09, T-07, T-08
- **Depends on:** DATA-02
- **Files:** packages/engine-rs/
- **Verify:** `cargo test --manifest-path packages/engine-rs/Cargo.toml`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/open-tasks-006-012-2026-12-21.md), e.g. `packages/engine-rs/crates/synthesis/tests/generate.rs::targeted_satisfies_predicates_and_constraints`; details in [analyze.md](analyze.md)

### DATA-05 Candidate loop and content addressing

- **Requirements:** FR-31, NFR-16, T-07, T-13, T-19
- **Depends on:** DATA-03, DATA-04
- **Files:** workers/orchestrator/, packages/engine-bridge/
- **Verify:** `uv run python -m pytest workers/orchestrator packages/engine-bridge -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/open-tasks-006-012-2026-12-21.md), e.g. `packages/engine-bridge/tests/test_client.py::test_round_trip_preserves_payload_and_protocol`; details in [analyze.md](analyze.md)

### DATA-06 Sanitization, leakage gates and data modes

- **Requirements:** FR-33, FR-34, T-10
- **Depends on:** DATA-04
- **Files:** packages/privacy/, workers/orchestrator/src/bugclone_orchestrator/workflow/reproduce.py
- **Verify:** `uv run python -m pytest packages/privacy tests/security -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/open-tasks-006-012-2026-12-21.md), e.g. `workers/orchestrator/tests/test_fix_proposals.py::test_privacy_inputs_are_derived_from_case_material_and_sensitive_columns`; details in [analyze.md](analyze.md)

### DATA-07 Dataset report

- **Requirements:** FR-35, T-08
- **Depends on:** DATA-05
- **Files:** workers/orchestrator/
- **Verify:** `uv run python -m pytest workers/orchestrator -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/open-tasks-006-012-2026-12-21.md), e.g. `workers/orchestrator/tests/test_dataset_report.py::test_the_dataset_report_states_counts_iterations_cache_hits_coverage_and_limitations`; details in [analyze.md](analyze.md)
