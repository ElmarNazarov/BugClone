---
feature: 013-web-ui-capture
---

# Implementation plan: Web UI and browser capture extension

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`apps/web` (Next.js, TypeScript SDK client), `apps/capture-extension` (MV3), `packages/sdk-typescript`.

## Contracts

TypeScript SDK generated from the OpenAPI document.

## Data model

Browser state only; no persistent storage of tokens beyond the session.

## Security and privacy

CSP, same-origin API proxy, no secrets in client bundles.

## Failure handling

API problem details rendered as actionable messages.

## Test strategy

Playwright + axe end-to-end tests; unit tests with vitest.

Test selectors (traceability): `apps/web`, `apps/capture-extension`, `packages/sdk-typescript`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task.
- [x] Acceptance groups are mapped in `specs/traceability.yaml`.
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
