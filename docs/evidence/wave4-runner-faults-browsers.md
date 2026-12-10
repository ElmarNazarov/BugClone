# Evidence: wave 4 runner (fault proxy, cross-browser engines, experiments, Redis seeds)

| Field | Value |
| --- | --- |
| Produced by | an automated coding agent (the wave 4 runner implementer). This is an automated agent record. It is not a maintainer review or approval, and maintainer acceptance is pending. |
| Report date | 2026-12-09, between 10:23Z and 11:02Z (UTC times per run below) |
| Branch / commit | `wave4/runner`. The final runs used `db4ce47`; the evidence file is committed after it |
| Host | Windows 11 Pro 10.0.26300 (`Windows-11-10.0.26300-SP0`), Python 3.12.9 (uv workspace), Node 26.13.0, pnpm 10.34.10 |
| Docker | client and server 29.7.2, `linux/amd64`, Docker Compose 5.4.0 |
| Images (local ids) | `bugclone/runner:dev` `sha256:e5fdf87f08c0d232895fecdf69fe827950a6cee38101a4a9025f84b72c16ac09` (rebuilt by the runner Docker suite at 10:42:40Z); `bugclone/engine:dev` `sha256:e5ea1188efcedd96d69d2a71a44e011c2ad57869f91a458b11606878c623f7c4`; `bugclone/fault-proxy:dev` `sha256:11d8590ad49be4c998a6d2cbefe46649a26c50b0463919576cda0cdfaa7459ef`; `bugclone/browser-runner:dev` `sha256:5d6755eca48d9befe5566b4ddc2fd238ac114202763f001dc5d53faee7ff21b0` (with the fixed font profile); `postgres:17.5-alpine` `sha256:6567bca8d7bc8c82c5922425a0baee57be8402df92bae5eacad5f01ae9544daa`; `python:3.12.12-slim-bookworm` `sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c`; `redis:7.4-alpine` `sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe` |
| Data | synthetic only: the `examples/demo-order-system` reference dataset (order 1042, ordered 15), synthetic Redis keys under `shop:`, synthetic e-mail addresses on reserved domains |
| Environment | `BUGCLONE_ENGINE_IMAGE=bugclone/engine:dev`; every test used a temporary short-path `BUGCLONE_HOME`; Docker resources of these tests carried `bctest-` executor labels and were force-removed |

Windows Smart App Control blocks the workspace interpreter `.venv\Scripts\python.exe` on this host.
Python therefore ran as the base uv CPython 3.12.9, with the workspace site-packages added through
`PYTHONPATH`; `uv run python -m pytest` cannot start here. Other agents ran their own Docker
workloads on the same host at the same time, for example executor `bctest-w4n-*`, which this run
did not create and did not touch. All times are wall-clock under that shared load.

## 1. Experiments end to end in Docker (FP-14, FP-07, FT-05, FT-09, FT-11)

Command (final run, 10:55:14Z to 11:01:56Z, commit `db4ce47`):

```
BUGCLONE_ENGINE_IMAGE=bugclone/engine:dev python -m pytest -p no:cacheprovider \
  workers/orchestrator/tests/test_e2e_experiments_docker.py -s -q --durations=5
```

Result: **2 passed, 0 failed, 0 skipped in 395.65 s**. The test call times were 130.52 s for
`test_fault_injection_runs_the_strict_plan_behind_the_sandbox_proxy` and 253.00 s for
`test_cross_browser_judges_each_engine_on_the_demo_ui`. A first run of the same file
(10:23:55Z to 10:32:32Z, code at `52b95d0` plus this test file) also gave **2 passed in
512.44 s**, with identical verdicts and counts.

### Fault injection on the Demo Order System

The case was reproduced first, VERIFIED_REPRODUCTION through the API, with the plan and build
egress approved by the test as the human principal. The test then posted a `fault_injection`
experiment with three attempts and this profile:

- target `api`, inbound, seed 11;
- scenario 0: `delay` 300 ms ± 100 ms jitter on `GET`;
- scenario 1: `failure` `timeout` at rate 1.0, scoped to `/orders/9999`, a path the plan never
  calls.

The proxy ran from `bugclone/fault-proxy:dev`, built from the current sources by the test.

Raw `E2E-SUMMARY` values:

| Field | Value |
| --- | --- |
| `strict_verdict` | `VERIFIED_REPRODUCTION` |
| `match_count` / `sample_count` | 3 / 3 |
| `negative_control` | `PASS`, run under the same faults (`negative_control_under_faults: true`, asserted) |
| scenario 0 (`delay`) | acted in attempts [1, 2, 3], `delayed` events 6, matched when acted 3 |
| scenario 1 (`failure`) | acted in no attempt, no events |
| fault events in the stored `bugclone.fault-events.v1` artifact | 8 (attempts 1-3 and the negative control, attempt 4) |
| `fault_events_artifact_id` | present |

