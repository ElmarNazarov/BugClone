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
- **Status:** planned

### INTAKE-02 Provenance and content-addressed storage

- **Requirements:** FR-04, NFR-18, T-02
- **Depends on:** INTAKE-01
- **Files:** packages/artifact-store/
- **Verify:** `uv run python -m pytest packages/artifact-store -q`
- **Status:** planned

### INTAKE-03 Privacy scanner, redactor and egress gate

- **Requirements:** FR-05, NFR-24, T-10
- **Depends on:** none
- **Files:** packages/privacy/
- **Verify:** `uv run python -m pytest packages/privacy tests/security -q`
- **Status:** planned

### INTAKE-04 Capture SDK consent contract

- **Requirements:** FR-06, T-10
- **Depends on:** INTAKE-03
- **Files:** apps/capture-extension/, packages/privacy/
- **Verify:** `pnpm -r test`
- **Status:** planned

### INTAKE-05 Git checkout intake

- **Requirements:** FR-07, T-29
- **Depends on:** INTAKE-01
- **Files:** apps/api/, packages/artifact-store/
- **Verify:** `uv run python -m pytest apps/api -q`
- **Status:** planned

### INTAKE-06 Fact extraction with evidence references and clarifications

- **Requirements:** FR-08, FR-09, T-03, T-04
- **Depends on:** INTAKE-02
- **Files:** workers/media-worker/, packages/analysis/
- **Verify:** `uv run python -m pytest workers/media-worker packages/analysis -q`
- **Status:** planned
