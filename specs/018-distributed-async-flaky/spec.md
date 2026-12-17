---
feature: 018-distributed-async-flaky
title: "Distributed dependencies, async events and flaky diagnosis"
status: in_progress
master_revision: 2.2-draft
task_prefix: ASYNC
requirements: [FP-10, FP-11, FP-12, FP-13, FP-14, FP-15]
acceptance: [FT-08, FT-09, FT-10, FT-11]
stages: [20, 29]
---

# Feature specification: Distributed dependencies, async events and flaky diagnosis

Master sources: §19.3, §19.7. Code: `adapters/dependencies`, `packages/oracle`, `workers/orchestrator`.

## Summary

Reproduces defects that depend on HTTP dependencies, WebSockets, brokers, Redis and timing through stateful stubs, async oracles, approved fault scenarios and statistical flaky diagnosis.

## Scope

**In scope**

- HTTP virtualization (FP-10)
- WebSocket/async oracle (FP-11)
- RabbitMQ/Kafka (FP-12)
- Redis (FP-13)
- Fault scenarios (FP-14)
- Flaky/concurrency diagnosis (FP-15)

**Out of scope**

- Chaos testing of production systems (never)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| FP-10 | HTTP virtualization with allowlisted stateful stubs | §19.3 | full | test |
| FP-11 | WebSocket and async event oracle | §19.3 | full | test |
| FP-12 | RabbitMQ and Kafka broker adapters | §19.3 | full | test |
| FP-13 | Redis dependency adapter | §19.3 | full | test |
| FP-14 | Approved fault scenarios (delay, failure, retry, duplicate, reorder) | §19.3 | full | test |
| FP-15 | Flaky and concurrency diagnosis with statistical verdicts | §19.3 | full | test |

## Scenarios

### S1. Duplicate delivery (FP-12, FT-09)

- **Given** an approved duplicate-delivery scenario
- **When** the oracle runs with a control
- **Then** the curated bug is identified

### S2. Flaky (FP-15, FT-11)

- **Given** a non-deterministic scenario
- **When** five or more attempts run
- **Then** counts and uncertainty are reported

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (FT-08; verifies FP-10): Stateful HTTP stub scenario works; unexpected requests are denied or recorded as mismatch.
2. **AC-2** (FT-09; verifies FP-12, FP-14): RabbitMQ duplicate delivery and Kafka message correlation with negative control.
3. **AC-3** (FT-10; verifies FP-11, FP-13): WebSocket ordered/missing messages and Redis TTL/reset oracles within time bounds.
4. **AC-4** (FT-11; verifies FP-15): Non-deterministic scenario over five or more attempts reports counts and uncertainty.

## Non-goals

- No real external side effects; stubs are allowlisted.

## Clarifications

- **Q:** Minimum attempts for flaky?
  **A:** Five, configurable upward; the verdict carries the interval.