The test also asserted the following:

- every `delayed` event is a `GET` with a delay of 200-400 ms;
- no event path contains a query string;
- the profile fingerprint equals the domain `FaultProfile.fingerprint()`;
- no container with the test's executor label was left behind.

### Cross-browser on the demo UI (`/ui/orders/1042`)

The case was reproduced with `examples/demo-order-system/oracles/overshipment-ui.yaml`, the UI
oracle that checks the `shipment-summary` text. The test then posted a `cross_browser` experiment
with browsers chromium, firefox and webkit and 9 attempts, interleaved across the engines.

| Arm | strict verdict | matched / samples | negative control | engine version (pinned, matches) |
| --- | --- | --- | --- | --- |
| chromium | `VERIFIED_REPRODUCTION` | 3 / 3 | `PASS` | 161.0.8219.4 (161.0.8219.4, true) |
| firefox | `VERIFIED_REPRODUCTION` | 3 / 3 | `PASS` | 162.0.1 (162.0.1, true) |
| webkit | `VERIFIED_REPRODUCTION` | 3 / 3 | `PASS` | 27.2 (27.2, true) |

- Experiment `strict_verdict`: `VERIFIED_REPRODUCTION`, taken from the chromium arm, the engine
  of the verified plan.
- `engine_specific`: `false`. The overshipment defect is server-side, so every engine shows it.
- Each engine profile recorded Playwright 1.66.1, `font_profile` `bugclone-fixed-fonts-v1` and
  the image digest `sha256:5d6755eca48d9befe5566b4ddc2fd238ac114202763f001dc5d53faee7ff21b0`.
- An engine-specific failure, where one engine reproduces and another does not, and an engine
  that cannot run (a blocked arm naming the exact image) are covered by the unit tests in §5,
  with runner doubles. Every engine of the real image could run, so the end-to-end run did not
  exercise either path.

## 2. Runner Docker suite (FP-14, FP-13, FP-07, existing runner coverage)

Command (10:42:07Z to 10:51:43Z):

```
python -m pytest -p no:cacheprovider workers/runner-launcher -m docker -q
```

Result: **23 passed, 243 deselected in 573.50 s**. The suite includes:

- `tests/test_fault_proxy_docker.py`:
  - an attached proxy delays and fails callers under its seed, logs `FaultEvent`s per attempt
    and detaches with the original aliases restored;
  - manifest fault proxies are placed at provision and removed with the sandbox;
  - the real browser-runner probe reports exact engine versions.
- `tests/test_docker_seeding.py::test_redis_seed_plans_flush_and_load_the_dedicated_instance`
  (FP-13):
  - a `bugclone.redis-fixture.v1` document with hash, string + TTL, list and zset keys loads
    after a FLUSHALL, and a stale key is removed;
  - `redis_commands` arguments containing quotes, a backslash and non-ASCII text survive
    redis-cli;
  - `CONFIG SET` is refused as `fixture_rejected` without flushing;
  - a failing `ZADD` is reported as line 2, class `err`, without its value.
  - The Redis test alone also passed in a separate run (1 passed in 44.84 s).
- All existing runner Docker tests: demos, isolation, cleanup, the reaper, browser I/O, and
  MySQL/MongoDB seeds.

## 3. Adapter and browser-runner Docker suites

| Command | Window (UTC) | Result |
| --- | --- | --- |
| `python -m pytest -p no:cacheprovider adapters/dependencies adapters/apps adapters/datastores -m docker -q` | 10:51:43 to 10:55:06 | **39 passed**, 339 deselected in 200.66 s |
| `python -m pytest -p no:cacheprovider packages/browser-runner -m docker -q` (first run) | 10:32:46 to 10:34:02 | 4 passed, **1 failed**. The new vitest check read `fonts.conf` from a repository path that does not exist inside the image's `test` stage. Fixed in `6f3790b`: the check reads the installed copy there. |
| same command (after the fix) | 10:34:22 to 10:35:25 | **5 passed** in 61.21 s |

The browser-runner Docker tests rebuild `bugclone/browser-runner:dev`, including the build-time
fontconfig assertion. They also check:

- `screenshot_diffs` of the three-engine plan: firefox and webkit diffed against chromium, all
  comparable at 1024x700, with `font_profile` `bugclone-fixed-fonts-v1`;
- the probe's `expected_version` / `version_matches` / `font_profile`;
- the real-browser vitest suite inside the image.

Probe of the rebuilt image, run directly
(`docker run --rm --network none --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges:true bugclone/browser-runner:dev --probe`):
Playwright `1.66.1`, `font_profile` `bugclone-fixed-fonts-v1`, chromium `161.0.8219.4`, firefox
`162.0.1` and webkit `27.2`, each equal to its pin (`version_matches: true`).

