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
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `packages/browser-runner/test/engines.test.ts:24 [FP-07] pins equal the builds of the installed playwright-core (no silent drift)`; details in [analyze.md](analyze.md)

### VISUAL-02 Consent recorder

- **Requirements:** FP-08, FT-07
- **Depends on:** none
- **Files:** apps/capture-extension/
- **Verify:** `pnpm -r test`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/capture-extension/test/controller.test.ts:92 [FR-06] [FP-08] starts only with the origin permission and injects content befor`; details in [analyze.md](analyze.md)

### VISUAL-03 Visual evidence lab

- **Requirements:** FP-09, FT-06
- **Depends on:** VISUAL-01
- **Files:** workers/media-worker/, apps/web/
- **Verify:** `uv run python -m pytest workers/media-worker -q`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `workers/media-worker/tests/test_visual_lab.py::test_timeline_orders_frames_and_links_every_observation`; details in [analyze.md](analyze.md)

### VISUAL-04 English completeness and Russian translation

- **Requirements:** FP-31, FT-26
- **Depends on:** none
- **Files:** apps/web/, docs/ru/
- **Verify:** `pnpm -r test`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/web/src/i18n/i18n.test.ts:119 [FP-31] [NFR-28] every enum the wave-4 screens render has an English and a Russi`; details in [analyze.md](analyze.md)
