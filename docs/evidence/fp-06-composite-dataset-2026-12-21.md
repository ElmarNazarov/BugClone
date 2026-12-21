# Automated agent run: composite multi-store datasets (FP-06, FT-04)

**Run recorded** 2026-12-21

> **Automated agent run, pending maintainer acceptance.** An automated agent specified and implemented
> ADAPT-04, ran the suites below and let `scripts/spec/analyze.py` derive the task state. It accepts
> nothing and records no maintainer decision.

| Field | Value |
|---|---|
| Scope | ADAPT-04 (016): FP-06, FT-04 |
| Earlier records | [open-tasks-013-022-2026-12-21.md](open-tasks-013-022-2026-12-21.md) and [sdd-10-convergence-review-2026-12-21.md](sdd-10-convergence-review-2026-12-21.md); their saved runs are reused for every test not re-run here |
| Saved run | [data/fp-06-composite-results-2026-12-21.json](data/fp-06-composite-results-2026-12-21.json) |
| Tree | branch `feat/fp-06-logical-entity-map` at `addc745` (on `main` `86abe01`) |
| Executed by | automated agent; not a maintainer review |
| Host | Windows 11 Pro 10.0.26300, Python 3.12 (uv workspace), Docker Desktop |

## Command

```
python -m pytest packages/domain/tests adapters/datastores/tests -q --junitxml=fp06-junit.xml
```

Result: 274 tests, 274 passed, 0 failed, 0 errors, 0 skipped. The Docker tests ran against
`postgres:16-alpine` and `mongo:7.0` in `bctest-ds-*` containers, which were removed afterwards.

## What proves FP-06 and FT-04

| Test | What it shows |
|---|---|
| `adapters/datastores/tests/test_docker_composite.py::test_pg_and_mongo_stay_consistent_across_reset_and_the_app_starts_only_after_the_barrier` | PostgreSQL + MongoDB: the application cannot start before the barrier; after release it sees the joined synthetic state; a restore while it runs is refused and touches nothing; after a stop the reset restores the same state (same barrier digest) |
| `adapters/datastores/tests/test_docker_composite.py::test_a_dangling_cross_store_reference_keeps_the_application_stopped` | a MongoDB order pointing to a PostgreSQL customer that does not exist yields a `dangling_reference` finding; the application never starts |
| `adapters/datastores/tests/test_docker_composite.py::test_a_store_that_rejects_its_fixture_fails_the_barrier_without_values` | a unique-index violation in one store fails the barrier with `load_failed` and no stored values in the report |
| `adapters/datastores/tests/test_composite_unit.py` (23 tests) | reset-before-load ordering, refusal while running, application started during the restore, missing/unmapped/duplicate identities, null and dangling references, bounded samples, partial reset/load, unobservable store, static validation of the fixture set |
| `packages/domain/tests/test_logical_entity_map.py` (14 tests) | the map is closed (declared stores, unique entities and bindings, cross-store references), the new `FixtureSet` fields stay off the wire while unset, the report bounds its samples |

## Limits

- The orchestrator's reproduction workflow still restores one PostgreSQL store; it does not yet drive
  `LoadBarrier`. FT-04 is proven at the datastore layer with a synthetic reader as the application.
- No Redis store driver ships with the barrier; the Redis dependency adapter can implement the
  `CompositeStore` protocol. FT-04 accepts PostgreSQL + MongoDB as one of its two pairs.
