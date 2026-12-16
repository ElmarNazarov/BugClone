---
feature: 026-benchmark-final-release
---

# Implementation plan: Full benchmark, compatibility freeze and final release

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`benchmarks/runner` and `benchmarks/suites` (DEC-014), release workflow, docs and compatibility matrix.

## Contracts

Benchmark methodology document, release manifest with digests.

## Data model

Benchmark results and release evidence stored as immutable artifacts.

## Security and privacy

Signed immutable artifacts, SBOM, provenance.

## Failure handling

Any failed gate blocks the release and is reported with evidence.

## Test strategy

Full benchmark, install matrix, accessibility and i18n checks, governance tests.

Test selectors (traceability): `benchmarks/runner/tests`, `tests/contract`, `tests/e2e`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task.
- [x] Acceptance groups are mapped in `specs/traceability.yaml`.
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
