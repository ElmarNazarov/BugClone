---
feature: 003-intake-evidence-privacy
---

# Tasks: Artifact intake, evidence extraction and privacy sanitization

## Tasks

### INTAKE-01 Upload validation and support matrix

- **Requirements:** FR-03, NFR-08, G-01, T-02, T-03
- **Depends on:** none
- **Files:** apps/api/, packages/artifact-store/
- **Verify:** `uv run python -m pytest packages/artifact-store apps/api -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/api/tests/test_screenshot_only_case.py::test_screenshot_only_case_is_never_given_a_fabricated_diagnosis`; details in [analyze.md](analyze.md)

### INTAKE-02 Provenance and content-addressed storage

- **Requirements:** FR-04, NFR-18, T-02
- **Depends on:** INTAKE-01
- **Files:** packages/artifact-store/, apps/api/tests/test_uploads_real.py
- **Verify:** `uv run python -m pytest packages/artifact-store -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/artifact-store/tests/test_filesystem.py::test_tampered_blob_detected_on_read_and_stream`; details in [analyze.md](analyze.md)

### INTAKE-03 Privacy scanner, redactor and egress gate

- **Requirements:** FR-05, NFR-24, T-10
- **Depends on:** none
- **Files:** packages/privacy/
- **Verify:** `uv run python -m pytest packages/privacy tests/security -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/privacy/tests/test_detectors.py::test_secret_detectors_redact_and_block`; details in [analyze.md](analyze.md)

### INTAKE-04 Capture SDK consent contract

- **Requirements:** FR-06, T-10
- **Depends on:** INTAKE-03
- **Files:** apps/capture-extension/, packages/privacy/
- **Verify:** `pnpm -r test`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/capture-extension/test/bundle.test.ts:49 [FR-06] EvidenceBundle export (.bugclone-evidence.json with hash refs)`; details in [analyze.md](analyze.md)

### INTAKE-05 Git checkout intake

- **Requirements:** FR-07, T-29
- **Depends on:** INTAKE-01
- **Files:** apps/api/, packages/artifact-store/
- **Verify:** `uv run python -m pytest apps/api -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/api/tests/test_capsules_deletion.py::test_local_git_revision_snapshot_excludes_secrets`; details in [analyze.md](analyze.md)

### INTAKE-06 Fact extraction with evidence references and clarifications

- **Requirements:** FR-08, FR-09, T-03, T-04
- **Depends on:** INTAKE-02
- **Files:** workers/media-worker/, packages/analysis/
- **Verify:** `uv run python -m pytest workers/media-worker packages/analysis -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/media-worker/tests/test_images_video_ocr.py::test_compare_images_regions_mask_and_size`; details in [analyze.md](analyze.md)
