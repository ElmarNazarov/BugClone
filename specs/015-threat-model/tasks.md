---
feature: 015-threat-model
---

# Tasks: Threat model mitigations and security negative tests

## Tasks

### THREAT-01 Prompt-injection and tool policy

- **Requirements:** TH-01, TH-16, TH-17, T-04, T-05, T-11, T-13, T-14
- **Depends on:** none
- **Files:** packages/analysis/, packages/oracle/, workers/runner-launcher/tests/test_policy.py
- **Verify:** `uv run python -m pytest tests/security -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/analysis/tests/test_analysis_injection.py::test_detect_injection_flags`; details in [analyze.md](analyze.md)

### THREAT-02 Build and runtime isolation threats

- **Requirements:** TH-02, TH-03, TH-08, TH-09, TH-14, T-31, T-05, T-06, T-22, T-27, T-25
- **Depends on:** none
- **Files:** workers/runner-launcher/, workers/orchestrator/tests/test_durability.py, apps/api/tests/test_data_governance.py, adapters/llm/tests/test_llm_structured.py, adapters/dependencies/tests/test_deps_policy.py
- **Verify:** `uv run python -m pytest tests/security -m docker -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/runner-launcher/tests/test_compile_manifest.py::test_service_violations`; details in [analyze.md](analyze.md)

### THREAT-03 Exfiltration and secret leakage

- **Requirements:** TH-04, TH-05, TH-13, T-06, T-10
- **Depends on:** none
- **Files:** packages/privacy/, infrastructure/, workers/runner-launcher/tests/test_compile_manifest.py
- **Verify:** `uv run python -m pytest tests/security packages/privacy -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/runner-launcher/tests/test_compile_manifest.py::test_execution_egress_needs_approval_and_public_targets`; details in [analyze.md](analyze.md)

### THREAT-04 Malformed input and tampering

- **Requirements:** TH-06, TH-12, T-02, T-16, T-24
- **Depends on:** none
- **Files:** packages/artifact-store/, packages/capsule/
- **Verify:** `uv run python -m pytest tests/security -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/capsule/tests/test_inspect.py::test_unsafe_entry_names_rejected`; details in [analyze.md](analyze.md)

### THREAT-05 Isolation, approvals and remote MCP

- **Requirements:** TH-07, TH-11, TH-15, T-01, T-23, T-21, T-29
- **Depends on:** none
- **Files:** apps/api/, mcp/server/
- **Verify:** `uv run python -m pytest tests/security -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `mcp/server/tests/test_http_transport.py::test_sessions_are_bound_to_the_authenticated_principal`; details in [analyze.md](analyze.md)

### THREAT-06 Supply chain controls

- **Requirements:** TH-10
- **Depends on:** none
- **Files:** .github/workflows/, scripts/dev/, tests/contract/test_dev_scripts.py
- **Verify:** `uv run python scripts/dev/release_dry_run.py`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `tests/contract/test_dev_scripts.py::test_image_build_dry_run_lists_commands_and_never_pushes`; details in [analyze.md](analyze.md)
