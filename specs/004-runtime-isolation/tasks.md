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
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/runner-launcher/tests/test_policy.py::test_service_level_denials`; details in [analyze.md](analyze.md)

### RUNTIME-02 Compose policy compiler

- **Requirements:** FR-11, T-05, T-31
- **Depends on:** RUNTIME-01
- **Files:** workers/runner-launcher/
- **Verify:** `uv run python -m pytest workers/runner-launcher tests/security -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/runner-launcher/tests/test_compile_manifest.py::test_manifest_has_limits_labels_and_expiry`; details in [analyze.md](analyze.md)

### RUNTIME-03 Isolated networks, storage and phase separation

- **Requirements:** FR-12, FR-13, NFR-23, T-06, T-22, T-31
- **Depends on:** RUNTIME-02
- **Files:** workers/runner-launcher/
- **Verify:** `uv run python -m pytest tests/integration -m docker -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/runner-launcher/tests/test_demo_integration.py::test_demo_reproduces_and_patch_passes`; details in [analyze.md](analyze.md)

### RUNTIME-04 Startup monitor and healthchecks

- **Requirements:** FR-14, T-11
- **Depends on:** RUNTIME-03
- **Files:** workers/runner-launcher/
- **Verify:** `uv run python -m pytest workers/runner-launcher -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/runner-launcher/tests/test_demo_integration.py::test_demo_reproduces_and_patch_passes`; details in [analyze.md](analyze.md)

### RUNTIME-05 HTTP mocks for external dependencies

- **Requirements:** FR-15, T-06
- **Depends on:** RUNTIME-03
- **Files:** adapters/dependencies/
- **Verify:** `uv run python -m pytest adapters/dependencies -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `adapters/dependencies/tests/test_deps_http_stub.py::test_stateful_payment_scenario_and_sequences`; details in [analyze.md](analyze.md)

### RUNTIME-06 Limits, cancellation, cleanup and reaper

- **Requirements:** FR-16, NFR-06, NFR-13, G-07, T-22, T-21, T-25
- **Depends on:** RUNTIME-03
- **Files:** workers/runner-launcher/, apps/api/tests/test_approvals.py, apps/api/tests/test_data_governance.py
- **Verify:** `uv run python -m pytest tests/integration -m docker -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/runner-launcher/tests/test_docker_integration.py::test_isolation_cleanup_and_reaper`; details in [analyze.md](analyze.md)

### RUNTIME-07 Ready snapshot pinning

- **Requirements:** FR-17, T-16, T-17, T-24, T-32
- **Depends on:** RUNTIME-04
- **Files:** workers/runner-launcher/, packages/domain/, workers/orchestrator/tests/test_portable_replay.py, packages/capsule/tests/test_build.py
- **Verify:** `uv run python -m pytest workers/runner-launcher -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/runner-launcher/tests/test_compile_manifest.py::test_manifest_id_is_deterministic`; details in [analyze.md](analyze.md)

### RUNTIME-08 extra_hosts mapping form checked like the list form

- **Requirements:** FR-11, T-05, TH-03
- **Depends on:** RUNTIME-03
- **Files:** workers/runner-launcher/
- **Verify:** `uv run python -m pytest workers/runner-launcher -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/section-17-followup-2026-12-22.md), e.g. `workers/runner-launcher/tests/test_policy_deny_branches.py::test_extra_hosts_dict_key_host_docker_internal_matches_list_form`; details in [analyze.md](analyze.md)
