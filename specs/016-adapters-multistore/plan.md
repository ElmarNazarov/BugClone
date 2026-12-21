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

Reproduction path (FP-06 end to end):

- Contracts: `AppSpec.composite` (`CompositeDatasetSpec`: store services with optional reset schema refs,
  `logical_entity_map_ref`, `fixture_set_ref`) and `LaunchManifest.held_services`. The policy compiler holds
  every service that is not a composite store and refuses unknown store services.
- Runner: `DockerRunner.provision` starts only the services that are not held (and waits for their health);
  `start_services`, `stop_services` and `services_running` drive the held services later.
  `composite_reset`, `composite_load` and `composite_observe` reset, load and observe one store service
  with the in-container clients (`psql`, `mongosh`, `redis-cli`) and reuse the seed-plan loaders. The
  Kubernetes runner refuses held services with `UnsupportedError`.
- Orchestrator: `bugclone_orchestrator.composite` reads the declaration from the snapshot, builds a
  `LoadBarrier` over `SandboxCompositeStore`s and a `SandboxApplication` (the held services) and runs
  `stop -> restore -> start` before every evaluation (`Evaluator` state hook). Each restore is an activity
  keyed by run, runtime and evaluation, so its `CompositeBarrierReport` is the stored receipt; the run report
  lists every barrier report (`composite_barriers`). A failed barrier raises `ValidationFailedError` with the
  finding codes and the application stays stopped. The single-store dataset path (introspection, synthesis,
  reduction) is skipped for a composite case and recorded as a limitation.
- Redis: `bugclone_dependencies.redis_composite.RedisCompositeStore` wraps `RedisAdapter` (sentinel-guarded
  reset, allowlisted seed commands); key templates are matched by `bugclone_domain.models.platform` helpers
  that the runner's Redis observation uses as well.

## Contracts

Adapter protocol vN, capability manifest schema, LogicalEntityMap schema.

Contracts 0.13 (additive): `AppSpec.composite` (`CompositeDatasetSpec`, `CompositeStoreRef`) and
`LaunchManifest.held_services`, both omitted from the wire while unset, so existing app specs and launch
manifests keep their hashes.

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
state, refusal while running and a dangling reference that keeps the application stopped. Reproduction
path: unit tests of the policy compiler, the runner's held services and store commands, the orchestrator's
composite restore and the evaluator hook with recording fakes; a Docker test (`bctest-` sandbox with
PostgreSQL, MongoDB, Redis and a synthetic application) drives the orchestrator's composite restore through
the real `DockerRunner`: the application is not running at provision time, starts only after release, sees
the joined state, and a dangling reference keeps it stopped. A Redis Docker test proves PostgreSQL + Redis
through `RedisCompositeStore`.

Test selectors (traceability): `packages/adapter-sdk/tests`, `adapters/datastores/tests`, `adapters/apps/tests`, `adapters/dependencies/tests`, `adapters/devices/tests`, `packages/domain/tests`, `apps/cli/tests`, `mcp/server/tests`, `workers/orchestrator/tests`, `workers/runner-launcher/tests`.

## Checklist

- [x] Every requirement in the spec front matter is covered by at least one task. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [x] Acceptance groups are mapped in `specs/traceability.yaml`. (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))
- [ ] Contracts changed first and `just spec-contract-check` is green.
- [ ] Tests written before behavioural code and marked with `@pytest.mark.req`.
- [ ] Security notes reviewed against docs/security-model.md.
- [ ] Documentation and CHANGELOG updated; evidence recorded for non-test methods.
