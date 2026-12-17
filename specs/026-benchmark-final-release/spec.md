---
feature: 026-benchmark-final-release
title: "Full benchmark, compatibility freeze and final release"
status: in_progress
master_revision: 2.2-draft
task_prefix: GA
requirements: [G-08, FP-28, FP-29, FP-30, FP-31, FP-32]
acceptance: [T-30, FT-23, FT-24, FT-25, FT-26, FT-27]
stages: [0, 15, 16, 19, 22, 24, 28, 29]
---

# Feature specification: Full benchmark, compatibility freeze and final release

Master sources: §2.1, §19.3, §14.4, §19.7. Code: `benchmarks/runner`, `benchmarks/suites` (the §14.1 `benchmarks/cases` layout, DEC-014), `docs`, `.github`, `scripts/dev`.

## Summary

Closes the program: portable multi-runtime capsules, the full locked benchmark with published methodology, the final signed release with independent fresh installs, accessibility/localisation completeness and data governance evidence.

## Scope

**In scope**

- FP-28..FP-32 final gates
- Release evidence and convergence report (G-08)

**Out of scope**

- Post-GA roadmap

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| G-08 | Public benchmark, documentation, release packages and contributor infrastructure | §2.1 | core | test, demo |
| FP-28 | Portable multi-runtime capsule | §19.3 | full | test |
| FP-29 | Full locked benchmark with published methodology | §19.3 | full | benchmark |
| FP-30 | Final release with signed immutable artifacts and independent fresh installs | §19.3 | full | review, test |
| FP-31 | Accessibility and usability; English complete and Russian translation shipped | §19.3 | full | test, review |
| FP-32 | Data governance: field classification, masked views, download approval, structured deletion | §19.3 | full | test |

## Scenarios

### S1. Holdout benchmark (FP-29, FT-25)

- **Given** holdout and unknown cases
- **When** the locked benchmark runs
- **Then** predeclared gates are met or the release is blocked

### S2. Fresh install (FP-30, FT-27)

- **Given** independent hosts
- **When** Compose and Helm installs run
- **Then** package digests verify and the documented demo works

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (T-30; verifies G-08): Demo install/runtime smoke on supported Linux, macOS and Windows/WSL2 environments.
2. **AC-2** (FT-23; verifies FP-32): Retention, deletion, scoped credential revocation and audit export.
3. **AC-3** (FT-24; verifies FP-28): Offline replay of a multi-store/event/device capsule on a compatible clean host.
4. **AC-4** (FT-25; verifies FP-29): Full benchmark holdout and unknown cases meet predeclared gates.
5. **AC-5** (FT-26; verifies FP-31): Responsive keyboard/accessibility, English/Russian UI, onboarding and blocked errors.
6. **AC-6** (FT-27; verifies FP-30): Compose/Helm installation, package digests and documented CI/CLI/MCP demo.
7. **AC-7** (G-08): Public benchmark, documentation, release packages and contributor infrastructure — demonstrated by test, demo; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
8. **AC-8** (FP-29): Full locked benchmark with published methodology — demonstrated by benchmark; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
9. **AC-9** (FP-30): Final release with signed immutable artifacts and independent fresh installs — demonstrated by review, test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
10. **AC-10** (FP-31): Accessibility and usability; English complete and Russian translation shipped — demonstrated by test, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- No release with unmeasured gates (Constitution X).

## Clarifications

- **Q:** Who signs?
  **A:** The release workflow with keyless signing after maintainer approval; the dry run never signs or publishes.
