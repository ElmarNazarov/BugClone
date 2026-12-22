---
feature: 009-mcp-server
title: "MCP server over stdio and Streamable HTTP"
status: implemented
master_revision: 2.2-draft
task_prefix: MCP
requirements: [G-06, FR-41]
acceptance: [T-01, T-21, T-23, T-26, T-27]
stages: [0, 2, 8, 9, 11, 12, 13, 15, 16]
---

# Feature specification: MCP server over stdio and Streamable HTTP

Master sources: §2.1, §4.5, §14.4. Code: `mcp/server`.

## Summary

Exposes BugClone to AI clients through the Model Context Protocol over stdio and Streamable HTTP with exactly the same rights, approvals and project scoping as the REST API, and never exposes restricted artifacts or raw upload paths.

## Scope

**In scope**

- MCP tools/resources/prompts for cases, runs, verdicts and capsules (FR-41)
- stdio and Streamable HTTP transports (ADR 0009)
- Authorization through the API service

**Out of scope**

- MCP Apps embedded views (feature 021)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| G-06 | CLI, Web UI, SDK, REST and MCP interfaces; team self-hosted and single-user modes without mandatory SaaS | §2.1 | core | test, demo |
| FR-41 | MCP over stdio and Streamable HTTP with the same rights and approvals as REST | §4.5 | core | test |

## Scenarios

### S1. Restricted artifact (FR-41, T-23)

- **Given** an MCP client in project A
- **When** it requests a raw upload path
- **Then** access is denied

### S2. Expired approval (FR-41, T-21)

- **Given** an approval that expired
- **When** an MCP tool tries to launch
- **Then** it is denied and a new human review is required

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (T-01; verifies G-06, FR-41): Cross-project access (guessed ID, download, SSE, MCP) returns 404/403 without disclosure.
2. **AC-2** (T-21; verifies FR-41): Expired approval or changed spec is denied and requires a new human review.
3. **AC-3** (T-23; verifies FR-41): MCP tool access to restricted artifacts or raw upload paths is denied.
4. **AC-4** (T-26; verifies G-06): UI keyboard flow (create, review, cancel, download) with reachable labels, focus and axe gate.
5. **AC-5** (T-27; verifies FR-41): Slow/unparseable AI response or unavailable provider: bounded retries, structured failure, no external fallback.
6. **AC-6** (G-06): CLI, Web UI, SDK, REST and MCP interfaces; team self-hosted and single-user modes without mandatory SaaS — demonstrated by test, demo; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- MCP never bypasses approvals; tools cannot approve on behalf of humans.

## Clarifications

- **Q:** Which port?
  **A:** 7462 with path `/mcp`, bound to 127.0.0.1 in local mode; remote exposure requires TLS and tokens.
