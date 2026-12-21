# Automated agent run: composite datasets in the reproduction path (FP-06, FT-04)

**Run recorded** 2026-12-22

> **Automated agent run, pending maintainer acceptance.** An automated agent specified and implemented
> ADAPT-05, ran the suites below and let `scripts/spec/analyze.py` derive the task state. It accepts
> nothing and records no maintainer decision.

| Field | Value |
|---|---|
| Scope | ADAPT-05 (016): FP-06, FT-04 |
| Earlier records | [fp-06-composite-dataset-2026-12-21.md](fp-06-composite-dataset-2026-12-21.md), [open-tasks-013-022-2026-12-21.md](open-tasks-013-022-2026-12-21.md) and [sdd-10-convergence-review-2026-12-21.md](sdd-10-convergence-review-2026-12-21.md); their saved runs are reused for every test not re-run here |
| Saved run | [data/fp-06-orchestrator-barrier-results-2026-12-22.json](data/fp-06-orchestrator-barrier-results-2026-12-22.json) (passing tests only) |
| Tree | branch `feat/fp-06-orchestrator-barrier` at `c828333` (on `main` `75aec14`); the Docker test's failure message was made more informative after the first run |
| Executed by | automated agent; not a maintainer review |
| Host | Windows 11 Pro 10.0.26300, Python 3.12 (uv workspace), Docker Desktop shared with other agents |

## Commands and results

```
python -m pytest packages/domain/tests packages/adapter-sdk/tests adapters/dependencies/tests adapters/datastores/tests \
  workers/runner-launcher/tests/test_composite_runner.py workers/orchestrator/tests/test_composite_restore.py \
  workers/orchestrator/tests/test_composite_docker.py --junitxml=fp06-orchestrator-junit.xml
```

463 tests: 428 passed, 0 failed, 4 errors, 31 skipped. The shared Docker engine stopped answering for a
while (`docker info` and `docker image inspect` timed out after 30 s), so the Docker tests of
`adapters/datastores` skipped ("Docker engine is not available") and three Redis dependency tests plus
`test_composite_docker.py` errored in their fixtures. Those files were re-run:

```
python -m pytest adapters/datastores/tests/test_docker_composite.py adapters/datastores/tests/test_docker_composite_redis.py \
  adapters/dependencies/tests/test_deps_redis.py workers/orchestrator/tests/test_composite_docker.py \
  --junitxml=fp06-orchestrator-docker-junit.xml
```

12 tests: 11 passed, 1 failed. The failure: in `test_composite_docker.py`, the last restore (the dangling
cart) reported `load_failed` for the Redis store instead of `dangling_reference`; the application stayed
stopped as required. The finding carries only the exception type, so the cause is not recorded; the
Docker engine was slow at that time (MongoDB loads took about 30 s). The same test passed before this run
(once during development) and in two runs after it, one of them recorded:

```
python -m pytest workers/orchestrator/tests/test_composite_docker.py --junitxml=fp06-orchestrator-docker2-junit.xml
```

1 test: 1 passed. This is reported as a possibly load-dependent flake that is not explained.

Regression suites run without JUnit output on the same tree: `workers/orchestrator/tests`,
`packages/adapter-sdk/tests` and `adapters/apps/tests` without Docker markers: 379 passed, 4 skipped
(symbolic links need a privilege this host does not grant); `workers/runner-launcher/tests` without Docker
markers: 250 passed, 1 skipped (no reachable Kubernetes cluster). Ruff and mypy of the touched modules,
`validate.py`, `check_traceability.py`, `check_contract_drift.py` and `workflow_guard.py --base origin/main`
passed.

## What proves FP-06 and FT-04 in the reproduction path

| Test | What it shows |
|---|---|
| `workers/orchestrator/tests/test_composite_docker.py::test_three_store_dataset_is_restored_behind_the_barrier_before_the_application_starts` | real `DockerRunner` sandbox (PostgreSQL, MongoDB, Redis, a synthetic application) with the manifest from the orchestrator's compiler: the application is held back at provisioning, starts only after the orchestrator's `CompositeRestorer` released the barrier and then sees the restored state; after a mutation a second restore stops it, restores the same state (same digest) and starts it again; a dangling cross-store reference keeps it stopped |
| `workers/orchestrator/tests/test_composite_restore.py::test_reproduce_restores_the_composite_dataset_before_every_evaluation` | the reproduction workflow (API, outbox, executor, real oracle, runner double) restores every store behind the barrier before every evaluation, records each barrier report as a run event and in the run report, and records the single-store limitation |
| `workers/orchestrator/tests/test_composite_restore.py::test_reproduce_fails_without_starting_the_application_when_the_barrier_stays_closed` | a closed barrier fails the run (`CompositeBarrierFailed`, `VALIDATION_FAILED`); the application is never started and no plan runs |
| `workers/orchestrator/tests/test_composite_restore.py` (other tests) | loading and validating the declaration, stop-restore-start ordering, load rejections, the evaluator hook |
| `adapters/datastores/tests/test_docker_composite_redis.py` | PostgreSQL + Redis through `RedisCompositeStore` on real containers |
| `workers/runner-launcher/tests/test_composite_runner.py`, `packages/domain/tests/test_composite_app_spec.py`, `packages/adapter-sdk/tests/test_app_manifest_composite.py`, `adapters/dependencies/tests/test_redis_composite.py` | held services in the launch policy, in-container store commands, contracts 0.13, the app manifest |

## Limits

- Capsule replay and fix verification outside the reproduction workflow do not restore a composite dataset.
- Synthesis, reduction and the negative control stay single-store; composite cases skip them and record the
  limitation.
- The Kubernetes runner refuses held services (typed `UnsupportedError`).
- The full Docker stack end to end (`test_e2e_docker.py`) was not run with a composite case.
