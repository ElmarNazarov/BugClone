---
feature: 016-adapters-multistore
title: "Generalized adapter system and multi-store reconstruction"
status: in_progress
master_revision: 2.2-draft
task_prefix: ADAPT
requirements: [FP-01, FP-02, FP-03, FP-04, FP-05, FP-06]
acceptance: [FT-01, FT-02, FT-03, FT-04]
stages: [18, 29]
---

# Feature specification: Generalized adapter system and multi-store reconstruction

Master sources: §19.3, §19.7. Code: `packages/adapter-sdk`, `adapters/datastores`, `adapters/apps`, `packages/engine-rs`, `examples`.

## Summary

Generalises BugClone through versioned runtime, datastore, browser, dependency and test adapters with capability manifests, adds MySQL, SQLite and MongoDB, framework templates and composite multi-store datasets.

## Scope

**In scope**

- Adapter contracts and capability manifests (FP-01)
- Framework templates (FP-02)
- MySQL, SQLite, MongoDB adapters (FP-03..05)
- LogicalEntityMap and load barrier (FP-06)

**Out of scope**

- Device adapters (feature 020)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| FP-01 | Unified runtime, datastore, browser, dependency and test adapter contracts with capability manifests | §19.3 | full | test |
| FP-02 | Backend templates for FastAPI, Django, Express and NestJS plus Spring Boot and ASP.NET Core references | §19.3 | full | test |
| FP-03 | MySQL datastore adapter | §19.3 | full | test |
| FP-04 | SQLite datastore adapter | §19.3 | full | test |
| FP-05 | MongoDB datastore adapter | §19.3 | full | test |
| FP-06 | Composite multi-store datasets with a shared LogicalEntityMap and load barrier | §19.3 | full | test |

## Scenarios

### S1. Wrong adapter version (FP-01, FT-01)

- **Given** an adapter declaring an incompatible protocol
- **When** prepare runs
- **Then** a typed error is returned and partial resources are cleaned

### S2. Multi-store consistency (FP-06, FT-04)

- **Given** PostgreSQL plus Redis
- **When** fixtures are reset
- **Then** both stores are consistent behind the barrier

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (FT-01; verifies FP-01, FP-02): Adapter wrong version, cancellation and partial prepare yield typed errors and cleanup.
2. **AC-2** (FT-02; verifies FP-03, FP-04): MySQL and SQLite relational fixtures preserve constraints and the bug oracle.
3. **AC-3** (FT-03; verifies FP-05): MongoDB validators, unique indexes and reference mapping; unknown constraints blocked.
4. **AC-4** (FT-04; verifies FP-06): PG+Redis or PG+Mongo consistency across reset with a fixture barrier.

## Non-goals

- Unknown constraints are blocked, not guessed (FT-03).

## Clarifications

- **Q:** Do Java and .NET templates need local SDKs?
  **A:** Only inside containers; missing host tools yield BLOCKED for host-native profiles.
