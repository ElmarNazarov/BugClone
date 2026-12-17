---
feature: 016-adapters-multistore
---

# Implementation plan: Generalized adapter system and multi-store reconstruction

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`packages/adapter-sdk` defines protocols; adapters live in `adapters/apps` and `adapters/datastores`; the engine gains store-neutral graph inputs.

## Contracts

Adapter protocol vN, capability manifest schema, LogicalEntityMap schema.

## Data model

Adapter registry entries (name, version, digest, capabilities).

## Security and privacy

Adapters run inside the sandbox; capability manifests are validated before activation.

## Failure handling

Typed adapter errors with cleanup; unsupported capabilities reported explicitly.

## Test strategy

Conformance suite per adapter (Docker), fixture equivalence tests.

Test selectors (traceability): `packages/adapter-sdk/tests`, `adapters/datastores/tests`, `adapters/apps/tests`, `adapters/dependencies/tests`, `adapters/devices/tests`, `packages/domain/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