## 4. Unit suites of the changed packages

| Command | Result |
| --- | --- |
| `python -m pytest -q -p no:cacheprovider workers/runner-launcher adapters/dependencies adapters/apps adapters/datastores packages/browser-runner -m "not docker"` | **579 passed, 3 skipped**, 67 deselected in 56.14 s. The skips are host limits: no symlink privilege for unprivileged users. |
| `BUGCLONE_ENGINE_IMAGE=bugclone/engine:dev python -m pytest -q -p no:cacheprovider workers/orchestrator/tests/test_experiments.py` | **23 passed** in 38.03 s |
| `pnpm test` in `packages/browser-runner` (vitest) | **87 passed** (9 files) |
| `pnpm -r --no-bail test` | browser-runner 87, sdk-typescript 202, capture-extension 104 and web 156 passed (549 tests). **1 suite failed to load**: `packages/sdk-typescript/tests/real-api.test.ts`. Its harness starts `.venv\Scripts\python.exe`, which Application Control blocks on this host (`os error 4551`). The package was not changed by this work. |

## 5. Whole non-docker suite

Command (10:41:54Z to 10:52:47Z, concurrently with the runner Docker suite):

```
BUGCLONE_ENGINE_IMAGE=bugclone/engine:dev python -m pytest -q -p no:cacheprovider \
  -m "not docker and not e2e and not slow and not integration"
```

Result: **2860 passed, 11 failed, 3 skipped, 153 deselected in 643.32 s**.

None of the 11 failures is in a file changed by this work.

- 10 failures come from child Python processes that cannot import the workspace packages under
  this host's interpreter workaround. The isolated re-run below printed `No module named
  bugclone_mcp` and the validator's `exit code 1`.
  - `apps/api/tests/test_uploads_real.py`: 4 tests, `validator_crashed` (the isolated validation
    subprocess).
  - `workers/media-worker/tests/test_sniff_validate.py::test_isolated_validation_matches_in_process`.
  - `mcp/server/tests/test_stdio_transport.py`: 3 tests.
  - `benchmarks/runner/tests/test_stack_backend.py`: 2 tests, `ERROR` instead of
    `BLOCKED`/`TIMEOUT`.
- 1 failure was load-related:
  `workers/orchestrator/tests/test_durability.py::test_queue_overload_is_bounded_by_slots_and_project_caps_and_drains_cleanly`.
  It passed when re-run alone, both during this work (1 passed in 10.55 s) and in the isolated
  re-run below.

An isolated re-run of four of them (one per group) gave **3 failed, 1 passed**. The durability
test passed; the other three failed again for the reasons quoted above.

## 6. Static checks

- `ruff check` and `ruff format --check` over the following report no findings:
  - `workers/runner-launcher`, `adapters/dependencies`, `adapters/apps`, `adapters/datastores`,
    `packages/browser-runner/integration`;
  - `workers/orchestrator`, which includes the new `experiments.py` and its tests.
- `mypy src` in `workers/runner-launcher`: no issues in 33 source files.
- `mypy` on `workers/orchestrator/src/bugclone_orchestrator/experiments.py`: no issues.
- `mypy src` in `adapters/dependencies` reports 49 errors in 12 files, and `adapters/apps` reports
  1 (`compose.py:80`).
  - These come from domain base classes typed as `Any` in this host's interpreter setup
    (`Class cannot subclass "StrictModel"`), in code this work did not change.
  - The one error in a changed file (`sandbox_proxy.py`, an `Any` return from
    `asyncio.start_unix_server`) was fixed in `db4ce47`.
- `tsc -p tsconfig.json --noEmit` in `packages/browser-runner`: clean.
- `scripts/spec/check_traceability.py`: `OK`, with warnings that FP-07, FP-13, FP-14, FT-05,
  FT-09 and BD-13 have tests outside their declared `test_selectors` (`specs/traceability.yaml`
  is outside this work's ownership).
- `scripts/spec/validate.py`: `OK`. `scripts/spec/check_contract_drift.py`: `OK`.

## 7. Not run or not covered here

- The `event_order`, `differential` and `version_variant` experiment kinds were exercised only by
  unit tests with runner doubles: `workers/orchestrator/tests/test_experiments.py` and the pure
  permutation helpers. No Docker end-to-end run covers them.
  - The demo applications have no event plans, so the positive `event_order` path has no test
    at all. Only its blocked path and its permutation rules are tested.
- The live Kubernetes profile was not run, because no cluster is reachable. That profile refuses
  fault proxies by policy.
- The gVisor (`runsc`) hardened profile is not available on this host.
