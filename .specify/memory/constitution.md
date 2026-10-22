# BugClone Project Constitution

| Field | Value |
|---|---|
| Constitution version | 1.0.0 |
| Master baseline | `docs/specifications/technical-specification.md`, revision 2.2-draft (see `docs/specifications/revision-manifest.json`) |
| Status | **Proposed** — awaiting maintainer ratification (SDD-01). A draft is never treated as approved by itself. |
| Applies to | Every contributor, reviewer and AI coding agent, for every stage 0–29 and for maintenance |

The Constitution states the engineering principles that every feature specification, plan, task,
test and pull request must satisfy. It does **not** override product requirements of the Master
specification: a contradiction between the two is recorded as a blocker and resolved through an
ADR/RFC (Master §20.1, §20.7), never by silently picking one side.

## Order of authority

1. Master Product Specification — stable IDs G, FR, NFR, T, TH, FP, FT, BD, DT, SDD.
2. This Constitution.
3. Feature specification `specs/NNN-slug/spec.md`.
4. Plan and contracts (`plan.md`, `schemas/`, ADRs in `docs/adr/`).
5. Tasks, tests and code. **Code is never a source of requirements.**

A newer file date never wins a conflict automatically.

## Principles

### I. Correctness before AI

Language models produce hypotheses, plans and explanations only. A verdict such as
`VERIFIED_REPRODUCTION`, `VERIFIED_ON_PATCH` or `VERIFIED_DEFECT` is assigned exclusively by the
deterministic oracle and verification gate from real observations, independent fresh runs and a
passing negative control. No code path may let model output set a verdict (TH-17, FR-25).

### II. Security and privacy by design

Default deny, least privilege, synthetic-only data by default, strict project isolation, no
production mutation, typed human approvals for sensitive operations. Secrets never reach prompts,
logs, telemetry, fixtures or capsules. Changing a security boundary requires an approved ADR.

### III. Contract-first architecture

Public REST, MCP, SDK, worker and dataset contracts are versioned in `packages/domain` and exported
to `schemas/`. JSON Schema, OpenAPI and typed DTOs are generated, never hand-copied. Contract changes
come first, with compatibility and migration tests; drift is a CI failure (SDD-04).

### IV. Test-first for behavioural changes

Red → Green → Refactor for algorithms, policy, state machines and defect fixes. Acceptance and
contract tests are derived from the feature spec before the implementation. Exploratory spikes may
skip TDD but never enter production without redesign and tests (SDD-05).

### V. Traceability

Requirement → feature spec → tasks → tests → pull request → immutable CI/release evidence. Every
behavioural test carries `@pytest.mark.req(...)` (or the Rust/TypeScript equivalent). Nothing is
"done" without measurable acceptance; no undocumented change to the support matrix (SDD-02).

### VI. Reproducibility

Pin toolchains, dependencies, images, source revisions, fixture seeds and test profiles. Replay
works without a language model. A false confirmation is a release blocker.

### VII. Simplicity and responsibility

Python, Rust and TypeScript only within their approved boundaries; the minimum number of runtime
services; an ADR for every new runtime dependency or service; no technology that fails the
need/cost test.

### VIII. Open-source readiness

Self-hosted, readable documentation, repeatable setup, license compliance and contributor usability.
Code and specifications must be understandable without the original AI conversation.

### IX. Human accountability

AI agents may draft specs, plans, code, tests and review findings, but they never imitate human
approvals, never relax thresholds that were not met, and never publish or disclose private
information without authority.

### X. Evidence-based release

Release gates are measured, never replaced by assumed numbers. A mandatory function stays open until
it is objectively accepted. Benchmarks are reported with failures included.

## Governance

* **Amendments** follow the change-control levels of Master §20.7: D0/D1 decisions are recorded in
  plans or ADRs; scope, threshold, privacy, license and public-contract changes (D2) need explicit
  maintainer approval; impossible or contradictory requirements (D3) are marked `BLOCKED` with
  reproducible evidence.
* **Versioning**: MAJOR for removed or redefined principles, MINOR for new principles, PATCH for
  wording. The version and ratification record live in the table above.
* **Compliance**: `just spec-check` validates structure; reviewers validate semantics. The PR
  template asks for requirement IDs, spec links, tests, contract diffs, security notes and evidence
  (SDD-07). Release requires `just spec-release-check` to pass on the release commit.
* **Stable IDs** are never reused or renumbered; deprecated IDs remain in history.

## Ratification record

| Date | Version | Decision | By |
|---|---|---|---|
| — | 1.0.0 | Proposed from Master §20.2 | pending maintainer approval |
