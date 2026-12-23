# native-defect: a synthetic known defect for the native adapters (stage 22 gate)

A tiny synthetic "ship a quantity" screen, built twice for each native runtime:

| Variant | Behaviour |
|---|---|
| `defect` | the known defect: shipping `N` items reports `Shipped: N-1` (off by one) |
| `fixed` | the negative control: shipping `N` items reports `Shipped: N` |

The approved oracle is [`oracle.json`](oracle.json): launch the app, type `3` into `qty`, tap `ship`, then
observe `status`; the expected check is `status == "Shipped: 3"` (category `ui_state`).

* `android/` - a plain Android app (no Gradle, no AndroidX) built with the SDK command-line tools by
  `android/build.sh <defect|fixed> <out.apk>` (aapt2, javac, d8, zipalign, apksigner with a throw-away key).
* `electron/` - a sandboxed Electron window (`contextIsolation`, no Node integration, strict CSP); the variant is
  the `ship.js` copied from `variants/<variant>/` by `electron/prepare.sh <defect|fixed> <dir>`.

`scripts/native/stage22_gate.py` runs both variants through the real device adapters
(`adapters/devices`), the deterministic oracle and the verification gate. The expected result is
`VERIFIED_REPRODUCTION` for the defect (with the fixed build as negative control) and `NO_REPRODUCTION` when
the fixed build is evaluated as the case. The CI workflow is `.github/workflows/native-android-electron.yml`.

## Product demo (Master §19.8): case -> device runs -> signed capsule -> offline replay

`scripts/demo/run_native_demo.py` (`just demo-native <android|electron|ios>`) takes the same builds through the
product instead of the gate script: it starts a local API and worker on the device host (or uses
`--api-url`/`--token`, whose worker must run on this host), creates a case, submits a plan whose `device`
target pins the defect build (case) and the fixed build (control) by path and `sha256:` digest, shows the
`LAUNCH_PLAN` approval scope and approves it (`--yes` approves exactly the printed scope), and drives the run:

1. **known defect** - baseline, three replays in fresh sessions, the fixed build once as the negative control;
   the verification gate must return `VERIFIED_REPRODUCTION`. The worker packages a signed `SOURCE_REFERENCE`
   device capsule; the script downloads it, checks it with `bugclone capsule verify` and the worker's public key,
   and replays it offline with `python -m bugclone_orchestrator replay <capsule> --device-builds <root>` (no API,
   no model), which must be `VERIFIED_REPRODUCTION` and match the capsule.
2. **negative control** - the fixed build as the case must be `NO_REPRODUCTION`, without a capsule.

```sh
# Android (emulator host; build the APKs first)
bash examples/native-defect/android/build.sh defect "$ROOT/android/defect.apk"
bash examples/native-defect/android/build.sh fixed "$ROOT/android/fixed.apk"
just demo-native android --defect "$ROOT/android/defect.apk" --fixed "$ROOT/android/fixed.apk" \
  --builds-root "$ROOT" --out android-summary.json --yes

# Electron (Linux with Xvfb)
bash examples/native-defect/electron/prepare.sh defect "$ROOT/electron/defect"
bash examples/native-defect/electron/prepare.sh fixed "$ROOT/electron/fixed"
just demo-native electron --defect "$ROOT/electron/defect" --fixed "$ROOT/electron/fixed" --builds-root "$ROOT" --yes

# iOS (macOS with Xcode): xcodebuild build-for-testing of adapters/devices/testdata/ios-cart, once without and
# once with SWIFT_ACTIVE_COMPILATION_CONDITIONS="DEBUG BUGCLONE_FIXED"; copy each Build/Products directory
just demo-native ios --defect "$ROOT/ios/defect" --fixed "$ROOT/ios/fixed" --builds-root "$ROOT" \
  --app-bundle Debug-iphonesimulator/BugCloneCart.app --yes
```

Builds are never uploaded (the evidence validator refuses executables and nested archives); they stay under the
build root, and the worker refuses any build whose digest differs from the approved plan before a device starts.
The capsule therefore replays only on a device host of the same kind with the same builds; its README and
`portability` record name the prerequisites. A host without the toolchain ends `BLOCKED` (exit 2) with
remediation. `scripts/demo/check_native_demo.py <summary.json>` asserts the summary, and
`.github/workflows/demo-native.yml` runs all three platforms on hosted runners (iOS on dispatch and weekly only).

All names and values are synthetic. Nothing here talks to a network.
