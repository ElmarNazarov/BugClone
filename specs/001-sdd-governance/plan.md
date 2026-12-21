---
feature: 001-sdd-governance
---

# Implementation plan: Spec-Driven Development governance and spec guard

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`scripts/spec/speclib.py` parses the Master (section and stage tracking, definition tables, bullet definitions, compact range notation) and loads YAML with duplicate-key detection. `validate.py`, `check_traceability.py` and `check_contract_drift.py` are thin CLIs on top of it, invoked by the root `justfile` and by `.github/workflows/ci.yml` and `spec-guard.yml`.

`workflow_guard.py` reads the commits of a pull request (`git log BASE..HEAD`, merges skipped) and the task file lists of every feature; it runs in the `spec` job of `ci.yml` on pull requests (SDD-03, SDD-05, SDD-12) and, with `--units`, replays the per-PR rule over history for review evidence. `convergence.py` reuses the derivation of `analyze.py` to list every claim (tasks recorded done, features and requirements in a claiming state) with its evidence (SDD-10).

## Contracts

Data formats `bugclone.requirements.v1` and `bugclone.traceability.v1`, the revision manifest JSON and the feature front matter (feature, title, status, requirements, acceptance, stages, task_prefix). JSON Schemas of the product are exported by `bugclone_domain.schemas` and checked for drift.

## Data model

Requirement entry: title, section, scope, verification[], status, stages[], evidence[]. Trace entry: features[], code_paths[], test_selectors[], acceptance[]. Task: ID, requirements, dependencies, files, verify command, status. No database is involved.

## Security and privacy

The scripts never execute repository content: Python tests are parsed with `ast`, Rust and TypeScript files with regular expressions. Subprocesses use argv lists with timeouts. YAML is loaded with a safe loader.

## Failure handling

Every problem becomes a report entry with file and ID; exit status 1 on errors. Unparseable files, duplicate keys, unknown IDs and non-literal marker arguments are errors, never ignored.

## Test strategy

`tests/contract/test_spec_tooling.py` runs the guards against the repository and against temporary fixture trees (missing IDs, duplicates, unknown IDs, orphan requirements, release gaps). `tests/contract/test_workflow_guard.py` builds temporary git repositories with synthetic pull requests; `tests/contract/test_convergence.py` classifies synthetic analyses and runs the report on a recorded test run.

Test selectors (traceability): `tests/contract`, `packages/domain/tests`, `apps/api/tests`, `packages/capsule/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
