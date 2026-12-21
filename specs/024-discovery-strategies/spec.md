---
feature: 024-discovery-strategies
title: "Discovery strategies, invariants and coverage"
status: implemented
master_revision: 2.2-draft
task_prefix: DSTRAT
requirements: [BD-08, BD-09, BD-10, BD-11, BD-12, BD-13, BD-14, BD-15, BD-23]
acceptance: [DT-03, DT-05, DT-06, DT-07, DT-08, DT-09, DT-10, DT-11, DT-12, DT-14, DT-17]
stages: [25, 26, 27, 29]
---

# Feature specification: Discovery strategies, invariants and coverage

Master sources: §21.4, §21.9. Code: `packages/discovery`, `packages/engine-rs`, `packages/oracle`.

## Summary

Adds discovery strategies — property-based generation, bounded fuzzing, typed business invariants, multi-user and async scenarios, differential/metamorphic tests, coverage-guided prioritisation and finding classification — with per-profile conformance.

## Scope

**In scope**

- BD-08..BD-15 strategies
- Cross-profile conformance (BD-23)

**Out of scope**

- Verification bridge and product interfaces (feature 025)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| BD-08 | Property-based generation with seeds, boundaries and input/path shrinking | §21.4 | full | test |
| BD-09 | Bounded functional fuzz testing distinguishing expected rejection from defects | §21.4 | full | test |
| BD-10 | Typed, versioned business invariant registry with provenance | §21.4 | full | test |
| BD-11 | Multi-user scenarios with replayable schedules and statistical qualification | §21.4 | full | test |
| BD-12 | Async and fault scenarios with oracle and negative control, no real side effects | §21.4 | full | test |
| BD-13 | Differential and metamorphic tests between authorized revisions or inputs | §21.4 | full | test |
| BD-14 | Coverage-guided prioritization with truthful scopes and denominators | §21.4 | full | test |
| BD-15 | Finding classification (expected, infra, observation, review, verified, duplicate, flaky) | §21.4 | full | test |
| BD-23 | Cross-profile discovery conformance with explicit unsupported results | §21.4 | full | test |

## Scenarios

### S1. Boundary inconsistency (BD-08, DT-05)

- **Given** a known boundary-value defect
- **When** property generation runs with a seed
- **Then** the defect is found with typed expected/actual

### S2. Unapproved invariant (BD-10, DT-07)

- **Given** an AI-proposed invariant
- **When** a violation is observed
- **Then** the finding stays NEEDS_ORACLE_REVIEW

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (DT-03; verifies BD-09, BD-15): Valid expected API 4xx or authorized denial is classified EXPECTED_BEHAVIOR.
2. **AC-2** (DT-05; verifies BD-08, BD-09): Known boundary-value inconsistency found with deterministic seed and typed expected/actual.
3. **AC-3** (DT-06; verifies BD-10): Business invariant violation across UI/API/DB independently verified with a valid control.
4. **AC-4** (DT-07; verifies BD-10): Unapproved AI-proposed invariant or odd visual difference stays NEEDS_ORACLE_REVIEW.
5. **AC-5** (DT-08; verifies BD-11): Two actors with a known race: schedule saved, strict or correctly qualified flaky verdict.
6. **AC-6** (DT-09; verifies BD-12): Approved retry/duplicate async test identifies the curated bug without external side effects.
7. **AC-7** (DT-10; verifies BD-13): Differential test qualifies only approved expected-relation violations.
8. **AC-8** (DT-11; verifies BD-14): Canonical state dedup with volatile fields; missing source instrumentation reported unknown.
9. **AC-9** (DT-12; verifies BD-15): Duplicate fingerprints grouped while distinct invariants/signatures stay separate.
10. **AC-10** (DT-14; verifies BD-15): Unrelated infra timeout, missing control or mismatch is never VERIFIED_DEFECT.
11. **AC-11** (DT-17; verifies BD-23): Per-profile positive and negative discovery demonstrations; unsupported controls blocked.

## Non-goals

- Expected rejections are not defects (DT-03).

## Clarifications

- **Q:** Invariant approval?
  **A:** Invariants become oracle-capable only after human approval with provenance.
- **Q:** Which sequences do the walk strategies (model-based, coverage-guided, property-based) explore?
  **A:** (BD-07, BD-14; §21.4 "варьирует количества, последовательности") Episodes alternate two orderings
  per strategy. In a *sibling-first* episode a step that creates the first child of an owned parent
  (a reservation of an order) is followed by a second child of the same parent, sized from the parent
  (relational values), and a transition that succeeded on one child (a confirmation) is followed by
  the same transition on its not yet transitioned sibling. In every episode a transition goes to the
  newest owned resource it was not yet applied to, so an earlier resource is transitioned after a later
  one instead of the newest being retried. A rejected step (404/409) whose inputs rotate (fixture ids,
  relational numbers) gets one more attempt in the same state with the next value before it is blocked
  there. These are general ordering rules over the application model, not scenario-specific scripts; the
  seed still decides everything else.
