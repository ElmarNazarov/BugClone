---
feature: 007-capsule-replay
title: "Portable Bug Capsule and model-free replay"
status: implemented
master_revision: 2.2-draft
task_prefix: CAPSULE
requirements: [G-05, FR-36, FR-37, FR-38, NFR-10, NFR-20]
acceptance: [T-16, T-17, T-18, T-24, T-29, T-32]
stages: [0, 2, 4, 5, 8, 9, 10, 11, 14, 15, 16]
---

# Feature specification: Portable Bug Capsule and model-free replay

Master sources: §2.1, §4.5, §13.1, §13.2, §14.4. Code: `packages/capsule`, `apps/cli`, `workers/orchestrator`, `examples`.

## Summary

Packages a verified reproduction into a portable Bug Capsule (`.bcz`) with a signed, hash-verified manifest and replays it independently and without any language model, refusing tampered, incompatible or source-less capsules with actionable errors.

## Scope

**In scope**

- Capsule layout, manifest, safe paths and hashes (FR-36, ADR 0008)
- Model-free replay with pinned dependencies (FR-37) and the reproduction report/README (FR-38)
- Payload cap (NFR-10) and mismatch detection preventing silent verified replay (NFR-20)

**Out of scope**

- Multi-runtime and device capsules (features 020 and 026)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| G-05 | Deterministic independent replay without an LLM from a confirmed capsule | §2.1 | core | test, demo |
| FR-36 | Portable Bug Capsule with verified manifest and hashes, without restricted data or real secrets | §4.5 | core | test |
| FR-37 | Independent replay from a capsule with pinned dependencies and no AI | §4.5 | core | test |
| FR-38 | Persisted evidence, reproduction report, generated tests and README bound to run IDs | §4.5 | core | test |
| NFR-10 | Capsule non-source payload cap of 250 MiB by default | §13.1 | core | test |
| NFR-20 | Fixture, plan or version mismatch prevents silent verified replay | §13.2 | core | test |

## Scenarios

### S1. Tampered capsule (FR-36, T-16)

- **Given** a capsule with a modified file
- **When** `bugclone capsule inspect` runs
- **Then** it refuses before execution and names the hash mismatch

### S2. Fresh replay (FR-37, T-17)

- **Given** a fresh clone without model credentials
- **When** `bugclone replay` runs
- **Then** the bug reproduces and JSON output is emitted

### S3. Source reference (FR-37, T-32)

- **Given** a SOURCE_REFERENCE capsule
- **When** the approved source is absent
- **Then** replay refuses with remediation

### S4. Wrong source revision (FR-37, NFR-20, T-32)

- **Given** a SOURCE_REFERENCE or SOURCE_INCLUDED capsule and a local source directory of another revision
- **When** `bugclone replay --source DIR` runs
- **Then** it refuses before any command (`SOURCE_MISMATCH`, exit code 14) and names the mismatch

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (T-16; verifies FR-36): Tampered capsule file/hash or path traversal is refused by inspect/replay before execution.
2. **AC-2** (T-17; verifies G-05, FR-37, FR-38): Fresh-clone replay from a capsule without model credentials reproduces the bug with JSON output.
3. **AC-3** (T-18; verifies FR-38): Known-good patch vs old baseline: old fails, new passes, control passes -> VERIFIED_ON_PATCH.
4. **AC-4** (T-24; verifies FR-37, NFR-20): Replay on a clean host with a documented dependency mismatch gives an actionable error, not simulated success.
5. **AC-5** (T-29; verifies NFR-20): Source or manifest revision change after approval invalidates the old approval.
6. **AC-6** (T-32; verifies G-05, FR-36, FR-37): SOURCE_INCLUDED replays offline with cached deps; SOURCE_REFERENCE refuses without the approved source.
7. **AC-7** (G-05): Deterministic independent replay without an LLM from a confirmed capsule — demonstrated by test, demo; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
8. **AC-8** (NFR-10): Capsule non-source payload cap of 250 MiB by default — demonstrated by test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- Capsules never contain restricted data or real secrets.

## Clarifications

- **Q:** Is signing mandatory?
  **A:** Signing is supported when `BUGCLONE_SIGNING_KEY_FILE` is set; unsigned capsules are marked and still hash-verified.
- **Q:** How is an explicit source directory recognised as the exact revision (Master §17 "wrong revision")?
  **A:** A git working tree must have `HEAD` at the manifest commit with unmodified tracked files; a plain
  directory must match the `content_sha256` of `app/source.lock.json`. Capsules exported before that
  digest existed cannot be checked against a plain directory and report `source_verified: false`.
  The spec names no error code for this refusal; `SOURCE_MISMATCH` with exit code 14 (`DENIED`) follows
  the other refusals before execution (tampered capsule, unsupported profile).
