# Traceability test selectors aligned with the tests that carry the IDs (2026-12-23)

Automated agent record. It is not a maintainer acceptance: accepting this evidence is a maintainer decision.

## What changed

`scripts/spec/check_traceability.py --release` reported 23 requirement IDs whose tests (by
`@pytest.mark.req` or a `[ID]` title) lie outside the `test_selectors` of their entry in
[`specs/traceability.yaml`](../../specs/traceability.yaml). Each of those tests was read and checked against
the Master text of the ID; every one exercises the requirement it names, so no marker was changed and
no test was removed. The selectors below were added to the entries, and the plans of the affected
features name them on their `Test selectors (traceability)` line.

| ID | Selectors added | Test files that were outside |
|---|---|---|
| FP-07 | `tests/e2e` | `tests/e2e/test_browser_demo_tooling.py` |
| FP-09 | `tests/e2e` | `tests/e2e/test_browser_demo_tooling.py` |
| FP-12 | `tests/e2e` | `tests/e2e/test_events_example.py` |
| FP-14 | `tests/e2e` | `tests/e2e/test_events_example.py` |
| FP-17 | `tests/e2e` | `tests/e2e/test_fix_compare_tooling.py` |
| FP-26 | `apps/api/tests`, `workers/orchestrator/tests`, `workers/runner-launcher/tests` | `apps/api/tests/test_operator_token_import.py`, `workers/orchestrator/tests/test_runner_wiring.py`, `workers/runner-launcher/tests/test_build_base_images.py`, `workers/runner-launcher/tests/test_kubernetes.py`, `workers/runner-launcher/tests/test_kubernetes_worker.py`, `workers/runner-launcher/tests/test_live_cluster.py`, `workers/runner-launcher/tests/test_live_gvisor_docker.py` |
| FP-27 | `apps/api/tests`, `benchmarks/runner/tests`, `workers/orchestrator/tests` | `apps/api/tests/test_list_query_counts.py`, `apps/api/tests/test_rate_limit_backends.py`, `benchmarks/runner/tests/test_ops_latency.py`, `workers/orchestrator/tests/test_durability.py` |
| FR-07 | `benchmarks/runner/tests`, `tests/contract` | `benchmarks/runner/tests/test_stack_backend.py`, `tests/contract/test_discovery_demo.py` |
| FR-25 | `adapters/devices/tests`, `packages/engine-bridge/tests` | `adapters/devices/tests/test_devices_ios.py`, `adapters/devices/tests/test_devices_target.py`, `adapters/devices/tests/test_native_gate_ios.py`, `packages/engine-bridge/tests/test_native_gate_windows.py` |
| FR-36 | `packages/privacy/tests` | `packages/privacy/tests/test_gate_tar.py` |
| FT-09 | `packages/domain/tests`, `tests/e2e` | `packages/domain/tests/test_oracle_fault_proxies.py`, `tests/e2e/test_events_example.py` |
| FT-12 | `apps/web`, `tests/e2e`, `workers/orchestrator/tests`, `workers/runner-launcher/tests` | `apps/web/src/features/runs/runs.test.tsx`, `tests/e2e/test_fix_compare_tooling.py`, `workers/orchestrator/tests/test_replay.py`, `workers/runner-launcher/tests/test_sandbox_exec.py` |
| FT-20 | `workers/runner-launcher/tests` | `workers/runner-launcher/tests/test_hardened_dns.py`, `workers/runner-launcher/tests/test_kubernetes.py`, `workers/runner-launcher/tests/test_kubernetes_worker.py`, `workers/runner-launcher/tests/test_live_cluster.py`, `workers/runner-launcher/tests/test_live_gvisor_docker.py` |
| FT-21 | `workers/runner-launcher/tests` | `workers/runner-launcher/tests/test_live_cluster.py` |
| NFR-05 | `workers/runner-launcher/tests` | `workers/runner-launcher/tests/test_live_cluster.py` |
| NFR-12 | `workers/runner-launcher/tests` | `workers/runner-launcher/tests/test_kubernetes_worker.py` |
| T-09 | `workers/orchestrator/tests` | `workers/orchestrator/tests/test_datasets.py`, `workers/orchestrator/tests/test_reproduce_workflow.py` |
| T-11 | `adapters/devices/tests` | `adapters/devices/tests/test_devices_android.py` |
| T-13 | `adapters/apps/tests` | `adapters/apps/tests/demos/test_demo_static.py` |
| T-17 | `tests/contract` | `tests/contract/test_sample_capsules.py` |
| T-18 | `apps/web` | `apps/web/src/features/runs/runs.test.tsx` |
| T-19 | `workers/runner-launcher/tests` | `workers/runner-launcher/tests/test_wave4_units.py` |
| TH-09 | `packages/sdk-typescript/tests` | `packages/sdk-typescript/tests/config.test.ts`, `packages/sdk-typescript/tests/signing.test.ts` |

