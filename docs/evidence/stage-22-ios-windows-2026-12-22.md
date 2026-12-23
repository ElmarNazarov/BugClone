# Automated agent record: stage 22 gate for the iOS Simulator and the Windows/MSVC profile on GitHub-hosted runners

**Report committed** 2026-12-22

> **Automated agent record, pending maintainer acceptance.** The figures below come from the
> `native-ios-windows` workflow artifacts. Nothing here accepts FP-19, the stage 22 gate or the Windows profile.
> Results:
>
> * **iOS Simulator: three green runs** (run A on macOS arm64; runs D and E on macOS Intel, E being the
>   PR #52 check on the final code). The synthetic known
>   defect is `VERIFIED_REPRODUCTION`; the fixed build (negative control) is `NO_REPRODUCTION`.
> * **One iOS run failed the gate** (run C, macOS Intel). Two of its eight xcodebuild runs ended before
>   any test reported a result. Back then they counted as ordinary inconclusive runs, so the gate
>   correctly refused to verify. The product fix and the infrastructure retry came out of that run (see
>   below).
> * **Windows/MSVC profile: five green runs.**
> * Not covered: Android and Electron (another workflow), physical devices, and sandboxed (Docker) runs
>   on Windows. See "Not run / limits".

| Field | Value |
|---|---|
| Requirements | FP-19 / FT-15 (iOS simulator adapter on an authorized macOS worker); the Master stage 22 gate (one known defect and one negative control per native platform, §19.7); FR-25 (verification gate); FR-28 / T-07 (engine structural validation) on the Windows/MSVC host profile; FR-48 / NFR-01 (doctor) |
| Workflow | `.github/workflows/native-ios-windows.yml` (`workflow_dispatch`, weekly schedule, PRs that touch the gate). Verified from the temporary branch `verify/native-ios-windows`, which alone had a push trigger and was deleted afterwards |
| Harness | `scripts/dev/native_gate.py` (`ios`, `windows-msvc`); synthetic SwiftUI app in `adapters/devices/testdata/ios-cart` |
| Green runs | A: [51036040869](https://github.com/ElmarNazarov/BugClone/actions/runs/51036040869) (commit `77fce83`; iOS on `macos-15` arm64; Windows). D: [51068000320](https://github.com/ElmarNazarov/BugClone/actions/runs/51068000320) (the code of this PR before the rebase on main, commit `a55f97f`; iOS on `macos-15-intel`; Windows). E: [51089303279](https://github.com/ElmarNazarov/BugClone/actions/runs/51089303279) (the `pull_request` check of PR #52, merge commit `519ad39`; iOS on `macos-15-intel`; Windows). F: [51112446124](https://github.com/ElmarNazarov/BugClone/actions/runs/51112446124) (the `pull_request` check of the final PR commit `0f66fc6`; iOS on `macos-15-intel`, 97 min; Windows) |
| Other runs | B: [51040025396](https://github.com/ElmarNazarov/BugClone/actions/runs/51040025396) (commit `f326f44`). Windows was green. The iOS job **never started**: no hosted macOS arm64 runner took it, twice (GitHub annotation: "not acquired by Runner", capacity constraints). C: [51051417742](https://github.com/ElmarNazarov/BugClone/actions/runs/51051417742) (commit `a5da95d`). Windows was green; iOS **failed the gate**, see below. Earlier runs 51023933252, 51024476326, 51031083484, 51032212924 and 51034624941 failed or were cancelled while the harness was being fixed (see "Defects found by the real runs") |
| Executed by | automated agent; not a maintainer review |
| Raw data | [data/stage-22-ios-windows-2026-12-22/](data/stage-22-ios-windows-2026-12-22/): one folder per run, holding the gate reports (`ios.json`, `windows-msvc.json`), host facts, the doctor output, the engine build and the engine-bridge JUnit |

## How the verdict is produced

Each attempt becomes an `ExecutionReceipt` with one approved command action. The verdict comes only from
the product's deterministic path, never from the UI test or the harness:

1. **Baseline.** `DefaultOracleEvaluator` evaluates the first defect attempt against the declared
   reference failure. Its `MATCHED_FAILURE` signature becomes the baseline reference
   (`reference_from_result`).
2. **Replays.** Three more independent attempts are evaluated against that reference.
   * iOS: before each attempt the simulator is erased and the app reinstalled.
   * Windows: each attempt uses a fresh engine process.
3. **Negative control.** The first attempt on the fixed variant.
4. **Decision.** `aggregate_verification(required=3)` decides:
   * the `known-defect` case must be `VERIFIED_REPRODUCTION`;
   * the `negative-control` case (the same oracle, with the fixed variant as the target) must be
     `NO_REPRODUCTION`.
5. **Infrastructure outcomes.** An attempt whose receipt reports an infrastructure error is run again,
   at most twice, and is never judged. This is the orchestrator's `infra_retries` default. If the retries
   run out, the oracle judges the infrastructure outcome, and that outcome can never verify.
   * This rule exists since commit `a55f97f`. Run D used it once; runs A and C did not have it.

## iOS Simulator (FP-19)

**The app.** A synthetic SwiftUI cart: 2 × 40.00 + 2 × 10.00 = 100.00, with a "10% discount" button.

* The **defect build** applies the discount twice, so the total is 81.00.
* The **fixed build** (`BUGCLONE_FIXED`) shows 90.00.

The XCUITest only drives the UI and prints `BUGCLONE_OBSERVATION cartTotal=…`. The oracle check
`rule-total` is `command_json $.observations.cartTotal eq "90.00"`.

**Adapter path** (`IosSimulatorAdapter`):

1. `preflight`.
2. `start`: `simctl create`, `boot`, `bootstatus`, `install`.
3. `run_xcuitest`: `xcodebuild test-without-building`.
4. `reset`: `shutdown`, `erase`, `boot`, reinstall.
5. `stop`: `shutdown`, `delete`.

| Run | Runner | Xcode | Simulator runtime / device | Build defect / fixed | Gate wall time | Result |
|---|---|---|---|---|---|---|
| A | macos-15 arm64, 3 CPU, 7.0 GiB, macOS 15.8.3 | 16.4 | iOS 26.2, iPhone 16 | 35 s / 34 s | 1859.6 s | PASS |
| C | macos-15-intel x86_64, 4 CPU, 14.0 GiB, macOS 15.8.3 | 16.4 | iOS 26.2, iPhone 16 | 26 s / 24 s | 4265.8 s | FAIL (gate refused to verify) |
| D | macos-15-intel x86_64, 4 CPU, 14.0 GiB, macOS 15.8.3 | 16.4 | iOS 26.2, iPhone 16 | 30 s / 24 s | 4904.7 s | PASS |
| E | macos-15-intel x86_64, 4 CPU, 14.0 GiB, macOS 15.8.3 | 16.4 | iOS 26.2, iPhone 16 | 40 s / 33 s | 5060.5 s | PASS |

| Run | Case | Baseline | Replays | Negative control | Verdict | |
|---|---|---|---|---|---|---|
| A | known-defect | MATCHED_FAILURE | MATCHED_FAILURE, MATCHED_FAILURE, MATCHED_FAILURE | PASS | **VERIFIED_REPRODUCTION** | met |
| A | negative-control | PASS | PASS, PASS, PASS | NOT_RUN | **NO_REPRODUCTION** | met |
| C | known-defect | MATCHED_FAILURE | MATCHED_FAILURE, MATCHED_FAILURE, INCONCLUSIVE | PASS | **CANDIDATE** | NOT met |
| C | negative-control | PASS | PASS, INCONCLUSIVE, PASS | NOT_RUN | **INCONCLUSIVE** | NOT met |
| D | known-defect | MATCHED_FAILURE | MATCHED_FAILURE, MATCHED_FAILURE, MATCHED_FAILURE | PASS | **VERIFIED_REPRODUCTION** | met |
| D | negative-control | PASS | PASS, PASS, PASS | NOT_RUN | **NO_REPRODUCTION** | met |
| E | known-defect | MATCHED_FAILURE | MATCHED_FAILURE, MATCHED_FAILURE, MATCHED_FAILURE | PASS | **VERIFIED_REPRODUCTION** | met |
| E | negative-control | PASS | PASS, PASS, PASS | NOT_RUN | **NO_REPRODUCTION** | met |

Judged attempts. The columns are:

* **retry**: the infrastructure retry that produced the judged attempt;
* **cartTotal**: the total the UI test read;
* **xcuitest s**: wall time of `xcodebuild test-without-building`;
* **attempt s**: the attempt's wall time, including the erase, boot and reinstall before it.

| Run | Attempt | retry | cartTotal | xcodebuild exit | xcuitest s | attempt s |
|---|---|---|---|---|---|---|
| A | defect#0 | 0 | 81.00 | 0 | 115.946 | 115.952 |
| A | defect#1 | 0 | 81.00 | 0 | 72.284 | 238.372 |
| A | defect#2 | 0 | 81.00 | 0 | 45.754 | 247.213 |
| A | defect#3 | 0 | 81.00 | 0 | 64.837 | 261.067 |
| A | fixed#0 | 0 | 90.00 | 0 | 63.622 | 63.627 |
| A | fixed#1 | 0 | 90.00 | 0 | 92.089 | 190.886 |
| A | fixed#2 | 0 | 90.00 | 0 | 54.905 | 179.853 |
| A | fixed#3 | 0 | 90.00 | 0 | 61.697 | 207.56 |
| C | defect#0 | 0 | 81.00 | 0 | 224.945 | 224.952 |
| C | defect#1 | 0 | 81.00 | 0 | 91.793 | 385.743 |
| C | defect#2 | 0 | 81.00 | 0 | 141.018 | 584.764 |
| C | defect#3 | 0 | - | 65 | 308.754 | 750.245 |
| C | fixed#0 | 0 | 90.00 | 0 | 161.066 | 161.093 |
| C | fixed#1 | 0 | 90.00 | 0 | 172.879 | 632.123 |
| C | fixed#2 | 0 | - | 65 | 231.481 | 584.465 |
| C | fixed#3 | 0 | 90.00 | 0 | 171.695 | 454.13 |
| D | defect#0 | 0 | 81.00 | 0 | 155.544 | 155.552 |
| D | defect#1 | 0 | 81.00 | 0 | 176.548 | 479.434 |
| D | defect#2 | 0 | 81.00 | 0 | 146.168 | 460.524 |
| D | defect#3 | 0 | 81.00 | 0 | 123.667 | 486.1 |
| D | fixed#0 | 0 | 90.00 | 0 | 140.839 | 140.841 |
| D | fixed#1 | 0 | 90.00 | 0 | 234.382 | 548.899 |
| D | fixed#2 | 1 | 90.00 | 0 | 106.888 | 462.784 |
| D | fixed#3 | 0 | 90.00 | 0 | 202.03 | 533.846 |
| E | defect#0 | 0 | 81.00 | 0 | 212.045 | 212.051 |
| E | defect#1 | 0 | 81.00 | 0 | 195.612 | 822.11 |
| E | defect#2 | 0 | 81.00 | 0 | 221.739 | 793.803 |
| E | defect#3 | 0 | 81.00 | 0 | 177.839 | 589.24 |
| E | fixed#0 | 0 | 90.00 | 0 | 207.823 | 207.835 |
| E | fixed#1 | 0 | 90.00 | 0 | 95.497 | 522.688 |
| E | fixed#2 | 0 | 90.00 | 0 | 234.169 | 480.719 |
| E | fixed#3 | 0 | 90.00 | 0 | 152.422 | 483.978 |

**Run C.** `defect#3` and `fixed#2` printed `Testing started`, then xcodebuild exited 65 with no test case
result.

* The adapter returned them as ordinary unsuccessful runs, without observations. The oracle judged them
  `INCONCLUSIVE`, so `known-defect` became `CANDIDATE` (2 of 3 strict replays) and `negative-control`
  became `INCONCLUSIVE`. The gate did not verify, which is correct.
* The cause is not the app: every completed run on that runner read the expected total.
* This led to defect 3 below. In run D the same symptom hit `fixed#2` once
  (`xcodebuild exited 65 before any test reported a result`). That attempt was recorded under
  `infra_attempts`, retried on a freshly erased simulator, and the retry passed.

The three Intel runs took 71, 82 and 84 minutes of gate time. The arm64 run took 31.

## Windows/MSVC profile

**Toolchain.** `windows-latest`:

* the runner's Visual Studio, activated by `ilammy/msvc-dev-cmd` (pinned by SHA, v1.13.0);
* `rustup default stable-x86_64-pc-windows-msvc`;
* cargo pinned to the MSVC `link.exe`.

**Steps:**

1. Native engine build: `python -m bugclone_engine.build --mode native`.
2. `cargo test`, natively.
3. `bugclone doctor --json`.
4. The engine-bridge pytest suite against the MSVC binary.
5. The gate.

**Gate scenario.** "Delete order 12" on the synthetic shop dataset from `bugclone_engine.golden`:

* the defect keeps the order's items, which become orphans;
* the fixed path deletes them.

The oracle check `rule-dataset-valid` is `command_json $.valid eq true` on the `graph.validate` result of
the MSVC-built engine. Every engine answer is cross-checked with the Python reference
(`bugclone_engine.reference`). Results carry only the constraint kind, the table and the constraint name,
never row values.

| Run | Image | MSVC cl | rustc (host x86_64-pc-windows-msvc) | Build / cargo test | engine-bridge suite | doctor docker | Gate | Python reference agrees |
|---|---|---|---|---|---|---|---|---|
| A | win25-vs2026 20261213.340.1 | 19.52.37032 | 1.100.1 | 78 s / 109 s | 69 tests, 0 failures, 0 errors, 1 skipped | blocked (doctor_exit_code=13) | PASS: VERIFIED_REPRODUCTION / NO_REPRODUCTION | true |
| B | win25-vs2026 20261213.340.1 | 19.52.37032 | 1.100.1 | 69 s / 98 s | 69 tests, 0 failures, 0 errors, 1 skipped | blocked (doctor_exit_code=13) | PASS: VERIFIED_REPRODUCTION / NO_REPRODUCTION | true |
| C | win25-vs2026 20261213.340.1 | 19.52.37032 | 1.100.1 | 72 s / 112 s | 69 tests, 0 failures, 0 errors, 1 skipped | blocked (doctor_exit_code=13) | PASS: VERIFIED_REPRODUCTION / NO_REPRODUCTION | true |
| D | win25-vs2026 20261213.340.1 | 19.52.37032 | 1.100.1 | 87 s / 127 s | 69 tests, 0 failures, 0 errors, 1 skipped | blocked (doctor_exit_code=13) | PASS: VERIFIED_REPRODUCTION / NO_REPRODUCTION | true |
| E | win25-vs2026 20261213.340.1 | 19.52.37032 | 1.100.1 | 67 s / 111 s | 69 tests, 0 failures, 0 errors, 1 skipped | blocked (doctor_exit_code=13) | PASS: VERIFIED_REPRODUCTION / NO_REPRODUCTION | true |

Run D attempts. The other runs are identical in the raw data.

| Attempt | valid | violations | engine call s |
|---|---|---|---|
| defect#0 | false | fk_orphan public.order_items items_order_fk | 0 |
| defect#1 | false | fk_orphan public.order_items items_order_fk | 0.016 |
| defect#2 | false | fk_orphan public.order_items items_order_fk | 0 |
| defect#3 | false | fk_orphan public.order_items items_order_fk | 0.015 |
| fixed#0 | true | - | 0 |
| fixed#1 | true | - | 0.016 |
| fixed#2 | true | - | 0 |
| fixed#3 | true | - | 0.015 |

* **Skipped test.** The single skipped engine-bridge test is `test_engine_runs_in_locked_down_container`.
  The engine image needs a Linux Docker engine, and this one runs only Windows containers.
* **Binary hashes differ between runs:** A `f0d99efaf88a…`, B `d90e5fe14124…`, C `a2579c3a0efb…`, D `2709362a242b…`,
  E `b18f1cde3fd1…`.
  MSVC release builds of this workspace are not bit-for-bit reproducible across runners. Each run's gate
  used the binary that run built.

## Defects found by the real runs (fixed on this branch, tests first)

1. **`run_xcuitest` never reported success on a real simulator.**
   * Cause: `xcodebuild test-without-building` ends with `** TEST EXECUTE SUCCEEDED **`, but the adapter
     accepted only `** TEST SUCCEEDED **`. `XcuitestResult.succeeded` was always false (run 51023933252).
   * Test: `test_test_without_building_success_banner_counts_as_success`.
2. **`bugclone doctor` reported a Windows-containers Docker engine as "supported"** (run 51034624941).
   * Cause: the windows-latest engine runs only Windows containers, so the Linux sandbox, runner and
     browser images cannot start there.
   * Fix: doctor now reads `Server.Os` and reports `BLOCKED` with remediation. Runs A to D show
     `docker: blocked` with exit code 13 (required capabilities missing).
   * Test: `test_doctor_requires_an_engine_that_runs_linux_containers`.
3. **An xcodebuild run that dies before any test result was judged like an app result** (run C).
   * Fix: `XcuitestResult.infra_error` is now set in that case, and a failing test still counts as a
     result. The gate retries such attempts as infrastructure outcomes, as the orchestrator does.
   * Tests: `test_xcodebuild_failing_before_any_test_result_is_an_infrastructure_error` and
     `test_infrastructure_attempts_are_retried_like_the_orchestrator_and_never_judged`.
4. **The engine container test failed instead of skipping on a Windows-containers engine**
   (`no matching manifest for windows(10.0.26100)/amd64`, run 51024476326).
   * Fix: it now skips with that reason. On Linux Docker engines it still runs; it passed on the
     development host.
5. **Harness and workflow fixes (not product):**
   * Git Bash's `/usr/bin/link.exe` shadowed the MSVC linker (run 51023933252). Fixed with
     `CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER`.
   * The toolchain excerpt cut `rustc -vV` before its `host:` line, so the gate wrongly reported the MSVC
     toolchain as BLOCKED (run 51032212924).
   * The iOS job now defaults to `macos-15-intel`, because the arm64 pool did not acquire the job in
     run B. `macos-15` stays selectable on dispatch.

## Not run / limits

* **Android and Electron** are covered by another workflow, not by this record.
* **iOS coverage:**
  * Green runs: one on arm64 (A) and two on Intel (D, E), plus one honest failure (C).
  * The infrastructure retry is exercised in run D only.
  * There is one synthetic UI defect, on the simulator only. There is no physical device, no App Store
    build and no signing (`CODE_SIGNING_ALLOWED=NO`).
  * Xcode and the simulator runtimes come from the runner image. XcodeGen is installed with brew and is
    not pinned.
* **Intel runtime:** an iOS run on `macos-15-intel` takes 70–97 minutes (97 in run F), so the job timeout is 180 minutes.
* **Windows coverage:**
  * Covered: the native engine (MSVC), its tests, doctor and the engine-backed data gate.
  * **Sandboxed reproductions** (Docker Compose targets, the browser runner) did **not** run on Windows.
    The hosted engine has no Linux containers, which doctor now reports as `BLOCKED`. The Master's
    Windows profile for sandboxed runs is Docker Desktop with WSL 2, which these runners do not offer.
  * The Windows runner has 4 CPU threads and 16.0 GiB. Doctor reports CPU as `supported` and memory as
    `experimental` (below the small profile). No performance figure is claimed.
* **Gate driver:** the gate is driven by a script that calls the adapter, the oracle and the verification
  gate directly. Device runs are not yet scheduled through the API and the orchestrator.
