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
- **Status:** planned

### NATIVE-02 iOS simulator adapter

- **Requirements:** FP-19, FT-15
- **Depends on:** none
- **Files:** adapters/devices/
- **Verify:** `uv run python -m pytest adapters/devices -q`
- **Status:** planned

### NATIVE-03 Electron adapter

- **Requirements:** FP-20, FT-16
- **Depends on:** none
- **Files:** adapters/devices/
- **Verify:** `uv run python -m pytest adapters/devices -q`
- **Status:** planned

### NATIVE-04 Multi-runtime capsule

- **Requirements:** FP-28, FT-24
- **Depends on:** NATIVE-01, NATIVE-03
- **Files:** packages/capsule/
- **Verify:** `uv run python -m pytest packages/capsule -q`
- **Status:** planned
