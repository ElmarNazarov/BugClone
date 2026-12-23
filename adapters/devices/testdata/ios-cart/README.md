# Synthetic iOS gate app (stage 22, FP-19)

A SwiftUI cart with synthetic items (2 x 40.00 + 2 x 10.00) and a "10% discount" button, plus an
XCUITest target that drives it. Used by `scripts/dev/native_gate.py ios` in
`.github/workflows/native-ios-windows.yml` on a GitHub macOS runner.

* **Defect build** (default): the discount is applied twice, the total reads `81.00`.
* **Fixed build** (`SWIFT_ACTIVE_COMPILATION_CONDITIONS=BUGCLONE_FIXED`): the total reads `90.00`;
  it is the negative control.

The UI test asserts nothing about the total. It prints `BUGCLONE_OBSERVATION key=value` lines,
which `IosSimulatorAdapter.run_xcuitest` parses into `XcuitestResult.observations`; the BugClone
oracle (`command_json` check on `$.observations.cartTotal`) and the verification gate decide the
verdict. The test reads the total only after the app marks it as discounted (accessibility value
`discounted` on `cart.total`), so a total rendered before the tap took effect is never reported.

The Xcode project is generated with [XcodeGen](https://github.com/yonaskolb/XcodeGen) from
`project.yml` on the runner and is not committed. All data is synthetic.
