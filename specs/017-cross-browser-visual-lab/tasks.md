---
feature: 017-cross-browser-visual-lab
---

# Tasks: Cross-browser reproduction, recorder and visual evidence lab

## Tasks

### VISUAL-01 Cross-browser profiles

- **Requirements:** FP-07, FT-05
- **Depends on:** none
- **Files:** packages/browser-runner/
- **Verify:** `pnpm -r test`
- **Status:** planned

### VISUAL-02 Consent recorder

- **Requirements:** FP-08, FT-07
- **Depends on:** none
- **Files:** apps/capture-extension/
- **Verify:** `pnpm -r test`
- **Status:** planned

### VISUAL-03 Visual evidence lab

- **Requirements:** FP-09, FT-06
- **Depends on:** VISUAL-01
- **Files:** workers/media-worker/, apps/web/
- **Verify:** `uv run python -m pytest workers/media-worker -q`
- **Status:** planned

### VISUAL-04 English completeness and Russian translation

- **Requirements:** FP-31, FT-26
- **Depends on:** none
- **Files:** apps/web/, docs/ru/
- **Verify:** `pnpm -r test`
- **Status:** planned
