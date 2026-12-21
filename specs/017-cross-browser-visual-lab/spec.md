---
feature: 017-cross-browser-visual-lab
title: "Cross-browser reproduction, recorder and visual evidence lab"
status: implemented
master_revision: 2.2-draft
task_prefix: VISUAL
requirements: [FP-07, FP-08, FP-09, FP-31]
acceptance: [FT-05, FT-06, FT-07, FT-26]
stages: [19, 28, 29]
---

# Feature specification: Cross-browser reproduction, recorder and visual evidence lab

Master sources: §19.3, §19.7. Code: `packages/browser-runner`, `apps/capture-extension`, `workers/media-worker`, `apps/web`.

## Summary

Reproduces UI defects on Chromium, Firefox and WebKit, records consent-based sessions and provides a visual evidence laboratory, with complete English UI and a shipped Russian translation.

## Scope

**In scope**

- Cross-browser profiles (FP-07)
- Recorder for Chromium and Firefox (FP-08)
- Visual evidence lab (FP-09)
- Accessibility and localisation completeness (FP-31)

**Out of scope**

- Native device UI (feature 020)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| FP-07 | Cross-browser reproduction on Chromium, Firefox and WebKit profiles | §19.3 | full | test |
| FP-08 | Consent-based recorder for Chromium and Firefox | §19.3 | full | test |
| FP-09 | Visual evidence laboratory (timeline, OCR grounding, DOM correlation, overlays, diffs) | §19.3 | full | test |
| FP-31 | Accessibility and usability; English complete and Russian translation shipped | §19.3 | full | test, review |

## Scenarios

### S1. Browser-specific defect (FP-07, FT-05)

- **Given** a defect only in WebKit
- **When** all three profiles run
- **Then** only WebKit matches and the report says so

### S2. Conflicting evidence (FP-09, FT-06)

- **Given** a screenshot contradicting logs
- **When** the lab correlates them
- **Then** the conflict is flagged and no cause is invented

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (FT-05; verifies FP-07): Chromium/Firefox/WebKit deterministic test and browser-specific defect.
2. **AC-2** (FT-06; verifies FP-09): UI evidence conflicting with logs is flagged; no invented root cause.
3. **AC-3** (FT-07; verifies FP-08): Recorder cross-origin and secret capture attempts are scoped and redacted.
4. **AC-4** (FT-26; verifies FP-31): Responsive keyboard/accessibility, English/Russian UI, onboarding and blocked errors.
5. **AC-5** (FP-31): Accessibility and usability; English complete and Russian translation shipped — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- No capture of cross-origin frames or secrets (FT-07).

## Clarifications

- **Q:** OCR engine?
  **A:** tesseract inside the media worker image; absent on host → BLOCKED.
