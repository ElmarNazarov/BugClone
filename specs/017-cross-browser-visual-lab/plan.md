---
feature: 017-cross-browser-visual-lab
---

# Implementation plan: Cross-browser reproduction, recorder and visual evidence lab

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`packages/browser-runner` profiles, `apps/capture-extension` recorder, `workers/media-worker` timeline/OCR, `apps/web` lab views.

## Contracts

Browser profile schema, recording format, visual evidence annotations.

## Data model

recordings, visual_annotations.

## Security and privacy

Recorder scope limited to the consented origin; redaction before storage.

## Failure handling

Unsupported browser on a host is reported per profile.

## Test strategy

Playwright matrix tests, recorder redaction tests, axe and i18n checks.

Test selectors (traceability): `packages/browser-runner`, `apps/capture-extension`, `workers/media-worker/tests`, `apps/web`, `packages/domain/tests`, `packages/analysis/tests`, `benchmarks/runner/tests`, `tests/contract`, `tests/e2e`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
