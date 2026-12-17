---
feature: 020-native-adapters
title: "Native application adapters (Android, iOS, Electron)"
status: implemented
master_revision: 2.2-draft
task_prefix: NATIVE
requirements: [FP-18, FP-19, FP-20, FP-28]
acceptance: [FT-14, FT-15, FT-16, FT-24]
stages: [22, 28, 29]
---

# Feature specification: Native application adapters (Android, iOS, Electron)

Master sources: §19.3, §19.7. Code: `adapters/devices`, `packages/capsule`, `examples`.

## Summary

Adds Android emulator, iOS simulator (authorized macOS worker) and Electron adapters, and extends capsules to multi-runtime replay.

## Scope

**In scope**

- Android (FP-18)
- iOS (FP-19)
- Electron (FP-20)
- Multi-runtime capsule (FP-28)

**Out of scope**

- Physical device farms

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| FP-18 | Android emulator runtime adapter | §19.3 | full | test |
| FP-19 | iOS simulator adapter on an authorized macOS worker | §19.3 | full | test |
| FP-20 | Electron runtime adapter in an isolated Linux session | §19.3 | full | test |
| FP-28 | Portable multi-runtime capsule | §19.3 | full | test |

## Scenarios

### S1. Unsupported host (FP-19, FT-15)

- **Given** a Linux host
- **When** an iOS case is requested
- **Then** it is BLOCKED with remediation

### S2. Electron isolation (FP-20, FT-16)

- **Given** an Electron app
- **When** it runs
- **Then** userData is fresh, network restricted and cleanup complete

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (FT-14; verifies FP-18): Android clean emulator case with negative control and no residual app data.
2. **AC-2** (FT-15; verifies FP-19): iOS clean simulator case on an authorized Mac profile; unsupported host blocked.
3. **AC-3** (FT-16; verifies FP-20): Electron isolated profile with fresh userData, restricted network and cleanup.
4. **AC-4** (FT-24; verifies FP-28): Offline replay of a multi-store/event/device capsule on a compatible clean host.

## Non-goals

- No jailbroken or rooted device requirements.

## Clarifications

- **Q:** Android SDK on host?
  **A:** Required only for the device worker; absence yields BLOCKED.
