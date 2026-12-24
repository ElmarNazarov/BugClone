---
feature: 001-sdd-governance
title: "Spec-Driven Development governance and spec guard"
status: in_progress
master_revision: 2.2-draft
task_prefix: GOV
requirements: [NFR-21, SDD-01, SDD-02, SDD-03, SDD-04, SDD-05, SDD-06, SDD-07, SDD-08, SDD-09, SDD-10, SDD-11, SDD-12]
acceptance: []
stages: [1, 2, 11, 15, 17, 29]
---

# Feature specification: Spec-Driven Development governance and spec guard

Master sources: §13.2, §20.6. Code: `specs`, `scripts/spec`, `.github`, `docs` (and the internal specification checkout).

## Summary

Establishes the Spec-Driven Development (SDD) control system of Master §20: the Master revision baseline, the Constitution, Spec Kit-compatible templates, the canonical requirement index, the traceability map, the spec guard scripts, the pull-request and change-control process and the release traceability gate. It makes every later feature verifiable against stable IDs.

## Scope

**In scope**

- Revision manifest with commit and normalized SHA-256 of the Master (§20.1)
- Constitution with principles I-X and governance (§20.2) in `.specify/memory/constitution.md` of the internal specification
- Templates for spec, plan, tasks and ADR in `.specify/templates/` of the internal specification
- `specs/requirements.yaml` and `specs/traceability.yaml` covering every Master ID (§20.4)
- Spec guard (`just spec-check`, `spec-trace`, `spec-release-check`, `spec-contract-check`) (§20.6)
- PR template, issue forms, CODEOWNERS and CI wiring of the guards (§20.7)
- Schema/contract compatibility policy within a major version (NFR-21)
- Workflow guard on every pull request: test-first order, regression tests for fixes, source changes only inside a specified, unblocked feature with a consistent analyze record (`scripts/spec/workflow_guard.py`; SDD-03, SDD-05, SDD-12)
- Convergence report of every claimed function against test results and recorded evidence (`scripts/spec/convergence.py`; SDD-10)

**Out of scope**

- Domain models and the schema exporter themselves (owned by `packages/domain`)
- Approval of the Master revision (a maintainer decision recorded in the manifest)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| NFR-21 | Backward-compatible public schemas within a major version; tested metadata migrations | §13.2 | core | test |
| SDD-01 | Approved Master and Constitution with revision/hash, conflict rule and scope from stage 0 | §20.6 | core | inspection, review |
| SDD-02 | 100% of mandatory IDs mapped to a feature spec and an acceptance test group or review criterion | §20.6 | core | test, inspection |
| SDD-03 | specify/clarify/plan/checklist/tasks/analyze completed before production implementation | §20.6 | core | review |
| SDD-04 | Contracts-first API/MCP/SDK/schema changes with generation and drift checks | §20.6 | core | test |
| SDD-05 | Test-first development for behavioural logic and defect fixes | §20.6 | core | review |
| SDD-06 | AGENTS.md forbids silent requirement changes and fabricated tests | §20.6 | core | inspection |
| SDD-07 | PR template requires requirement IDs, spec links, tests, contract diff, security notes and evidence | §20.6 | core | inspection, test |
| SDD-08 | Spec guard checks duplicate/unknown IDs, mappings, links, contract drift and missing evidence | §20.6 | core | test |
| SDD-09 | Change requests follow the change-control process; no unapproved scope/threshold/contract changes | §20.6 | core | review |
| SDD-10 | Independent code/spec review and convergence report with evidence for every claimed function | §20.6 | core | review |
| SDD-11 | Stage 29 traceability shows 100% of mandatory requirements accepted with evidence | §20.6 | full | inspection |
| SDD-12 | Bug fixes and maintenance are spec-driven with regression tests | §20.6 | core | review |

## Scenarios

### S1. Contributor opens a feature PR (SDD-03, SDD-07)

- **Given** a feature spec, plan and tasks exist
- **When** the contributor opens a PR
- **Then** the template asks for IDs, spec links, tests, contract diff, security notes and evidence, and CI runs the spec guard

### S2. Master is edited (SDD-01, SDD-09)

- **Given** the manifest pins the Master digest
- **When** someone edits the Master without re-baselining
- **Then** `just spec-check` fails with a digest mismatch

### S3. Release gate (SDD-02, SDD-11)

- **Given** requirements are in progress
- **When** `just spec-release-check --scope core` runs
- **Then** it lists every in-scope ID without tests or evidence and fails

