# bugclone-devices

Device adapters for BugClone (Master spec §19, FP-18..FP-20, FT-14..FT-16): an Android emulator worker,
an iOS Simulator adapter for authorized macOS workers and an Electron adapter. Every adapter is driven by a
domain `DeviceProfile` and runs an honest **preflight** before anything starts: a host without the Android
SDK, without Xcode or without the Electron app gets typed `BLOCKED` / `UNSUPPORTED` capability reports with
remediation text, never a fake success.

## Public API

| Module | Entry points |
|---|---|
| `bugclone_devices.registry` | `adapter_for(profile, config)`, `preflight_profile(profile, config)`, `list_device_adapters()` |
| `bugclone_devices.base` | `DeviceAdapter` (`preflight`, `start`, `perform`, `run_actions`, `collect_logs`, `reset`, `stop`, `run_manifest`, `manifest`), `ActionFailed` |
| `bugclone_devices.android` | `AndroidEmulatorAdapter`, `AndroidSdk`, `parse_ui_dump`, `system_image_package`, `escape_input_text` |
| `bugclone_devices.ios` | `IosSimulatorAdapter` (+ `run_xcuitest`), `XcuitestResult`, `parse_xcodebuild_output` |
| `bugclone_devices.electron` | `ElectronAdapter`, `ElectronDriverClient`, `driver_selector`; Node helper `electron_driver/driver.mjs` |
| `bugclone_devices.models` | `DeviceConfig`, `DeviceSession`, `DeviceAction`, `DeviceSelector`, `UiNode`, `ActionOutcome`, `DeviceRunManifest`, `DeviceUnavailable` |
| `bugclone_devices.commands` | `CommandRunner` / `ProcessHandle` protocols, `SubprocessRunner` (argv lists only), `CommandResult` |
| `bugclone_devices.oracle_plan` | `compile_device_actions(spec, platform)`, `run_plan(adapter, session, spec, run_id=...)` -> `ExecutionReceipt`, `device_selector`, `UnsupportedPlan` |

`run_actions()` returns domain `UiObservation`s (`browser` = platform) ready for an execution receipt; a
`DeviceAction.action_index` keeps the plan coordinate `(phase, action_index, step_index)` so the oracle can map
each observation back to its plan step. `oracle_plan.run_plan()` compiles the UI and wait actions of an approved
oracle into device actions (`goto "/"` -> launch, `click` -> tap, `fill` -> type_text, `wait_for` reports the
element text, `testid` -> Android resource id / Electron element id; `role` selectors, deep links, `select`,
`check` and HTTP/SQL/command actions raise `UnsupportedPlan`) and returns the receipt; it never decides a verdict.
`run_manifest()` exports the exact profile, tool versions, prerequisites and capability reports (no SDK is
redistributed).

### Android emulator (FP-18)

* SDK discovery via `ANDROID_HOME` / `ANDROID_SDK_ROOT`, then `PATH` (`adb`, `emulator`, `avdmanager`).
* Preflight: tools, `adb`/emulator versions, installed system image (`image_ref` such as
  `system-images;android-34;google_apis;x86_64`, or derived from `os_version` + `architecture`),
  `emulator -accel-check`, driver (`uiautomator2`), package name, locale and timezone.
