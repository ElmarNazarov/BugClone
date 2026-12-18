# Evidence: wave 3 orchestration (experiments, fix proposals, discovery verification, portable replay, durability)

| Field | Value |
| --- | --- |
| Produced by | an automated coding agent (wave 3 orchestration implementer). This is not a maintainer review or approval. |
| Report date | 2026-11-19 (final Docker run 02:19:26Z to 02:46:46Z UTC) |
| Branch / commit | `wave3/orchestration` at `cbfa3b7`; the evidence file itself is committed after it |
| Host | Windows 11 Pro 10.0.26300 (`Windows-11-10.0.26300-SP0`), Python 3.12.9 (uv workspace) |
| Docker | client and server 29.7.2, `linux/amd64`, Docker Compose 5.4.0 |
| Images | `bugclone/runner:dev` `sha256:73b32ea29d2f532265a4a30f86bc1b4555885a659da1fee0d4c128b9dd326103`; `bugclone/engine:dev` `sha256:e036a2231d0bf398fa848bd5830d46b5091acc736f57faaeffbaf45ac8b3d415`; `postgres:17.5-alpine` `sha256:6567bca8d7bc8c82c5922425a0baee57be8402df92bae5eacad5f01ae9544daa`; `python:3.12.12-slim-bookworm` `sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c` |
| Data | synthetic only: `examples/demo-order-system` and `examples/warehouse-crm` reference datasets, synthetic accounts, tokens minted at seed time inside the sandbox |
| Environment | `BUGCLONE_ENGINE_IMAGE=bugclone/engine:dev`; every test used a temporary short-path `BUGCLONE_HOME`; Docker resources had the executor label prefix `bctest-` |

Other agents ran their own Docker workloads on the same host at the same time (executor label
`worker-<host name>`, the default derived from the host name). The numbers below are wall-clock times under that shared load.

## 1. Docker end-to-end (final run, all suites in one invocation)

Command:

```
BUGCLONE_ENGINE_IMAGE=bugclone/engine:dev uv run python -m pytest -q -rP -p no:cacheprovider \
  workers/orchestrator/tests/test_e2e_orchestration_docker.py \
  workers/orchestrator/tests/test_e2e_docker.py \
  packages/discovery/tests/test_docker_e2e.py --durations=10
```

Result: **5 passed, 0 failed, 0 skipped in 1636.13 s**.

| Test | Phase | Seconds |
| --- | --- | --- |
| `test_e2e_orchestration_docker.py::test_warehouse_campaign_finding_is_verified_only_through_discovery_verify` (a) | setup (campaign plus verification, shared module fixture) | 1068.52 |
| `test_e2e_orchestration_docker.py::test_warehouse_capsule_replays_offline_on_a_fresh_home_without_model_calls` (c) | call | 29.74 |
| `test_e2e_orchestration_docker.py::test_demo_flaky_repeat_experiment_runs_strict_attempts_in_docker` (b) | call | 107.81 |
| `test_e2e_docker.py::test_demo_order_system_reproduces_replays_and_verifies_the_fix` (existing) | call | 134.59 |
| `packages/discovery/tests/test_docker_e2e.py::test_docker_campaign_finds_both_planted_defects_and_hands_one_off` (existing) | call | 284.32 |

After the run, `docker ps -a` showed no container with a `bctest-` executor label.

### (a) warehouse-crm campaign to VERIFIED_DEFECT

Raw `E2E-SUMMARY` line from the test (formatted here, values unchanged):

- Campaign: `status COMPLETED`, `stop_reason completed`, `episodes_done 8`, `actions_done 109`.
- Approvals decided through the API during the run: `LAUNCH_PLAN` ×3 and `ENABLE_DEPENDENCY_EGRESS` ×3, plus `START_DISCOVERY` before it.
- Findings, 15 in total:
  - strict, `VERIFIED_DEFECT`:
    - `allocation-lte-order-v1` (occurrences 1);
    - `shipped-lte-order-v1` (occurrences 4);
    - `shipment-idempotency-v1` (occurrences 2).
  - observation, `NEEDS_ORACLE_REVIEW`:
    - `builtin-idempotency` (1);
    - `inferred-sales_orders-shipped_quantity-le-allocated_quantity` (4).
  - `EXPECTED_BEHAVIOR`:
    - `builtin-expected-rejection` ×9 groups;
    - `buyer-cannot-allocate-v1` (1).
- `DISCOVERY_VERIFY` runs, 3 in total. Every one was `VERIFIED_REPRODUCTION` with `matched_replays 3` / `total_replays 3`, `negative_control PASS` and a packaged capsule. Every capsule's export gate was `NEEDS_REVIEW`, one high-entropy finding: the `app_spec_hash` digest in `app/launch-template.yaml`. Export therefore waits for the `EXPORT_CAPSULE` approval.
- The test asserts that `VERIFIED_DEFECT` appears only on findings that have a `DISCOVERY_VERIFY` run which the verification gate judged VERIFIED. No other finding has that status.

### (c) offline replay of the warehouse capsule on a fresh home

