---
feature: NNN-short-slug
title: Feature title in English
status: draft
master_revision: 2.2-draft
task_prefix: PREFIX
requirements: [FR-00]
acceptance: [T-00]
stages: [0]
---

# Feature specification: Feature title

> Copy this template to `specs/NNN-short-slug/spec.md`. `feature` must equal the directory name.
> `status` is one of draft, specified, ready, in_progress, implemented, verified, accepted, blocked.
> Every ID listed in `requirements` and `acceptance` must exist in the Master and must be mapped to
> this feature in `specs/traceability.yaml` (validated by `just spec-check`).

## Summary

What user-visible capability this feature delivers and why (one paragraph). Link Master sections.

## Scope

**In scope** — bullet list bounded by the requirement IDs above.

**Out of scope** — explicit exclusions; anything deferred to another feature names that feature.

## Requirements

| ID | Statement (English paraphrase of the Master) | Verification |
|---|---|---|
| FR-00 | ... | test |

The Master remains authoritative; this table never relaxes a threshold or a privacy rule.

## Scenarios

User journeys in Given / When / Then form, each tagged with the requirement IDs it exercises.

## Acceptance criteria

Numbered, measurable, each referencing an acceptance group (T/FT/DT) or a review criterion:

1. **AC-1** (FR-00, T-00): Given ..., when ..., then ...

## Non-goals

Things the feature deliberately does not do (and why).

## Clarifications

Questions raised during `clarify`, their answers and the source (Master section, ADR or decision ID).
Open questions are listed as blockers with an owner; they are never answered by assumption.
