---
feature: 021-integrations-ecosystem
title: "Integration and extension ecosystem"
status: implemented
master_revision: 2.2-draft
task_prefix: ECO
requirements: [FP-21, FP-22, FP-23, FP-24]
acceptance: [FT-17, FT-18, FT-19]
stages: [21, 23, 29]
---

# Feature specification: Integration and extension ecosystem

Master sources: §19.3, §19.7. Code: `adapters/integrations`, `packages/adapter-sdk`, `packages/sdk-python`, `packages/sdk-typescript`, `mcp/server`.

## Summary

Connects BugClone to issue and source providers, notifications, signed webhooks and APM imports, ships developer SDK/MCP contracts and a trusted local adapter registry with provenance checks.

## Scope

**In scope**

- GitHub, GitLab, Jira, Linear providers (FP-21)
- Slack, webhooks, APM imports (FP-22)
- SDK/MCP contracts (FP-23)
- Adapter registry (FP-24)

**Out of scope**

- Marketplace hosting

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| FP-21 | External issue and source providers (GitHub, GitLab, Jira, Linear) | §19.3 | full | test |
| FP-22 | Slack notifications, signed webhooks and APM evidence imports | §19.3 | full | test |
| FP-23 | Developer platform: SDKs, API examples, MCP contracts and Apps views, IDE recipes | §19.3 | full | test |
| FP-24 | Adapter ecosystem with a trusted local registry and provenance checks | §19.3 | full | test |

## Scenarios

### S1. Duplicate webhook (FP-21, FT-17)

- **Given** a provider delivering a webhook twice
- **When** both arrive
- **Then** exactly one logical job is created

### S2. Unsigned plugin (FP-24, FT-18)

- **Given** a plugin with a digest mismatch
- **When** activation is attempted
- **Then** it is denied before activation

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (FT-17; verifies FP-21, FP-22): Provider token scope and duplicated webhook yield exactly one logical job.
2. **AC-2** (FT-18; verifies FP-24): Plugin with missing signature, digest mismatch or permission escalation denied before activation.
3. **AC-3** (FT-19; verifies FP-23): SDK/MCP contract stability and text fallback for unsupported embedded views.

## Non-goals

- No unsigned third-party code execution.

## Clarifications

- **Q:** Embedded views?
  **A:** MCP Apps views with a text fallback for clients without support (FT-19).
