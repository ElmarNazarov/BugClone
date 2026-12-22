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
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/capsule/tests/test_build.py::test_build_writes_layout_manifest_and_checksums`; details in [analyze.md](analyze.md)

### CAPSULE-02 Inspect and verify

- **Requirements:** FR-36, NFR-20, T-16, T-32, T-24, T-29
- **Depends on:** CAPSULE-01
- **Files:** packages/capsule/, apps/cli/
- **Verify:** `uv run python -m pytest packages/capsule apps/cli -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/capsule/tests/test_build.py::test_build_writes_layout_manifest_and_checksums`; details in [analyze.md](analyze.md)

### CAPSULE-03 Model-free replay

- **Requirements:** FR-37, G-05, T-17, T-24, T-32
- **Depends on:** CAPSULE-02
- **Files:** apps/cli/, packages/capsule/, workers/orchestrator/src/bugclone_orchestrator/replay.py
- **Verify:** `uv run python -m pytest tests/e2e -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/orchestrator/tests/test_portable_replay.py::test_offline_replay_on_a_clean_home_checks_prerequisites_and_calls_no_model`; details in [analyze.md](analyze.md)

### CAPSULE-04 Reports, generated tests and README

- **Requirements:** FR-38, T-17, T-18
- **Depends on:** CAPSULE-01
- **Files:** workers/orchestrator/
- **Verify:** `uv run python -m pytest workers/orchestrator -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/orchestrator/tests/test_run_outputs.py::test_report_generated_tests_and_readme_are_persisted_and_bound_to_the_run`; details in [analyze.md](analyze.md)

### CAPSULE-05 Wrong source revision refused before commands

- **Requirements:** FR-37, NFR-20, T-32
- **Depends on:** CAPSULE-03
- **Files:** workers/orchestrator/, docs/capsule-format.md
- **Verify:** `uv run python -m pytest workers/orchestrator/tests/test_replay.py workers/orchestrator/tests/test_source_check.py -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/section-17-followup-2026-12-22.md), e.g. `workers/orchestrator/tests/test_replay.py::test_replay_refuses_a_different_source_revision_before_any_command`; details in [analyze.md](analyze.md)

### CAPSULE-06 SOURCE_INCLUDED example replayed on a fresh runner

- **Requirements:** FR-36, T-32
- **Depends on:** CAPSULE-03
- **Files:** examples/demo-source-included/, scripts/demo/, scripts/dev/export_capsule_variant.py, tests/e2e/test_source_included_example.py, tests/e2e/test_export_capsule_variant.py, .github/workflows/capsule-replay.yml
- **Verify:** `uv run python -m pytest tests/e2e/test_source_included_example.py -q` and the `capsule-replay` workflow
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/section-17-followup-2026-12-22.md), e.g. `tests/e2e/test_source_included_example.py::test_the_example_source_archive_passes_the_export_leak_gate`; details in [analyze.md](analyze.md)
