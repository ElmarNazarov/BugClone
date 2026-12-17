---
feature: 018-distributed-async-flaky
---

# Implementation plan: Distributed dependencies, async events and flaky diagnosis

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`adapters/dependencies` (stubs, brokers, Redis), `packages/oracle` async checks, orchestrator scheduling of attempts.

## Contracts

Stub scenario schema, fault scenario schema, statistical verdict fields.

## Data model

attempt series with outcomes and timing.

## Security and privacy

Fault scenarios require approval; stubs deny unexpected requests.

## Failure handling

Unexpected requests recorded as mismatches; time bounds enforced.

## Test strategy

Docker integration tests with RabbitMQ/Kafka/Redis containers; statistical property tests.

Test selectors (traceability): `adapters/dependencies/tests`, `packages/oracle/tests`, `workers/orchestrator/tests`, `packages/domain/tests`, `apps/api/tests`, `apps/cli/tests`, `mcp/server/tests`, `packages/sdk-python/tests`, `packages/sdk-typescript/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md)) (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
