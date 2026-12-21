---
feature: 007-capsule-replay
---

# Tasks: Portable Bug Capsule and model-free replay

## Tasks

### CAPSULE-01 Capsule builder and manifest

- **Requirements:** FR-36, NFR-10, T-16, T-32
- **Depends on:** none
- **Files:** packages/capsule/
- **Verify:** `uv run python -m pytest packages/capsule -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `packages/capsule/tests/test_build.py::test_build_writes_layout_manifest_and_checksums`; details in [analyze.md](analyze.md)

### CAPSULE-02 Inspect and verify

- **Requirements:** FR-36, NFR-20, T-16, T-32, T-24, T-29
- **Depends on:** CAPSULE-01
- **Files:** packages/capsule/, apps/cli/
- **Verify:** `uv run python -m pytest packages/capsule apps/cli -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `packages/capsule/tests/test_build.py::test_build_writes_layout_manifest_and_checksums`; details in [analyze.md](analyze.md)

### CAPSULE-03 Model-free replay

- **Requirements:** FR-37, G-05, T-17, T-24, T-32
- **Depends on:** CAPSULE-02
- **Files:** apps/cli/, packages/capsule/, workers/orchestrator/src/bugclone_orchestrator/replay.py
- **Verify:** `uv run python -m pytest tests/e2e -q`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: G-05 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)

### CAPSULE-04 Reports, generated tests and README

- **Requirements:** FR-38, T-17, T-18
- **Depends on:** CAPSULE-01
- **Files:** workers/orchestrator/
- **Verify:** `uv run python -m pytest workers/orchestrator -q`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: FR-38 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)