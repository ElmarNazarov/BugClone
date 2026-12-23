---
feature: 018-distributed-async-flaky
---

# Implementation plan: Distributed dependencies, async events and flaky diagnosis

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`adapters/dependencies` (stubs, brokers, Redis), `packages/oracle` async checks, orchestrator scheduling of attempts.

## Contracts

Stub scenario schema, fault scenario schema, statistical verdict fields.

FP-14 fault proxies in reproduction runs (additive): an approved oracle may declare
`OracleSpec.fault_proxies` (at most 4 `FaultProfile`s, one per target service, no rate-0 scenario).
The profiles join the launch manifest of the reproduction, the capsule replay, the fix verification
and experiments on the case; every evaluation starts a fresh proxy attempt. The run report gains a
`fault_proxies` section (profile fingerprint, decision counts, the proxy attempt of each verification
replay and negative control, the artifact of the `bugclone.fault-events.v1` log), and the capsule
carries the log as `evidence/fault-events-<service>.json`. A backend without fault proxies fails the
run as unsupported instead of evaluating the oracle without its fault.

## Data model

attempt series with outcomes and timing.

## Security and privacy

Fault scenarios require approval; stubs deny unexpected requests. Oracle fault proxies are part of the
approved plan and of the launch manifest the operator approves (its hash covers the profile
fingerprints); the proxy runs inside the sandbox network only and records no headers or bodies.

## Failure handling

Unexpected requests recorded as mismatches; time bounds enforced.

## Test strategy

Docker integration tests with RabbitMQ/Kafka/Redis containers; statistical property tests.

Test selectors (traceability): `adapters/dependencies/tests`, `packages/oracle/tests`, `workers/orchestrator/tests`, `packages/domain/tests`, `apps/api/tests`, `apps/cli/tests`, `mcp/server/tests`, `packages/sdk-python/tests`, `packages/sdk-typescript/tests`, `workers/runner-launcher/tests`, `apps/web`, `packages/capsule/tests`, `tests/e2e`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
