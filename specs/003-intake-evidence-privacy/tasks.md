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
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: G-01, T-03 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)

### INTAKE-02 Provenance and content-addressed storage

- **Requirements:** FR-04, NFR-18, T-02
- **Depends on:** INTAKE-01
- **Files:** packages/artifact-store/, apps/api/tests/test_uploads_real.py
- **Verify:** `uv run python -m pytest packages/artifact-store -q`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: NFR-18, T-02 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)

### INTAKE-03 Privacy scanner, redactor and egress gate

- **Requirements:** FR-05, NFR-24, T-10
- **Depends on:** none
- **Files:** packages/privacy/
- **Verify:** `uv run python -m pytest packages/privacy tests/security -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `packages/privacy/tests/test_detectors.py::test_secret_detectors_redact_and_block`; details in [analyze.md](analyze.md)

### INTAKE-04 Capture SDK consent contract

- **Requirements:** FR-06, T-10
- **Depends on:** INTAKE-03
- **Files:** apps/capture-extension/, packages/privacy/
- **Verify:** `pnpm -r test`
- **Status:** in_progress
- **Evidence:** without a passing test in the task's files: FR-06 (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md); see [analyze.md](analyze.md)

### INTAKE-05 Git checkout intake

- **Requirements:** FR-07, T-29
- **Depends on:** INTAKE-01
- **Files:** apps/api/, packages/artifact-store/
- **Verify:** `uv run python -m pytest apps/api -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `apps/api/tests/test_capsules_deletion.py::test_local_git_revision_snapshot_excludes_secrets`; details in [analyze.md](analyze.md)

### INTAKE-06 Fact extraction with evidence references and clarifications

- **Requirements:** FR-08, FR-09, T-03, T-04
- **Depends on:** INTAKE-02
- **Files:** workers/media-worker/, packages/analysis/
- **Verify:** `uv run python -m pytest workers/media-worker packages/analysis -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/wave4-bench-docs-sdd-review.md), e.g. `workers/media-worker/tests/test_images_video_ocr.py::test_compare_images_regions_mask_and_size`; details in [analyze.md](analyze.md)
