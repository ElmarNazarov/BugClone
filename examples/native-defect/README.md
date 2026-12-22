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

All names and values are synthetic. Nothing here talks to a network.