* A clean AVD per session in the session's own `ANDROID_AVD_HOME`, started with `-no-window -no-audio
  -wipe-data -no-snapshot-load -no-snapshot-save -change-locale -timezone` (+ `-http-proxy` for the lab proxy);
  animations disabled; APK installed with `install -r -g`. `-change-locale` restarts the Android framework a few
  seconds after `sys.boot_completed=1`, so `start()` waits until the locale is applied, the package service
  answers and `system_server` kept its pid for `framework_settle_s` (default 10 s) before installing anything.
* Actions: launch (resolved launcher activity), terminate, tap / type / key / swipe / back / home, waits and
  assertions on the `uiautomator dump` hierarchy (parsed with defusedxml), screenshots (`screencap -p`),
  `open_url`. Every device-shell argument is quoted; typed text is limited to printable ASCII.
* `logcat -d` bounded to `max_log_bytes`, filtered by the app's pid when it runs.
* Reset policies: `fresh_snapshot` (snapshot saved after install, reloaded), `reinstall`, `wipe_data`
  (`am force-stop` + `pm clear`, retried only on transient package-service binder failures). `stop()` kills the emulator, deletes the AVD and its directory.

### iOS Simulator (FP-19)

* Any host other than macOS is `BLOCKED` with remediation. On macOS: Xcode (`xcodebuild -version`,
  `xcrun --find simctl`), an *available* simulator runtime for `os_version`, the device type (`image_ref`,
  default "iPhone 15"), driver `xcuitest`, bundle id.
* Per session: `simctl create` → `boot` → `bootstatus -b` → `install` (a simulator `.app` build); launch with
  `-AppleLanguages/-AppleLocale` and `SIMCTL_CHILD_TZ`; `openurl`; `io screenshot`; unified log via
  `simctl spawn log show` filtered by the app executable.
* UI interaction runs through a prebuilt XCUITest bundle: `run_xcuitest(session, path.xctestrun,
  only_testing=[...])` (`xcodebuild test-without-building`), returning passed/failed test names and the
  values the UI test reported as `BUGCLONE_OBSERVATION key=value` lines (`XcuitestResult.observations`,
  at most 32 keys, values over 200 characters dropped). `succeeded` accepts both `** TEST SUCCEEDED **`
  and the `** TEST EXECUTE SUCCEEDED **` banner of `test-without-building`. When xcodebuild fails before
  any test reports a result (the test runner never reported back), `infra_error` is set: the run says
  nothing about the app and is retried as an infrastructure outcome, never judged.
  `XcuitestResult.to_command_observation(command)` hands a run to the oracle as a `CommandObservation`
  with structured JSON only (no raw simulator output). Direct tap/type actions return a typed
  `requires_xcuitest` failure instead of pretending.
* Stage 22 gate: `scripts/dev/native_gate.py ios` drives the synthetic app in `testdata/ios-cart`
  (defect and fixed build) on a GitHub macOS runner (`.github/workflows/native-ios-windows.yml`); the
  oracle and `aggregate_verification` decide the verdicts.
* Reset: `fresh_snapshot` / `wipe_data` erase the device (simulators have no snapshots) and reinstall;
  `reinstall` uninstalls and installs. `stop()` shuts down and deletes the simulator.

### Electron (FP-20)

* `image_ref` is the owner-provided app directory (with `node_modules/electron`) or a packaged executable.
* Preflight: Node (>= 18 with Playwright, >= 22 for CDP mode), Electron executable and version, display
  (`DISPLAY`/`WAYLAND_DISPLAY` or `xvfb-run` on Linux), driver mode. Linux is the supported isolated session;
  Windows/macOS local sessions are reported as `EXPERIMENTAL`.
* The Node helper `driver.mjs` speaks JSON lines. It uses Playwright's `_electron` API when the *app* provides
  `playwright`/`playwright-core`, otherwise it starts the app with `--remote-debugging-port=0` and drives it over
  the DevTools protocol (mouse/keyboard input events, `Page.captureScreenshot`, console capture). Page helpers
  are constant functions; selectors and text are passed as arguments, never evaluated.
* Each session gets a fresh `--user-data-dir` under its artifacts directory; reset closes the app, deletes it
  and relaunches. Network: `--proxy-server=<lab proxy>`, or without one a discard proxy plus
  `--host-resolver-rules` so nothing but loopback resolves.

## Limitations

* No physical devices, Play Store / App Store, hardware sensors, Appium servers or desktop RPA.
* Android text input uses `adb shell input text` (printable ASCII; the literal `%s` cannot be typed).
* iOS UI steps require a prebuilt `.xctestrun`; the adapter does not build apps or tests itself
  (`build_recipe` is executed by the build pipeline, not here).
* Electron proxy switches are defence in depth: an app that sets its own session proxy can override them, so
  the worker's network namespace must still be the lab network. Only the first window is driven; `swipe`,
  `back` and `home` are not available.
* Host verification on the development host (Windows, no Android SDK / Xcode / Electron app): the real
  emulator, simulator and Electron tests are marked `e2e`/`slow` and skip with the preflight reason; the CDP
  driver path is verified against a local headless Chromium-family browser.
* Real runs: `.github/workflows/native-android-electron.yml` runs `scripts/native/stage22_gate.py` with the
  synthetic defect of `examples/native-defect` on a KVM Android emulator (API 34) and on Electron under Xvfb
  (record: `docs/evidence/stage-22-android-electron-2026-12-22.md`). iOS and Windows are not covered there.

## Contract gaps

Local models not (yet) in `bugclone_domain`: `DeviceAction`, `DeviceSelector`, `UiNode`, `DeviceSession`,
`DeviceConfig`, `ActionOutcome`, `DeviceRunManifest` (`bugclone.device-run.v1`), `XcuitestResult`. The
domain has `DeviceProfile`, `UiObservation`, `CapabilityReport` and `AdapterManifest`, which are used as-is.
A `DeviceAdapter` protocol could be promoted next to `HostPreflight` in `bugclone_domain.protocols`.

## Decisions

* `DeviceProfile.image_ref` means: Android → sdkmanager system-image package; iOS → simulator device type;
  Electron → application directory or packaged executable.
* `os_version` accepts an API level or Android version (Android), the runtime version such as `17.5` (iOS).
* Preflight runs inside `start()` as well; nothing is provisioned unless every report is `SUPPORTED` or
  `EXPERIMENTAL`. A failure during start triggers `stop()` so no AVD / simulator / profile is left behind.
* `run_actions()` stops at the first failed action (the rest would act on an unknown state) unless
  `continue_on_failure=True`; errors carry codes and selector *criterion names*, never selector values.
* Android drives only `emulator-NNNN` serials it started; the console port is chosen among free even ports
  not listed by `adb devices`.
* `.bat` tools on Windows run through `cmd.exe /d /c` only with arguments free of whitespace, quotes and cmd
  metacharacters; everything else is executed directly from an argv list. Credential-bearing environment
  variables are removed from every child process.
* The Electron driver lives in this package (Python + one `.mjs` file) instead of a pnpm workspace package:
  it has no npm dependencies of its own and must be shipped together with the adapter.

## Tests

```
uv run pytest adapters/devices -q
```

Unit tests use scripted subprocess fakes (`tests/conftest.py`). Real-device tests are marked `e2e` + `slow`
and need `BUGCLONE_TEST_ANDROID_APK` (emulator worker), `BUGCLONE_TEST_IOS_APP` (macOS worker) or
`BUGCLONE_TEST_ELECTRON_APP`; without them they skip with the preflight reason.
