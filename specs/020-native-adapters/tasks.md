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
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `adapters/devices/tests/test_devices_android.py::test_preflight_is_blocked_with_remediation_on_a_host_without_sdk`; details in [analyze.md](analyze.md)

### NATIVE-02 iOS simulator adapter

- **Requirements:** FP-19, FT-15
- **Depends on:** none
- **Files:** adapters/devices/
- **Verify:** `uv run python -m pytest adapters/devices -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `adapters/devices/tests/test_devices_ios.py::test_non_macos_host_is_blocked_with_remediation`; details in [analyze.md](analyze.md)

### NATIVE-03 Electron adapter

- **Requirements:** FP-20, FT-16
- **Depends on:** none
- **Files:** adapters/devices/
- **Verify:** `uv run python -m pytest adapters/devices -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `adapters/devices/tests/test_devices_electron.py::test_preflight_reports_node_binary_display_and_mode`; details in [analyze.md](analyze.md)

### NATIVE-04 Multi-runtime capsule

- **Requirements:** FP-28, FT-24
- **Depends on:** NATIVE-01, NATIVE-03
- **Files:** packages/capsule/
- **Verify:** `uv run python -m pytest packages/capsule -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/capsule/tests/test_manifest_extensions.py::test_the_manifest_carries_portability_the_negative_oracle_and_experiments`; details in [analyze.md](analyze.md)
