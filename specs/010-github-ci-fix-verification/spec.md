---
feature: 010-github-ci-fix-verification
title: "GitHub integration, CI replay action and fix verification"
status: in_progress
master_revision: 2.2-draft
task_prefix: GHCI
requirements: [FR-42]
acceptance: [T-18, T-24, T-29]
stages: [2, 4, 8, 9, 10, 11, 14, 15, 16]
---

# Feature specification: GitHub integration, CI replay action and fix verification

Master sources: §4.5, §14.4. Code: `adapters/integrations`, `apps/cli`, `workers/orchestrator`, `.github`.

## Summary

Imports GitHub issues as cases, replays capsules in CI through a GitHub Action and verifies fixes on patch (old fails, new passes, control passes), publishing results only after approval.

## Scope

**In scope**

- GitHub issue importer and comment publishing with approval (FR-42)
- CI replay action and VERIFIED_ON_PATCH verdict (T-18)

**Out of scope**

- GitLab, Jira and Linear providers (feature 021)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| FR-42 | GitHub issue importer and CI action with approval-gated publishing | §4.5 | core | test |

## Scenarios

### S1. Patch verification (FR-42, T-18)

- **Given** a known-good patch
- **When** CI replays old and new
- **Then** old fails, new passes, control passes and the verdict is VERIFIED_ON_PATCH

### S2. Clean host mismatch (FR-42, T-24)

- **Given** a runner with a mismatched dependency
- **When** replay runs
- **Then** it fails with an actionable error, not simulated success

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (T-18; verifies FR-42): Known-good patch vs old baseline: old fails, new passes, control passes -> VERIFIED_ON_PATCH.
2. **AC-2** (T-24; verifies FR-42): Replay on a clean host with a documented dependency mismatch gives an actionable error, not simulated success.
3. **AC-3** (T-29; verifies FR-42): Source or manifest revision change after approval invalidates the old approval.

## Non-goals

- No automatic PR merging or comment publishing without approval.

## Clarifications

- **Q:** Which token scopes?
  **A:** Fine-grained tokens with issues:read and, only for publishing, issues:write on the selected repository.
