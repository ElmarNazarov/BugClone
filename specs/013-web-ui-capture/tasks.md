---
feature: 013-web-ui-capture
---

# Tasks: Web UI and browser capture extension

## Tasks

### WEBUI-01 Core flows in the Web UI

- **Requirements:** FR-40, G-06, T-20, T-26, T-01
- **Depends on:** none
- **Files:** apps/web/
- **Verify:** `pnpm -r test`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/web/src/features/cases/cases.test.tsx:81 [G-06] [T-26] walks the wizard by keyboard, uploads evidence and attaches it to `; details in [analyze.md](analyze.md)

### WEBUI-02 Accessibility gate

- **Requirements:** NFR-27, T-26
- **Depends on:** WEBUI-01
- **Files:** apps/web/
- **Verify:** `pnpm -r test`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/web/src/features/runs/runs.test.tsx:129 [FR-39] [NFR-27] a run waiting for input is resumed with an audited reason`; details in [analyze.md](analyze.md)

### WEBUI-03 Capture extension consent and stripping

- **Requirements:** FR-06, T-10
- **Depends on:** none
- **Files:** apps/capture-extension/
- **Verify:** `pnpm -r test`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/final-task-derivation-2026-12-22.md), e.g. `apps/capture-extension/test/bundle.test.ts:49 [FR-06] EvidenceBundle export (.bugclone-evidence.json with hash refs)`; details in [analyze.md](analyze.md)