- `replay_capsule(..., require_signature=True)` ran on a new empty `BUGCLONE_HOME`:
  - all `BUGCLONE_LLM_*` variables were removed;
  - the browser image was set to an absent tag;
  - a counter wrapped every model client entry point.
- Result:
  - `verdict VERIFIED_REPRODUCTION`, `repetitions 3`, `matches_capsule true`;
  - `negative_control PASS`;
  - prerequisites `10/10 ok`;
  - **model calls 0**;
  - 29.6 s.
- Recorded limitations:
  - "the source is an explicit directory: its snapshot hash was not verified, only its lockfiles";
  - "image of service db is tag-pinned (postgres:17.5-alpine), not digest-pinned".

### (b) flaky experiment on demo-order-system

- `flaky_repeat`, 5 attempts:
  - `strict_verdict VERIFIED_REPRODUCTION`, `match_count 5` / `sample_count 5`;
  - `confidence_interval [0.565518, 1.0]`, `match_rate 1.0`;
  - `negative_control PASS`.
- A `fault_injection` experiment in the same test ended `FAILED` with `NOT_EVALUATED`. Its blocked reasons:
  - "unsupported: fault injection needs a runner fault hook ... the Docker runner cannot place it inside the sandbox network and reroute a service through it yet";
  - "remediation: use flaky_repeat, or reproduce the fault with an approved dependency stub (FP-10)".

  This is the honest unsupported path. It is not a success.

### Earlier runs of the same Docker suite (what failed and what was changed)

- (a) first run: the campaign stayed `QUEUED`. The test executor loaded no worker plug-ins. Fixed in the test: `stack.executor(plugin_entry_points=None)`.
- (a) second run: the verdict was `CANDIDATE`. For an action-triggered finding, the dataset negative control still matched. Fixed in `04551b5`: the negative control replays the recorded sequence without the violating step.
- (a) same run: the reduction stalled for 99 iterations, because the reducer re-proposed infrastructure-outcome candidates. Fixed in `c81e038`.
- (a) third and fourth runs:
  - `RetryLater: consecutive infrastructure failures while reducing`: a refused token issue was counted as infrastructure. Fixed in `c08f297`.
  - With verified verdicts, no capsule was packaged: the leak gate `BLOCKED` the adapter's AppSpec auth note. Fixed in `be228e1`.
- Warehouse-only rerun after `be228e1`: `2 passed, 1 deselected in 1111.29 s`.
- Before the final run:
  - flaky test alone: `1 passed in 130.03 s`;
  - existing e2e pair: `2 passed in 510.07 s`.

## 2. Durability drills (FT-21, `reliability` marker, no Docker)

Command: `uv run python -m pytest -q -p no:cacheprovider workers/orchestrator/tests/test_durability.py -m reliability --durations=4`

Result: **4 passed in 14.19 s**.

| Test | Seconds |
| --- | --- |
| `test_queue_overload_is_bounded_by_slots_and_project_caps_and_drains_cleanly` | 4.89 |
| `test_a_lost_worker_is_replaced_by_another_executor_without_repeats_or_a_second_result` | 3.14 |
| `test_an_api_restart_mid_run_loses_nothing_and_finishes_once` | 1.33 |
| `test_sandboxes_of_a_lost_worker_are_reaped_when_their_ttl_expires` | 0.78 |

These drills use a crashing or gated fake runner. They do not use Docker containers.

## 3. Non-Docker suites

- Owned packages:
  - Command: `uv run python -m pytest -q -p no:cacheprovider workers/orchestrator/tests packages/capsule/tests packages/discovery/tests apps/api/tests/test_discovery_api.py -m "not docker and not e2e and not slow and not integration"`
  - Result: **222 passed, 1 skipped, 5 deselected in 90.28 s**.
  - The skip: `packages/capsule/tests/test_inspect.py:271`, symlink creation is not permitted on this host.
- Whole repository:
  - Command: `uv run python -m pytest -q -p no:cacheprovider -m "not docker and not e2e and not slow and not integration"`
  - Result: **3 failed, 2540 passed, 17 skipped, 133 deselected in 344.50 s**.
  - The 3 failures are outside this work's ownership. They were known before this branch and come from the API discovery contract that other packages assume:
    - `mcp/server/tests/test_discovery.py::test_discovery_tools_report_unsupported_when_the_api_lacks_the_module`
    - `mcp/server/tests/test_discovery.py::test_discovery_tools_map_the_discovery_api`
    - `benchmarks/runner/tests/test_stack_backend.py::test_contract_missing_discovery_routes_block_with_remediation`

## 4. Static checks

| Command | Result |
| --- | --- |
| `uv run ruff check workers/orchestrator packages/discovery packages/capsule <owned API files>` | All checks passed |
| `uv run ruff format --check <same paths>` | 105 files already formatted |
| `uv run python -m mypy workers/orchestrator/src` | Success: no issues found in 35 source files |
| `uv run python -m mypy packages/capsule/src` | 3 errors, all on lines this branch did not change: `_serialize.py:42`, `signing.py:24`, `inspection.py:157` |
| `uv run python scripts/spec/check_traceability.py` | OK (with selector warnings) |
| `uv run python scripts/spec/check_contract_drift.py` | OK |
