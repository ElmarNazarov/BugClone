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

- **Given** a composite synthetic dataset over PostgreSQL plus Redis or PostgreSQL plus MongoDB, described by
  one `LogicalEntityMap` and a `FixtureSet` with synthetic provenance
- **When** fixtures are reset and reloaded
- **Then** every store is reset and loaded behind a closed load barrier, the logical mapping is checked
  against what every store actually holds, and the application can start only after the barrier is released

### S3. Restore while the application runs (FP-06, FT-04)

- **Given** the application of the composite dataset is running
- **When** a non-atomic multi-store restore is requested
- **Then** the restore is refused with a typed policy error and no store is touched

### S4. Inconsistent composite fixture (FP-06, FT-04)

- **Given** a fixture whose identity map names a record that one store does not hold, a record no identity
  maps, or a cross-store reference to an identity that does not exist
- **When** the barrier runs its consistency check
- **Then** the barrier stays closed, the report lists typed findings (synthetic IDs only, bounded samples)
  and starting the application is refused

### S5. Partial load (FP-06, FT-04)

- **Given** one store of the composite dataset fails while loading
- **When** the restore runs
- **Then** the barrier stays closed and the report names the failing store and the error type, never its
  values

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
- **Q:** What does the `LogicalEntityMap` describe (FP-06)?
  **A:** Logical entities (for example `customer`) and, per entity, one binding per datastore that holds it:
  the store, a locator (table, collection or Redis key template with one `{id}` placeholder) and the field
  with the store-native synthetic ID. Cross-store references name a field in one store that holds the
  identity of an entity in another store. The map covers at least two stores.
- **Q:** How is the `FixtureSet.identity_map` keyed?
  **A:** By logical identity `<entity>:<logical_id>`, mapping each store ID to the store-native synthetic ID
  (the identity conversion map of Master §19.4). Every binding store of the entity must have an entry.
- **Q:** What does "provenance" mean for a composite fixture?
  **A:** `FixtureSet.provenance` records that the data is synthetic, the generator and its version, the seed
  and the per-store schema hashes; `seed_versions` records the seed version per store. A composite fixture
  without synthetic provenance is rejected before any store is touched.
- **Q:** Is the multi-store restore atomic?
  **A:** No. Master FP-06 allows a non-atomic restore only while the application is stopped: the barrier
  refuses to restore while the application runs, resets every store before loading any, checks that the
  application was not started meanwhile, and then runs the consistency check before it releases.
- **Q:** Where does the barrier run?
  **A:** In the trusted datastore layer (`bugclone_datastores.composite`), against store drivers that implement
  a small structural protocol (reset, load, observe keys, observe field values). PostgreSQL and MongoDB
  drivers ship with it; any other store, such as the Redis dependency adapter, plugs in through the same
  protocol. The Rust engine is not involved: it generates per-store fixtures and is unchanged.
