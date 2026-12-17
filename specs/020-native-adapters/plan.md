---
feature: 020-native-adapters
---

# Implementation plan: Native application adapters (Android, iOS, Electron)

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`adapters/devices` implements runtime adapters on dedicated workers; capsule format gains runtime sections.

## Contracts

Device runtime adapter protocol, multi-runtime capsule manifest extension.

## Data model

device_workers (platform, capabilities).

## Security and privacy

Clean emulator/simulator per case; no residual app data.

## Failure handling

Host capability checks produce typed BLOCKED results.

## Test strategy

Platform-specific CI jobs; skipped with reason where hardware is missing.

Test selectors (traceability): `adapters/devices/tests`, `packages/capsule/tests`, `benchmarks/runner/tests`, `tests/contract`, `tests/e2e`, `packages/domain/tests`, `workers/orchestrator/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
