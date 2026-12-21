---
feature: 002-projects-access-audit
title: "Projects, roles, cases, sources, interface parity and audit"
status: implemented
master_revision: 2.2-draft
task_prefix: ACCESS
requirements: [G-06, G-07, FR-01, FR-02, FR-07, FR-40, FR-43, FR-47, NFR-02, NFR-25]
acceptance: [T-01, T-03, T-20, T-21, T-22, T-25, T-26, T-29]
stages: [0, 2, 3, 4, 8, 9, 10, 11, 12, 13, 14, 15, 16]
---

# Feature specification: Projects, roles, cases, sources, interface parity and audit

Master sources: §2.1, §4.1, §4.5, §13.1, §13.3, §14.4. Code: `apps/api`, `apps/cli`, `packages/sdk-python`, `migrations`, `packages/domain`.

## Summary

Provides projects, memberships and roles, case creation, Git source registration, the audit log and retention/deletion, plus token-based access with expiry and revocation (OIDC in team mode). Every core operation is available with the same semantics in CLI, Python SDK, REST and the Web UI.

## Scope

**In scope**

- Projects, memberships and the roles of Master §3.1 (Owner, Developer/QA, Reviewer, Operator, Agent service principal) with server-side checks on every request
- Case creation with expected/actual, category, source commit and run profile (FR-02)
- Manual Git checkout import pinned to repo identity and commit (FR-07)
- Audit events without raw secrets; retention classes and deletion receipts (FR-43, §10.5)
- Service tokens with scope, expiry and revocation; TLS and OIDC for remote/team mode (FR-47)
- Interface parity matrix across CLI, SDK, REST and Web (FR-40)

**Out of scope**

- Enterprise SSO extras and SCIM (full product, feature 022)
- The MCP transport (feature 009) — it reuses the same authorization service

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| G-06 | CLI, Web UI, SDK, REST and MCP interfaces; team self-hosted and single-user modes without mandatory SaaS | §2.1 | core | test, demo |
| G-07 | Controlled execution, roles, audit, provenance, cancellation, limits and data deletion | §2.1 | core | test, demo |
| FR-01 | Projects and roles with separate access rights; no cross-project access even by known ID | §4.1 | core | test |
| FR-02 | Case creation with title, description, expected/actual, category, source commit and run profile | §4.1 | core | test |
| FR-07 | Manual import of a Git checkout and an allowed commit reference with pinned repo identity | §4.1 | core | test |
| FR-40 | Parity of core operations across CLI, Python SDK, REST and Web UI | §4.5 | core | test |
| FR-43 | Audit log and retention/deletion without raw secrets | §4.5 | core | test |
| FR-47 | Service token revocation/expiry, TLS, scoped project access and OIDC in team mode | §4.5 | core | test |
| NFR-02 | API metadata read latency p95 <= 300 ms at 10 concurrent clients and 100 cases | §13.1 | core | benchmark |
| NFR-25 | Role/scope isolation, token revocation/expiry, private storage, <= 5 min signed downloads and remote TLS | §13.3 | core | test |

## Scenarios

### S1. Isolation by ID (FR-01, T-01)

- **Given** a member of project A
- **When** requests a case, download, SSE stream or MCP resource of project B by a guessed ID
- **Then** the API answers 404/403 and discloses nothing

### S2. Idempotent start (FR-40, T-20)

- **Given** a client retries `POST /runs` with the same Idempotency-Key
- **When** the request hash matches
- **Then** the same run ID is returned; a different hash yields 409

### S3. Deletion (FR-43, T-25)

- **Given** a project with artifacts and capsules
- **When** an owner deletes it
- **Then** downloads are revoked, storage is purged and a deletion receipt lists the scope

### S4. Source pinning (FR-07, T-29)

- **Given** an approved source revision
- **When** the repository moves to another commit
- **Then** the previous approval is invalid and a new review is required

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (T-01; verifies G-06, FR-01, FR-47, NFR-25): Cross-project access (guessed ID, download, SSE, MCP) returns 404/403 without disclosure.
2. **AC-2** (T-03; verifies FR-02): Screenshot-only case without repo or expected result yields HYPOTHESIS_ONLY or NEEDS_INPUT.
3. **AC-3** (T-20; verifies FR-02, FR-40): Duplicate start request: same hash returns the same run ID, a different hash conflicts.
4. **AC-4** (T-21; verifies G-07, FR-47): Expired approval or changed spec is denied and requires a new human review.
5. **AC-5** (T-22; verifies G-07): Cancellation, over-budget and cleanup TTL terminate resources with terminal metadata and partial report.
6. **AC-6** (T-25; verifies G-07, FR-43, FR-47, NFR-25): Retention, deletion and revoked downloads reject protected access and report cleanup scope.
7. **AC-7** (T-26; verifies G-06, FR-40): UI keyboard flow (create, review, cancel, download) with reachable labels, focus and axe gate.
8. **AC-8** (T-29; verifies FR-07): Source or manifest revision change after approval invalidates the old approval.
9. **AC-9** (G-06): CLI, Web UI, SDK, REST and MCP interfaces; team self-hosted and single-user modes without mandatory SaaS — demonstrated by test, demo; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
10. **AC-10** (G-07): Controlled execution, roles, audit, provenance, cancellation, limits and data deletion — demonstrated by test, demo; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
11. **AC-11** (NFR-02): API metadata read latency p95 <= 300 ms at 10 concurrent clients and 100 cases — demonstrated by benchmark; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- No public sharing of cases between projects; export happens only through capsules.
- No password storage for local mode; local tokens are generated and stored hashed.

## Clarifications

- **Q:** Who may decide approvals?
  **A:** Humans holding the approve right (Owner, or Reviewer with the separate approve permission); service principals never decide approvals (§3.1).
- **Q:** What does parity mean for the Web UI?
  **A:** Every core operation in the §4.6 matrix is reachable; bulk admin may be CLI-only and is documented.
