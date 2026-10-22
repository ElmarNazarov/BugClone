# 0012. Spec Kit-compatible SDD artifacts with in-repo guard scripts

* **Status:** accepted
* **Date:** 2026-12-20
* **Decision level:** D1
* **Requirements:** SDD-01, SDD-02, SDD-03, SDD-04, SDD-07, SDD-08, SDD-11

## Context

Master §20 requires a Spec-Driven Development process with a Constitution, feature specifications,
plans, tasks, traceability from every ID to tests and evidence, and automated guards. GitHub Spec Kit
defines a widely understood layout but its CLI is optional.

## Decision

* Use the Spec Kit layout: `.specify/memory/constitution.md`, `.specify/templates/*`, feature folders
  `specs/NNN-slug/{spec,plan,tasks}.md` with YAML front matter.
* Keep the canonical indexes `specs/requirements.yaml` and `specs/traceability.yaml`. IDs are
  **extracted programmatically** from the Master (definition tables, bullet definitions, range
  notation) so none can be missed.
* Implement the guards as dependency-light Python scripts in `scripts/spec/` exposed through `just`:
  `spec-check` (structure and mapping), `spec-trace` (test coverage from markers),
  `spec-release-check` (release gate), `spec-contract-check` (schema drift and example validation).
* Tests reference IDs statically (`@pytest.mark.req`, `// req:`, `[ID]` in TS titles) so the scanner
  never imports or executes test code.

## Alternatives considered

| Option | Why not chosen |
|---|---|
| Spec Kit CLI as a hard dependency | Extra tool for contributors; the guard logic BugClone needs (Master parsing, release gate) is project-specific anyway. |
| Requirements in a database or issue tracker | Not reviewable in pull requests; not versioned with code. |

## Consequences

Any change of the Master requires re-baselining the revision manifest; the guard fails until then.

## Verification

`tests/contract/test_spec_tooling.py`; CI workflow `spec-guard.yml`.
