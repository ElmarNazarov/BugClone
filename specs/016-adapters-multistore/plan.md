---
feature: 016-adapters-multistore
---

# Implementation plan: Generalized adapter system and multi-store reconstruction

Specification: [spec.md](spec.md). Tasks: [tasks.md](tasks.md). Constitution: [constitution](../../.specify/memory/constitution.md).

## Architecture

`packages/adapter-sdk` defines protocols; adapters live in `adapters/apps` and `adapters/datastores`; the engine gains store-neutral graph inputs.

Composite datasets (FP-06): `bugclone_datastores.composite` holds the store-neutral pieces.

- `validate_composite` checks a `FixtureSet` against its `LogicalEntityMap` before any store is touched:
  synthetic provenance, map reference, plan stores = map stores, every identity names a known entity and has
  a store-native ID for every binding store, no two identities share a native ID.
- `check_consistency` observes every store through the `CompositeStore` protocol and reports missing
  identities, unmapped records, duplicate native IDs and dangling cross-store references.
- `LoadBarrier` is the state machine `idle -> closed -> released | failed -> consumed`. `restore(app)` refuses
  while the application runs, resets every store, loads every plan in order, re-checks that the application
  is still stopped and runs the consistency check; only a clean check releases the barrier.
  `start_application(app)` starts the application only from `released`, once per restore.
- `PostgresCompositeStore` (asyncpg, quoted identifiers only, no values in SQL) and `MongoCompositeStore`
  (pymongo, run off the event loop) are the shipped drivers; they reuse the adapters' reset and fixture
  renderers. The application is any object with `is_running()` and `start()` (`ApplicationControl`).

The orchestrator's single-database reproduction path is unchanged; it keeps using one PostgreSQL store.

## Contracts

Adapter protocol vN, capability manifest schema, LogicalEntityMap schema.

Contracts 0.12 (additive): `LogicalEntityMap` (`EntityBinding`, `LogicalEntity`, `CrossStoreReference`),
`FixtureProvenance`, `CompositeBarrierReport` (`StoreLoadReceipt`, `ConsistencyFinding`) and the new
`FixtureSet` fields `logical_entity_map_ref`, `provenance` and `seed_versions` (omitted from the wire while
unset). Schemas `logical-entity-map.v1.json` and `composite-barrier-report.v1.json`.

## Data model

Adapter registry entries (name, version, digest, capabilities). Composite datasets add no table: the map
and fixture set travel as artifacts, `store_plans` keeps one row per store.

## Security and privacy

Adapters run inside the sandbox; capability manifests are validated before activation.

## Failure handling

Typed adapter errors with cleanup; unsupported capabilities reported explicitly. Composite restore: a
running application yields `PolicyDeniedError` (`application_running`); a static mismatch yields
`ValidationFailedError`; a store that fails to reset or load, or a failed consistency check, leaves the
barrier `failed` with a report that names the store, the error type and synthetic IDs only.

## Test strategy

Conformance suite per adapter (Docker), fixture equivalence tests. Composite datasets: unit tests of the
barrier with in-memory stores, contract tests of the map, and a Docker test (`bctest-` PostgreSQL and
MongoDB containers) proving FT-04 end to end: release, start, mutate, stop, reset to the same consistent
state, refusal while running and a dangling reference that keeps the application stopped.

Test selectors (traceability): `packages/adapter-sdk/tests`, `adapters/datastores/tests`, `adapters/apps/tests`, `adapters/dependencies/tests`, `adapters/devices/tests`, `packages/domain/tests`, `apps/cli/tests`, `mcp/server/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