## Test run

Run on the base commit `039c406a` plus this change, Windows 11 host (Application Control), Python 3.12.9,
Node v26.13.0. Every test that was outside its selectors was run:

* `python -m pytest -p no:cacheprovider -q --junitxml=selectors-py-junit.xml <the 102 node IDs>`:
  114 tests (parametrized), 96 passed, 0 failed, 18 skipped.
* `vitest run tests/config.test.ts tests/signing.test.ts` in `packages/sdk-typescript`: 38 tests, 38 passed.
* `vitest run src/features/runs/runs.test.tsx` in `apps/web`: 19 tests, 19 passed. The worktree had no
  installed `node_modules`; the dependencies of the main checkout were linked in for the run (the test
  files were identical to the base commit).

The passing tests are saved in
[`data/traceability-selectors-results-2026-12-23.json`](data/traceability-selectors-results-2026-12-23.json)
(`scripts/spec/analyze.py --save-results`).

### Skipped on this host (not run, not counted as passing)

* `workers/runner-launcher/tests/test_live_cluster.py`: 8 tests, `BUGCLONE_CLUSTER_LIVE=1` not set (no live
  Kubernetes cluster on this host). Their last live run is recorded in
  [stage-24-cluster-gvisor-2026-12-22.md](stage-24-cluster-gvisor-2026-12-22.md).
* `workers/runner-launcher/tests/test_live_gvisor_docker.py`: 8 parametrized tests, `BUGCLONE_GVISOR_LIVE=1`
  not set (no gVisor runtime on this host).
* `adapters/devices/tests/test_devices_target.py::test_resolve_build_refuses_missing_escaping_and_changed_builds`:
  symbolic links are not available on this host.
* `workers/orchestrator/tests/test_datasets.py::test_the_engine_synthesizes_the_revenue_trigger_with_the_counted_rows`:
  the `bugclone-engine` binary is not built on this host (remediation: `just build-engine`; not built because
  the disk of this host is nearly full).

## Analyze records

The `analyze.md` of every feature whose trace entries changed was regenerated with
`scripts/spec/analyze.py --write`, giving the results bundle each record already used plus the run above:

* `final-unit-results-2026-12-22.json` (see [final-task-derivation-2026-12-22.md](final-task-derivation-2026-12-22.md)):
  002, 003, 005, 006, 008, 010, 011, 014, 015, 017, 019, 022;
* `section-17-followup-results-2026-12-22.json` (see [section-17-followup-2026-12-22.md](section-17-followup-2026-12-22.md)):
  004, 007;
* `final-unit-results-2026-12-22.json` together with `demo-19-8-events-fault-proxy-results-2026-12-23.json` (see
  [demo-19-8-events-fault-proxy-2026-12-23.md](demo-19-8-events-fault-proxy-2026-12-23.md)): 018.

The other features' records are unchanged: their inputs did not change.
