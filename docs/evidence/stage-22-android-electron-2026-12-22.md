# Automated agent record: stage 22 gate runs for the Android and Electron device adapters

**Report committed** 2026-12-22

> **Automated agent record, pending maintainer acceptance.** The figures below come from the
> `native-android-electron` workflow artifacts; nothing here accepts FP-18, FP-20, FT-14, FT-16 or the
> stage 22 gate. Result: **Android pass** and **Electron pass** on two independent runs each: the synthetic
> known defect ended `VERIFIED_REPRODUCTION` (3/3 replays, fixed build as negative control `PASS`) and the
> fixed build evaluated as the case ended `NO_REPRODUCTION`. **iOS and Windows are not covered here**
> (another workstream); see "Not covered".

| Field | Value |
|---|---|
| Requirements | FP-18 (Android emulator), FP-20 (Electron, isolated Linux session), FT-14, FT-16; Master stage 22 gate, §19.7 |
| Workflow | `.github/workflows/native-android-electron.yml` (workflow_dispatch + weekly schedule) |
| Verification branch | temporary `verify/native-android-electron` = this branch's commit `317c504` plus a two-line `push:` trigger (diff checked: only the trigger differs); the branch was deleted after the runs |
| Runs | run 1: [51032817063](https://github.com/ElmarNazarov/BugClone/actions/runs/51032817063) (commit `1f43c09`); run 2: [51034419052](https://github.com/ElmarNazarov/BugClone/actions/runs/51034419052) (commit `3b7667e`, an empty commit on top of run 1's) |
| Runner | GitHub-hosted `ubuntu-latest`: image ubuntu26 20261214.36.1, kernel 7.0.0-1024-azure, 4 vCPU, 15 GiB RAM, KVM enabled through a udev rule |
| Android tools | emulator 37.3.10.0, adb 37.0.3-16887417, system image `system-images;android-34;default;x86_64`, OpenJDK 25.0.5.1 (APK build only) |
| Electron tools | Electron 45.8.2 (from `examples/native-defect/electron/package-lock.json`), Node v24.24.0, Xvfb via `xvfb-run`, driver mode `cdp` |
| Executed by | automated agent; not a maintainer review |
| Raw data | [data/stage-22-android-electron-2026-12-22/](data/stage-22-android-electron-2026-12-22/) (gate reports, host facts, residual checks per run) |

## What ran

`scripts/native/stage22_gate.py` drives the product path end to end: the device adapter
(`AndroidEmulatorAdapter` / `ElectronAdapter`), the new plan bridge `bugclone_devices.oracle_plan`
(approved oracle UI steps -> device actions -> `ExecutionReceipt`), `DefaultOracleEvaluator` and
`aggregate_verification`. The case is [`examples/native-defect`](../../examples/native-defect/): a synthetic
"ship a quantity" screen whose `defect` build reports `Shipped: N-1` and whose `fixed` build reports
`Shipped: N`. The oracle (`oracle.json`) launches the app, types `3`, taps `ship` and checks
`status == "Shipped: 3"` (`ui_state`).

Per platform and run, two scenarios:

* **known_defect**: a fresh session (Android: a new AVD booted with `-wipe-data`; Electron: a fresh
  `--user-data-dir`) on the defect build; one baseline run freezes the reference signature
  (`reference_from_result`, provenance `baseline`); three replays follow, each after the profile's reset
  (`wipe_data`: Android `am force-stop` + `pm clear`; Electron close, delete userData, relaunch); then a new
  session on the fixed build is the negative control.
* **negative_control**: the same procedure with the fixed build as the case (and as the control).

## Results

| Run | Platform | Scenario | Verdict | Replays | Negative control | Run outcomes (baseline, 3 replays, control) | Scenario time | Cleanup |
|---|---|---|---|---|---|---|---|---|
| 1 | Android | known_defect | VERIFIED_REPRODUCTION | 3/3 | PASS | MATCHED_FAILURE x4, PASS | 155.4 s | ok |
| 1 | Android | negative_control | NO_REPRODUCTION | 0/3 | PASS | PASS x5 | 152.7 s | ok |
| 1 | Electron | known_defect | VERIFIED_REPRODUCTION | 3/3 | PASS | MATCHED_FAILURE x4, PASS | 6.8 s | ok |
| 1 | Electron | negative_control | NO_REPRODUCTION | 0/3 | PASS | PASS x5 | 1.9 s | ok |
| 2 | Android | known_defect | VERIFIED_REPRODUCTION | 3/3 | PASS | MATCHED_FAILURE x4, PASS | 154.1 s | ok |
| 2 | Android | negative_control | NO_REPRODUCTION | 0/3 | PASS | PASS x5 | 151.7 s | ok |
| 2 | Electron | known_defect | VERIFIED_REPRODUCTION | 3/3 | PASS | MATCHED_FAILURE x4, PASS | 4.8 s | ok |
| 2 | Electron | negative_control | NO_REPRODUCTION | 0/3 | PASS | PASS x5 | 2.6 s | ok |

Observed status text: `Shipped: 2` on every defect run, `Shipped: 3` on every fixed run. The reference
signature id is `sha256:78b26672…d7bb` on both platforms and runs (the signature is derived from the oracle's
failed check and predicate, which do not depend on the runtime).

| Run | Job | Job time | Gate step | Gate script total |
|---|---|---|---|---|
| 1 | Android | 6 min 32 s | 5 min 9 s | 308.2 s (4 emulator sessions, about 10 s per run after boot) |
| 1 | Electron | 30 s | 9 s | 8.7 s |
| 2 | Android | 6 min 23 s | 5 min 7 s | 305.9 s |
| 2 | Electron | 29 s | 8 s | 7.4 s |

Preflight (both runs): Android `android-sdk`, `android-system-image`, `android-acceleration` all
`supported`; Electron `electron-host` (Linux test session), `electron-node`, `electron-binary`,
`electron-automation` (`cdp`), `electron-display` (`xvfb-run`) all `supported`.

Cleanup: every session's AVD home (Android) or userData directory (Electron) was gone after `stop()`
(`cleanup_ok: true`); `adb devices` listed no emulator and `pgrep electron` found no process after the gate.
The per-session artifact directories (`android-<id>` / `electron-<id>`) stay by design.

## Product defects found by the real runs and fixed on this branch (test first)

| # | Seen on the runner | Fix | Test |
|---|---|---|---|
| 1 | Device observations carried their position in the device action list, so the oracle could not map them to plan steps (UI checks unresolved) and `wait_for` reported no element text | `DeviceAction.action_index` keeps the plan coordinate; `wait_for` / `assert_visible` report the element text (Android and Electron) | `test_observations_keep_plan_coordinates_and_report_element_text`, `test_wait_and_visibility_steps_report_element_text_and_plan_coordinates` |
| 2 | Android preflight said only "adb or emulator failed to run" (the emulator could not load `libpulse.so.0`, exit 127) | the report names the tool and how it failed, with a one-line excerpt; the workflow installs the emulator's shared libraries | `test_preflight_names_the_tool_that_failed_to_run` |
| 3 | `pm clear` failed with "cmd: Failure calling service package: Broken pipe (32)" | `wipe_data` force-stops the app and retries only transient binder failures (bounded) | `test_wipe_data_reset_stops_the_app_and_retries_transient_package_service_failures` |
| 4 | `-change-locale` restarts the Android framework about 4 s after `sys.boot_completed=1` (diagnostic run: system_server pid 506 -> 2435, package service gone, locale property set at the restart); installs were lost, launcher resolution and `uiautomator dump` ("null root node returned by UiTestAutomationBridge") failed | `start()` waits until the locale is applied, the package service answers and system_server kept its pid for `framework_settle_s` (10 s); element waits poll through transient dump failures; launcher errors include the resolver output; command excerpts keep the first line of long errors | `test_start_waits_for_the_locale_restart_before_installing`, `test_element_waits_ride_out_transient_ui_dump_failures`, `test_command_excerpt_keeps_the_first_line_of_a_long_error` |
| 5 | `npm ci` did not run Electron's postinstall on the runner (no binary) | `prepare.sh` installs with lifecycle scripts off and runs only Electron's own installer (SHASUMS256-verified download) | workflow run |

The gate also records a failed device reset as an infrastructure outcome judged by the oracle (never a
match) instead of crashing (`test_a_failed_device_reset_is_an_infrastructure_outcome_not_a_match`).
No threshold, oracle rule or verdict rule was changed.

Earlier runs on the verification branch, kept for the record (all superseded by the fixes above):
[51025149371](https://github.com/ElmarNazarov/BugClone/actions/runs/51025149371) (Android BLOCKED with the opaque
"adb or emulator failed to run"; Electron: no binary), [51025843019](https://github.com/ElmarNazarov/BugClone/actions/runs/51025843019)
(Android install step showed the emulator
failing to load `libpulse.so.0`, exit 127; Electron PASSED), [51026235005](https://github.com/ElmarNazarov/BugClone/actions/runs/51026235005)
(Android: gate crashed on the `pm clear` failure), [51026979575](https://github.com/ElmarNazarov/BugClone/actions/runs/51026979575)
and [51027926934](https://github.com/ElmarNazarov/BugClone/actions/runs/51027926934) (Android INCONCLUSIVE:
framework restart), a diagnostic run that sampled the emulator state after boot
([51029348903](https://github.com/ElmarNazarov/BugClone/actions/runs/51029348903); the temporary sampling script was
not kept on this branch),
and [51030997865](https://github.com/ElmarNazarov/BugClone/actions/runs/51030997865) (Android INCONCLUSIVE: the
app was lost in the restart window). Electron passed in every run after the binary fix.

## Not covered (still open for the stage 22 gate)

* **iOS** (FP-19) and **Windows/MSVC**: not part of this workflow; another workstream owns the macOS and
  Windows runners. Nothing here claims them.
* Android: one system image (API 34 `default`, x86_64) and one locale (`en-US`); `fresh_snapshot` and
  `reinstall` reset policies were not exercised on a real emulator (the runs use `wipe_data`). The APK
  bytes differ between runs because each build signs with a fresh throw-away key; the candidate hash is
  per run.
* Electron: CDP driver only (the synthetic app does not ship Playwright); one Electron version.
* Replays share one emulator session per build with an app-data reset between them; the negative control
  always gets a new session.
* Local development host (Windows): the real emulator and Electron tests skip with their preflight reason;
  `test_driver_cdp_mode_against_local_chromium` fails locally because the installed Edge hands the launch
  to an already running instance (unchanged driver code, not touched by this branch).
