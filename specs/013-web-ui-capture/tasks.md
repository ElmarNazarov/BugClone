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
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/open-tasks-013-022-2026-12-21.md), e.g. `apps/web/src/features/cases/cases.test.tsx:81 [G-06] [T-26] walks the wizard by keyboard, uploads evidence and attaches it to `; details in [analyze.md](analyze.md)

### WEBUI-02 Accessibility gate

- **Requirements:** NFR-27, T-26
- **Depends on:** WEBUI-01
- **Files:** apps/web/
- **Verify:** `pnpm -r test`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/open-tasks-013-022-2026-12-21.md), e.g. `apps/web/src/features/runs/runs.test.tsx:112 [FR-39] [NFR-27] a run waiting for input is resumed with an audited reason`; details in [analyze.md](analyze.md)

### WEBUI-03 Capture extension consent and stripping

- **Requirements:** FR-06, T-10
- **Depends on:** none
- **Files:** apps/capture-extension/
- **Verify:** `pnpm -r test`
- **Status:** done
- **Evidence:** every listed ID has a passing test in the task's files or passing recorded evidence (run recorded in docs/evidence/open-tasks-013-022-2026-12-21.md), e.g. `apps/capture-extension/test/canary.test.ts:25 [T-10] [FR-06] a canary in console text, request URLs and JSON responses never r`; details in [analyze.md](analyze.md)
