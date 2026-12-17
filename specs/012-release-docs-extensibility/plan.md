---
feature: 012-release-docs-extensibility
---

# Implementation plan: Documentation, demos, packages and adapter extensibility

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`docs/` (Markdown), `examples/`, `packages/adapter-sdk`, `scripts/dev/release_dry_run.py`, `.github/workflows/release.yml`.

## Contracts

Adapter protocol version and capability manifest schema; CLI and API reference docs.

## Data model

Not applicable (documentation and packaging).

## Security and privacy

Security policy, private vulnerability reporting, SBOM and signature verification documented.

## Failure handling

Docs check fails on broken links or missing required docs; release dry run fails on version drift.

## Test strategy

Docs check, release dry run, smoke tests of the demo on CI runners.

Test selectors (traceability): `packages/adapter-sdk/tests`, `tests/contract`, `tests/e2e`, `benchmarks/runner/tests`, `adapters/apps/tests`, `apps/api/tests`, `apps/cli/tests`, `packages/domain/tests`, `workers/orchestrator/tests`, `adapters/integrations/tests`, `workers/media-worker/tests`, `workers/runner-launcher/tests`, `packages/capsule/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
