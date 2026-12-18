---
feature: 013-web-ui-capture
title: "Web UI and browser capture extension"
status: in_progress
master_revision: 2.2-draft
task_prefix: WEBUI
requirements: [G-06, FR-06, FR-40, NFR-27]
acceptance: [T-01, T-10, T-20, T-26]
stages: [0, 2, 3, 7, 8, 9, 11, 12, 13, 15, 16]
---

# Feature specification: Web UI and browser capture extension

Master sources: §2.1, §4.1, §4.5, §13.3, §14.4. Code: `apps/web`, `apps/capture-extension`, `packages/sdk-typescript`.

## Summary

Provides the Next.js Web UI for creating cases, reviewing evidence and approvals, following runs and downloading capsules, with keyboard accessibility, and the consent-based capture extension.

## Scope

**In scope**

- Web parity for core operations (FR-40, G-06)
- Accessibility WCAG 2.2 AA with axe (NFR-27)
- Capture extension with consent and default stripping (FR-06)

**Out of scope**

- Visual evidence laboratory (feature 017)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| G-06 | CLI, Web UI, SDK, REST and MCP interfaces; team self-hosted and single-user modes without mandatory SaaS | §2.1 | core | test, demo |
| FR-06 | Optional consent-based Browser Capture SDK / extension with input values and headers stripped by default | §4.1 | core | test |
| FR-40 | Parity of core operations across CLI, Python SDK, REST and Web UI | §4.5 | core | test |
| NFR-27 | Accessible UI (keyboard, focus, labels, status, contrast) targeting WCAG 2.2 AA, tested with axe | §13.3 | core | test, review |

## Scenarios

### S1. Keyboard flow (NFR-27, T-26)

- **Given** a keyboard-only user
- **When** they create, review, cancel and download
- **Then** every control is reachable with labels and focus and axe reports no violations

### S2. Capture consent (FR-06, T-10)

- **Given** the extension without consent
- **When** a page is recorded
- **Then** nothing is captured; with consent values and headers are stripped

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (T-01; verifies G-06): Cross-project access (guessed ID, download, SSE, MCP) returns 404/403 without disclosure.
2. **AC-2** (T-10; verifies FR-06): Secret canaries in reference, log, media or nested JSON never reach providers; unsafe export BLOCKED.
3. **AC-3** (T-20; verifies FR-40): Duplicate start request: same hash returns the same run ID, a different hash conflicts.
4. **AC-4** (T-26; verifies G-06, FR-40, NFR-27): UI keyboard flow (create, review, cancel, download) with reachable labels, focus and axe gate.
5. **AC-5** (G-06): CLI, Web UI, SDK, REST and MCP interfaces; team self-hosted and single-user modes without mandatory SaaS — demonstrated by test, demo; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
6. **AC-6** (NFR-27): Accessible UI (keyboard, focus, labels, status, contrast) targeting WCAG 2.2 AA, tested with axe — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- No direct database access from the UI; everything goes through the API.

## Clarifications

- **Q:** Output mode?
  **A:** `output: "standalone"` is required for the container image (cross-package request).
