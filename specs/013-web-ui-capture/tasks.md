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
- **Status:** planned

### WEBUI-02 Accessibility gate

- **Requirements:** NFR-27, T-26
- **Depends on:** WEBUI-01
- **Files:** apps/web/
- **Verify:** `pnpm -r test`
- **Status:** planned

### WEBUI-03 Capture extension consent and stripping

- **Requirements:** FR-06, T-10
- **Depends on:** none
- **Files:** apps/capture-extension/
- **Verify:** `pnpm -r test`
- **Status:** planned
