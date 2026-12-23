# Offline replay and signature verification

A Bug Capsule can be replayed on another machine without the BugClone API, without a model
provider and without the original reference data (Master §2.1 G-05, FR-36, FP-28). This page shows
how to check where a capsule comes from, verify it and replay it offline. The file layout is in
[Capsule format](capsule-format.md).

## What you need on the replay host

* The BugClone CLI (`bugclone`), Docker Engine and Docker Compose.
* The images and source the capsule pins. The capsule's portability document
  (`app/portability.json`, also embedded in the manifest as `portability`) lists them: support profile
  ids, the run profile, adapters, image references with digests, the runner image, the source pin,
  the dependency graph with lockfile digests, fixture sets, event scripts, device prerequisites and
  host requirements. `requires_model_provider` is always `false`.
* The exporting deployment's **public** signing key, if you want to check the signature.

An air-gapped host must have the pinned images loaded beforehand (`docker load`); a replay never
pulls an image or opens network egress the capsule's approved profile does not allow.

## Get the public signing key

Capsules are signed with the deployment's Ed25519 key. The private key stays in
`{BUGCLONE_HOME}/keys/capsule-ed25519.pem` on the exporting deployment; the public half is written
next to it as `capsule-ed25519.pub.pem`. API builds with contracts 0.11 also serve it to any
authenticated caller:

```sh
curl -s -H "Authorization: Bearer $BUGCLONE_TOKEN" "$BUGCLONE_API_URL/api/v1/capsules/signing-key"
```

`SigningKeyOut` holds `key_id` (`sha256:<hex>`), `algorithm` (`ed25519`), `public_key_pem` and
`fingerprint_sha256` (the SHA-256 of the raw 32-byte public key; `key_id` equals
`"sha256:" + fingerprint_sha256`). Save `public_key_pem` to a file and compare the fingerprint with
the value you received through a trusted channel (for example, from the operator who runs the
deployment). The capsule's `signature.key_id` must name the same key.

## Verify the capsule

```sh
bugclone capsule inspect ./capsule.bcz --json
bugclone capsule verify ./capsule.bcz --public-key ./capsule-ed25519.pub.pem --require-signature \
  --manifest-hash sha256:... --json
```

* `inspect` checks the layout, schema version, file hashes and sizes, path safety, the source lock,
  the portability prerequisites, the privacy gate and the signature, and executes nothing.
* `verify` recomputes every file hash, the manifest hash and, with `--public-key`, the Ed25519
  signature over the manifest digest. `--require-signature` fails an unsigned capsule;
  `--manifest-hash` pins the hash you expect (for example, from `bugclone capsule show` on the
  exporting deployment). It exits 14 when anything does not match.

A valid signature proves which deployment exported the capsule, not that its claims are true. The
replay below is what checks the claims.

## Replay offline

```sh
bugclone replay ./capsule.bcz --public-key ./capsule-ed25519.pub.pem --require-signature \
  --repetitions 3 --work-dir ./replay-work --json
```

A path (a `.bcz` file or an extracted directory) means a **local** replay: no API and no model are
involved. The CLI verifies the capsule first, then runs the plan in fresh sandboxes the requested
number of times (default 3) with the capsule's fixtures and oracle, and evaluates the negative
control when the capsule carries one (`negative_control_oracle_path`). The result is the
verification gate's verdict: the same failure signature in every repetition with a passing control,
or an explanation (incompatible environment, missing image, infrastructure error). Use
`--expect defect` in CI to turn a reproduced defect into exit 0; the JSON result is unchanged.

A capsule id instead of a path replays on the server (`POST /capsules/{capsule_id}/replays`).

## Native device capsules (Android, iOS, Electron)

A verified run of a plan with a `device` target (FP-18..20) is packaged as a `SOURCE_REFERENCE`
capsule that carries the device target (`app/device-target.json`: profile, case and control build
paths and `sha256:` digests), a device launch template, the oracle, the normalized reference and the
portability record. The builds themselves (APK, Electron app directory, iOS build products) are
**not** in the capsule: they are owner-provided and stay on the device host, and the plan approval
covers their digests. Replay therefore needs a device host of the same kind with the same builds:

```sh
python -m bugclone_orchestrator replay ./capsule.bcz --device-builds /path/to/device-builds \
  --public-key ./capsule-ed25519.pub.pem --require-signature --json
```

The replay verifies the capsule, then checks every pinned build under `--device-builds` against its
digest and runs the device adapter's preflight **before** any emulator, simulator or Electron window
starts. A missing or changed build, or a host without the toolchain, ends as
`PREREQUISITES_MISSING` with remediation (never a simulated pass). Otherwise it runs the plan the
requested number of times in fresh device sessions plus the control build once, and the
verification gate decides. Host requirements per platform:

| Platform | Device host |
|---|---|
| Android | Android SDK (`adb`, `emulator`, `avdmanager`), the system image named by the profile, KVM/HVF/WHPX |
| iOS | macOS with Xcode, `xcrun simctl` and the simulator runtime named by the profile |
| Electron | Node.js, Xvfb (`xvfb-run`) on Linux, Electron in the app's `node_modules` |

`scripts/demo/run_native_demo.py` (`just demo-native <platform>`) runs the whole path on one host;
see [examples/native-defect](../examples/native-defect/README.md).

## Experiments and portability

Capsules built after experiments carry their summaries (`experiments` in the manifest: kind, strict
verdict, counts, confidence interval, profile and fault profile fingerprints, per-arm results). A
local replay reproduces the verified plan; it does not re-run the experiments, but their recorded
results travel with the capsule so you can see, for example, that the failure was specific to one
browser engine.

## Related pages

[Capsule format](capsule-format.md) · [Fix proposals and fix verification](fix-proposals.md) ·
[CLI reference](cli.md) · [Security model](security-model.md)