### S4. Public contract change (SDD-04, NFR-21)

- **Given** a domain model changes
- **When** schemas are not regenerated
- **Then** `just spec-contract-check` fails on drift

### S5. Pull request changes production code (SDD-03, SDD-05, SDD-12)

- **Given** a pull request whose commits change files under `src/` or `crates/`
- **When** CI runs `scripts/spec/workflow_guard.py --base <target>`
- **Then** it fails when a `feat`/`fix`/`perf` commit has no test change in the same or an earlier commit of the PR, when a `fix` has no changed (or named `Regression-Test:`) test with a requirement marker, or when a changed source file is not named by an unblocked task of a feature with a consistent `analyze.md`; a `TDD-Exempt: <reason>` trailer documents an allowed exception and is listed in the report

### S6. Convergence report (SDD-10)

- **Given** a recorded test run
- **When** `scripts/spec/convergence.py --results <run>` runs
- **Then** every task recorded `done` and every feature or requirement in a claiming state is listed with the passing test or recorded evidence that supports it, and an unsupported claim fails the report; the independent review itself stays a human activity

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (NFR-21): Backward-compatible public schemas within a major version; tested metadata migrations — demonstrated by test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
2. **AC-2** (SDD-01): Approved Master and Constitution with revision/hash, conflict rule and scope from stage 0 — demonstrated by inspection, review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
3. **AC-3** (SDD-02): 100% of mandatory IDs mapped to a feature spec and an acceptance test group or review criterion — demonstrated by test, inspection; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
4. **AC-4** (SDD-03): specify/clarify/plan/checklist/tasks/analyze completed before production implementation — demonstrated by review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
5. **AC-5** (SDD-04): Contracts-first API/MCP/SDK/schema changes with generation and drift checks — demonstrated by test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
6. **AC-6** (SDD-05): Test-first development for behavioural logic and defect fixes — demonstrated by review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
7. **AC-7** (SDD-06): AGENTS.md forbids silent requirement changes and fabricated tests — demonstrated by inspection; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
8. **AC-8** (SDD-07): PR template requires requirement IDs, spec links, tests, contract diff, security notes and evidence — demonstrated by inspection, test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
9. **AC-9** (SDD-08): Spec guard checks duplicate/unknown IDs, mappings, links, contract drift and missing evidence — demonstrated by test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
10. **AC-10** (SDD-09): Change requests follow the change-control process; no unapproved scope/threshold/contract changes — demonstrated by review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
11. **AC-11** (SDD-10): Independent code/spec review and convergence report with evidence for every claimed function — demonstrated by review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
12. **AC-12** (SDD-11): Stage 29 traceability shows 100% of mandatory requirements accepted with evidence — demonstrated by inspection; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
13. **AC-13** (SDD-12): Bug fixes and maintenance are spec-driven with regression tests — demonstrated by review; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- Replacing human review: the guard checks structure, reviewers check meaning (SDD-10).
- Installing GitHub Spec Kit itself; the artifacts are compatible and the commands are provided by `just`.

## Clarifications

- **Q:** Where do the requirement and traceability indexes live?
  **A:** In `specs/` next to the feature specs (the guide's alternative `docs/specifications/` location is reserved for the Master); recorded in the decision register.
- **Q:** How is "before production implementation" (SDD-03) and "test first" (SDD-05) enforced for new work?
  **A:** Per pull request by `scripts/spec/workflow_guard.py` in CI: the test change must be in the same or an earlier commit of the PR than the behaviour change, and the changed source must belong to an unblocked task of a feature with a consistent analyze record. It cannot prove that a test failed before the implementation; the PR template asks the author to state it. History before the guard is reported by `--units`, not rewritten.
- **Q:** The Master is revision 2.2-draft. Is it approved?
  **A:** No. The manifest records `approved: false`; `spec-release-check` fails until a maintainer approves (SDD-01).
- **Q:** Where do the Master, the Constitution, the templates, the decision register and the agent rules live?
  **A:** In the internal specification checkout, which is not published (`<repo>/internal`, git-ignored, or
  `BUGCLONE_INTERNAL_DIR`), under their original relative paths. The approval records the release gate needs
  stay public: `specs/revision-manifest.json` (Master revision, digest and approval) and
  `specs/decision-confirmations.json` (confirmations of the decisions and ADRs). Without the internal
  checkout the spec tooling reports the checks that need its text as SKIPPED with the reason and runs every
  other check unchanged.
