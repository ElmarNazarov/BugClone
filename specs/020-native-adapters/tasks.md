---
feature: 020-native-adapters
---

# Tasks: Native application adapters (Android, iOS, Electron)

## Tasks

### NATIVE-01 Android emulator adapter

- **Requirements:** FP-18, FT-14
- **Depends on:** none
- **Files:** adapters/devices/
- **Verify:** `uv run python -m pytest adapters/devices -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/sdd-workflow-review-2026-12-24.md), e.g. `adapters/devices/tests/test_devices_android.py::test_preflight_is_blocked_with_remediation_on_a_host_without_sdk`; details in [analyze.md](analyze.md)

### NATIVE-02 iOS simulator adapter

- **Requirements:** FP-19, FT-15
- **Depends on:** none
- **Files:** adapters/devices/
- **Verify:** `uv run python -m pytest adapters/devices -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/sdd-workflow-review-2026-12-24.md), e.g. `adapters/devices/tests/test_devices_ios.py::test_non_macos_host_is_blocked_with_remediation`; details in [analyze.md](analyze.md)

### NATIVE-03 Electron adapter

- **Requirements:** FP-20, FT-16
- **Depends on:** none
- **Files:** adapters/devices/
- **Verify:** `uv run python -m pytest adapters/devices -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/sdd-workflow-review-2026-12-24.md), e.g. `adapters/devices/tests/test_devices_electron.py::test_preflight_reports_node_binary_display_and_mode`; details in [analyze.md](analyze.md)

### NATIVE-04 Multi-runtime capsule

- **Requirements:** FP-28, FT-24
- **Depends on:** NATIVE-01, NATIVE-03
- **Files:** packages/capsule/
- **Verify:** `uv run python -m pytest packages/capsule -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/sdd-workflow-review-2026-12-24.md), e.g. `packages/capsule/tests/test_manifest_extensions.py::test_the_manifest_carries_portability_the_negative_oracle_and_experiments`; details in [analyze.md](analyze.md)

### NATIVE-05 Native cases through the product: device plans, capsules and offline replay

- **Requirements:** FP-18, FP-19, FP-20, FT-14, FT-15, FT-16, FT-24
- **Depends on:** NATIVE-01, NATIVE-02, NATIVE-03, NATIVE-04
- **Files:** packages/domain/, apps/api/, workers/orchestrator/, adapters/devices/, packages/capsule/, scripts/demo/, .github/workflows/demo-native.yml
- **Verify:** `uv run python -m pytest workers/orchestrator/tests/test_device_runs.py adapters/devices/tests/test_devices_target.py packages/domain/tests/test_device_target_plan.py -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/sdd-workflow-review-2026-12-24.md), e.g. `adapters/devices/tests/test_devices_android.py::test_preflight_is_blocked_with_remediation_on_a_host_without_sdk`; details in [analyze.md](analyze.md)
