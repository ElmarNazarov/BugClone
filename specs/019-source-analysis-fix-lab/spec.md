---
feature: 019-source-analysis-fix-lab
title: "Source investigation, fix laboratory and model ecosystem"
status: implemented
master_revision: 2.2-draft
task_prefix: SOURCE
requirements: [FP-16, FP-17, FP-23]
acceptance: [FT-12, FT-13, FT-19]
stages: [21, 23, 29]
---

# Feature specification: Source investigation, fix laboratory and model ecosystem

Master sources: §19.3, §19.7. Code: `packages/analysis`, `adapters/llm`, `packages/sdk-python`, `packages/sdk-typescript`, `mcp/server`.

## Summary

Adds safe source investigation with a commit-bound local code index, a cause/fix laboratory that compares baseline, fixed and irrelevant patches, and the developer platform (SDKs, API examples, MCP contracts, IDE recipes).

## Scope

**In scope**

- Local code index (FP-16)
- Fix laboratory with review-only patches (FP-17)
- Developer platform (FP-23)

**Out of scope**

- Automatic merge of patches (never)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| FP-16 | Safe source investigation with a commit-bound local code index | §19.3 | full | test |
| FP-17 | Cause/fix laboratory with review-only patch proposals | §19.3 | full | test |
| FP-23 | Developer platform: SDKs, API examples, MCP contracts and Apps views, IDE recipes | §19.3 | full | test |

## Scenarios

### S1. Patch comparison (FP-17, FT-12)

- **Given** baseline, fixed and irrelevant patches
- **When** the lab runs
- **Then** only the fixed patch passes with control

### S2. Hallucinated path (FP-16, FT-13)

- **Given** a model citing a non-existent file
- **When** the index validates it
- **Then** the claim is rejected

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (FT-12; verifies FP-17): Baseline vs fixed vs irrelevant patch comparison.
2. **AC-2** (FT-13; verifies FP-16): Hallucinated source path, unavailable model and rejected cloud consent handled safely.
3. **AC-3** (FT-19; verifies FP-23): SDK/MCP contract stability and text fallback for unsupported embedded views.

## Non-goals

- Patches are proposals for human review only.

## Clarifications

- **Q:** Cloud models?
  **A:** Only with explicit consent; rejection falls back to local analysis, never silently to cloud.
