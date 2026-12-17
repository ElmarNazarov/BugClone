---
feature: 012-release-docs-extensibility
title: "Documentation, demos, packages and adapter extensibility"
status: in_progress
master_revision: 2.2-draft
task_prefix: REL
requirements: [G-08, FR-48, FR-49, NFR-26, NFR-28, NFR-29, NFR-30]
acceptance: [T-30, T-32]
stages: [0, 1, 4, 10, 12, 14, 15, 16, 17]
---

# Feature specification: Documentation, demos, packages and adapter extensibility

Master sources: §2.1, §4.5, §13.3, §14.4. Code: `docs`, `examples`, `packages/adapter-sdk`, `scripts/dev`, `benchmarks/runner`.

## Summary

Delivers the documentation set, demos, packages and compatibility matrix, the versioned adapter protocol, supply-chain controls (CVE scan, SBOM, signatures) and licensing/demo-data hygiene.

## Scope

**In scope**

- Docs (English first, Russian quickstart), demos and compatibility matrix (FR-48, NFR-28)
- Adapter protocol with schema validation (FR-49)
- Release supply chain (NFR-26) and licensing (NFR-30)
- Fictional demo data only (NFR-29)

**Out of scope**

- Final GA release evidence (feature 026)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| G-08 | Public benchmark, documentation, release packages and contributor infrastructure | §2.1 | core | test, demo |
| FR-48 | Documentation, demos, packages and compatibility matrix | §4.5 | core | test, review, demo |
| FR-49 | Public extensibility through a versioned adapter protocol with schema validation | §4.5 | core | test |
| NFR-26 | Release CVE scan without unmitigated critical vulnerabilities; locked dependencies, signatures and SBOM | §13.3 | core | inspection |
| NFR-28 | English-first docs and CLI/API errors; translatable UI strings with optional Russian | §13.3 | core | review |
| NFR-29 | Public demo uses fictional data only; no proprietary information or credentials | §13.3 | core | review |
| NFR-30 | Apache-2.0 licensing, SPDX tags, NOTICE and dependency/license audit; synthetic demo data | §13.3 | core | inspection, review |

## Scenarios

### S1. Fresh install (FR-48, T-30)

- **Given** a supported OS
- **When** a user follows getting-started
- **Then** the demo runs end to end

### S2. Release dry run (NFR-26)

- **Given** a release candidate
- **When** `just release-dry-run` runs
- **Then** versions, changelog, schema drift and dependency inventory are checked without publishing

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (T-30; verifies G-08, FR-48): Demo install/runtime smoke on supported Linux, macOS and Windows/WSL2 environments.
2. **AC-2** (T-32; verifies FR-48): SOURCE_INCLUDED replays offline with cached deps; SOURCE_REFERENCE refuses without the approved source.
3. **AC-3** (G-08): Public benchmark, documentation, release packages and contributor infrastructure — demonstrated by test, demo; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
4. **AC-4** (FR-48): Documentation, demos, packages and compatibility matrix — demonstrated by test, review, demo; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
5. **AC-5** (FR-49): Public extensibility through a versioned adapter protocol with schema validation — demonstrated by test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
6. **AC-6** (NFR-26): Release CVE scan without unmitigated critical vulnerabilities; locked dependencies, signatures and SBOM — demonstrated by inspection; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
7. **AC-7** (NFR-28): English-first docs and CLI/API errors; translatable UI strings with optional Russian — demonstrated by review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
8. **AC-8** (NFR-29): Public demo uses fictional data only; no proprietary information or credentials — demonstrated by review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
9. **AC-9** (NFR-30): Apache-2.0 licensing, SPDX tags, NOTICE and dependency/license audit; synthetic demo data — demonstrated by inspection, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- No publishing from the dry run.

## Clarifications

- **Q:** License?
  **A:** Apache-2.0 with SPDX identifiers (ADR 0014).
