---
feature: 014-quality-attributes
---

# Tasks: Non-functional quality attributes and measurements

## Tasks

### NFRQ-01 Reference host profile and capacity checks

- **Requirements:** NFR-01, NFR-09
- **Depends on:** none
- **Files:** benchmarks/runner/, apps/cli/
- **Verify:** `uv run python -m pytest benchmarks/runner -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/cli/tests/test_cli_local.py::test_doctor_reports_capabilities_without_secrets`; details in [analyze.md](analyze.md)

### NFRQ-02 Latency and throughput benchmarks

- **Requirements:** NFR-02, NFR-03, NFR-04, NFR-05
- **Depends on:** NFRQ-01
- **Files:** benchmarks/runner/, apps/api/tests/test_runs.py
- **Verify:** `uv run python -m pytest benchmarks/runner -m slow -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `benchmarks/runner/tests/test_nfr.py::test_latency_percentiles_interpolate_linearly`; details in [analyze.md](analyze.md)

### NFRQ-03 Limits and budgets verification

- **Requirements:** NFR-06, NFR-07, NFR-08, NFR-10, NFR-14, T-22, T-02, T-27
- **Depends on:** none
- **Files:** apps/api/tests/, workers/orchestrator/tests/, benchmarks/runner/tests/, tests/contract/, workers/runner-launcher/tests/, adapters/apps/tests/, apps/cli/tests/, adapters/llm/tests/, packages/analysis/tests/, workers/media-worker/tests/, packages/privacy/tests/, packages/artifact-store/tests/, packages/capsule/tests/, packages/domain/tests/, packages/sdk-python/tests/, tests/e2e/, mcp/server/tests/, packages/adapter-sdk/tests/, packages/oracle/tests/, packages/browser-runner/, adapters/integrations/tests/
- **Verify:** `uv run python -m pytest tests/integration -m docker -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/runner-launcher/tests/test_compile_manifest.py::test_manifest_has_limits_labels_and_expiry`; details in [analyze.md](analyze.md)

### NFRQ-04 Engine performance comparison

- **Requirements:** NFR-11
- **Depends on:** NFRQ-01
- **Files:** benchmarks/runner/, packages/engine-rs/
- **Verify:** `uv run python -m pytest benchmarks/runner -m slow -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `benchmarks/runner/tests/test_grading_gates.py::test_engine_gate_ignores_quick_and_container_measurements`; details in [analyze.md](analyze.md)

### NFRQ-05 Reliability drills

- **Requirements:** NFR-12, NFR-13, NFR-15, NFR-16, NFR-17, NFR-19, T-19, T-22, T-20, T-28
- **Depends on:** none
- **Files:** apps/api/tests/, workers/orchestrator/tests/, benchmarks/runner/tests/, tests/contract/, packages/artifact-store/tests/, packages/sdk-python/tests/, workers/runner-launcher/tests/, adapters/apps/tests/, apps/cli/tests/, tests/e2e/, packages/engine-rs/, packages/engine-bridge/tests/, adapters/datastores/tests/, packages/privacy/tests/, adapters/llm/tests/, packages/capsule/tests/, mcp/server/tests/, packages/adapter-sdk/tests/, packages/domain/tests/, workers/media-worker/tests/, apps/web/, apps/capture-extension/, packages/sdk-typescript/, adapters/integrations/tests/
- **Verify:** `uv run python -m pytest tests/reliability -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/orchestrator/tests/test_cli.py::test_temporal_worker_reports_blocked_with_remediation_when_temporalio_is_missing`; details in [analyze.md](analyze.md)

### NFRQ-06 Integrity and compatibility

- **Requirements:** NFR-18, NFR-20, NFR-21, NFR-22, T-24, T-29, T-11, T-12, T-14
- **Depends on:** none
- **Files:** tests/contract/, apps/api/tests/, workers/orchestrator/tests/, benchmarks/runner/tests/, workers/media-worker/tests/, packages/privacy/tests/, packages/artifact-store/tests/, packages/analysis/tests/, packages/domain/tests/, workers/runner-launcher/tests/, packages/capsule/tests/, apps/cli/tests/, tests/e2e/, adapters/integrations/tests/, packages/oracle/tests/, packages/browser-runner/, adapters/apps/tests/, mcp/server/tests/, packages/sdk-python/tests/, adapters/dependencies/tests/, packages/engine-bridge/tests/
- **Verify:** `uv run python -m pytest tests/contract -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/runner-launcher/tests/test_docker_integration.py::test_collect_logs_is_bounded`; details in [analyze.md](analyze.md)

### NFRQ-07 Security and privacy proofs

- **Requirements:** NFR-23, NFR-24, NFR-25, NFR-26, T-06, T-10, T-01, T-25
- **Depends on:** none
- **Files:** apps/api/tests/, workers/orchestrator/tests/, benchmarks/runner/tests/, tests/contract/, workers/runner-launcher/tests/, adapters/apps/tests/, workers/media-worker/tests/, packages/privacy/tests/, packages/artifact-store/tests/, packages/analysis/tests/, apps/cli/tests/, mcp/server/tests/, packages/sdk-python/tests/, packages/domain/tests/, packages/sdk-typescript/tests/, packages/adapter-sdk/tests/, tests/e2e/, adapters/integrations/tests/, packages/capsule/tests/, adapters/dependencies/tests/, apps/web/, apps/capture-extension/, packages/sdk-typescript/, packages/engine-rs/, packages/engine-bridge/tests/, adapters/datastores/tests/, adapters/llm/tests/
- **Verify:** `uv run python -m pytest tests/security -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/runner-launcher/tests/test_docker_integration.py::test_no_egress_from_sandbox`; details in [analyze.md](analyze.md)

### NFRQ-08 Accessibility, localisation, demo data and licensing

- **Requirements:** NFR-27, NFR-28, NFR-29, NFR-30, T-26
- **Depends on:** none
- **Files:** apps/web/, docs/, examples/, tests/contract/test_license_audit.py
- **Verify:** `uv run python scripts/dev/release_dry_run.py`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/web/src/features/runs/runs.test.tsx:129 [FR-39] [NFR-27] a run waiting for input is resumed with an audited reason`; details in [analyze.md](analyze.md)
