# Known limitations

This page lists what BugClone 0.9.0 (release candidate) does **not** do yet, or does only partly, as
of 2026-12-22. Every item links to the record that shows it. "Not performed" means no run was made,
not that a run failed. The list is part of the release documentation required by Master §17; it is
kept up to date with each change that adds or removes a limitation.

## Release status

* **Release candidate, not accepted.** The Master specification revision is a draft that the
  maintainer has not approved, and no evidence record is accepted yet. Eight tasks stay open
  (governance, NFR-26 and NFR-30 acceptance, the final release): see
  [final task derivation](evidence/final-task-derivation-2026-12-22.md).
* **Independent human review** (SDD-10) has not taken place.

## Reproduction and verification

* **`warehouse-duplicate-event` stays `CANDIDATE`.** The defect comes from a repeated carrier event
  (an action), but the oracle declares a dataset negative control that no dataset can pass on the
  bugged revision. The gate correctly withholds `VERIFIED`. Closing it needs a maintainer-approved
  change of the negative-control recipe or a sequence-control capability
  ([FP-29 benchmark record](evidence/fp29-bugclone-bench-2026-12-22.md)).
* **Composite multi-store datasets (FP-06)** are restored behind the load barrier in the reproduction
  workflow, but capsule replay and fix verification do not restore a composite dataset; synthesis,
  reduction and the negative control stay single-store (composite cases skip them and record the
  limitation); no Redis store driver ships; the Kubernetes runner refuses held services
  ([FP-06 datastore record](evidence/fp-06-composite-dataset-2026-12-21.md),
  [FP-06 orchestrator record](evidence/fp-06-orchestrator-barrier-2026-12-22.md)).
* **Flaky and distributed bugs** are classified (`FLAKY`, bounded repetitions); a deterministic
  reproduction is not guaranteed (Master R15).
* **Autonomous discovery** explores only an authorized lab with bounded actions; it does not promise
  to find every defect, and DOM/HTTP coverage is not code coverage ([discovery](discovery.md)).

## Capsules and replay

* **The export leak gate blocks `SOURCE_INCLUDED` capsules of the bundled demo applications.** The
  gate now scans the embedded source archive (until this release it blocked every `SOURCE_INCLUDED`
  capsule as an unrecognised binary), and the source of every bundled demo has lines that its
  detectors report: an assignment such as `password = os.environ.get("POSTGRES_PASSWORD")` is a
  `PASSWORD` finding and a Compose interpolation `${DEMO_DB_PASSWORD:?...}` a `HIGH_ENTROPY` finding.
  Both are hard blocks, so the capsule ends `BLOCKED` and is not exported. Narrowing the detectors is
  a privacy-rule change that needs a maintainer decision (Master §20.7); until then the fresh-runner
  replay of the `SOURCE_INCLUDED` variant has **not been performed**
  ([section 17 checks](evidence/section-17-checks-2026-12-22.md#72-capsule-replay-on-a-fresh-host)).
* **`SOURCE_INCLUDED` capsules carry no dependency cache.** They embed the source and the
  hash-locked dependency pins, not downloaded packages. On a fresh host the image build of a replay
  needs `--allow-dependency-egress` (your explicit consent; the replay itself stays offline) or a
  pre-populated package cache / pre-loaded image. Recorded by the fresh-runner replay in
  [section 17 checks](evidence/section-17-checks-2026-12-22.md#72-capsule-replay-on-a-fresh-host).
* **An explicit `--source` directory is checked by its lockfiles only.** A local replay of a
  `SOURCE_REFERENCE` capsule with `--source DIR` reports `source_verified: false` and the limitation
  "snapshot hash was not verified"; a different revision with the same lockfiles is not refused
  before the run: it runs and ends `NO_REPRODUCTION` (exit 11), while Master §17 asks for a refusal
  before any command (see the wrong-revision check in
  [section 17 checks](evidence/section-17-checks-2026-12-22.md#72-capsule-replay-on-a-fresh-host)).
  Replays from the capsule's own source archive or from the snapshot cache are verified by digest.

## Platforms and profiles

* **Native profiles.** Android SDK, Xcode and MSVC are absent on the reference host; the Android,
  iOS and Windows/MSVC profiles return a typed `BLOCKED` result with remediation. Runs with a known
  defect and a negative control on an Android emulator (Linux CI), a macOS runner with Xcode and
  Electron on Linux have **not been performed**; the Windows/MSVC profile is `BLOCKED` until a Windows
  runner is available.
* **Cluster profile.** The live Kubernetes profile has not been run ("no cluster is reachable"), and
  gVisor (`runsc`) has not been run; adversarial isolation and node placement tests on a real cluster
  are still to do. The Helm chart does not run sandboxes inside the cluster (DEC-010).
* **Host profiles.** The 8-thread / 32 GiB reference profile was not run on a hosted runner
  ([host profiles](evidence/nfr-01-19-host-profiles-2026-12-21.md)).

## Integrations

* **Live verification of GitLab, Jira, Linear and Slack was not performed.** The integrations are
  tested against contract fixtures only; no test account was available, so live integration is not
  claimed (Master stage 23 gate).

## Operations

* **Operational targets of Master §19.7 are not measured on a reference stand.** p95 ≤ 500 ms with
  50 concurrent clients, worker lease recovery ≤ 5 minutes, and RTO ≤ 2 h / RPO ≤ 15 min for the Compose
  backup profile were measured only on 4-vCPU GitHub runners
  ([record](evidence/stage-28-ops-targets-strict-2026-12-22.md)). 20 concurrent tasks on a 3-node
  cluster is a `cluster-live` measurement. Helm deployments have no RPO drill. Compose backups stay on
  the Docker host unless the operator copies them elsewhere.

## Security and licensing

* **pillow GHSA-rr9w-vmjp-9cg9** (medium) is open in `uv.lock`; no patched pillow version exists
  upstream yet (Dependabot alert, no first patched version).
* **6 CRITICAL OS-package CVEs without a Debian fix** remain in the worker and media-tools images after
  the move to Debian 13 trixie (image scan of PR #28, not merged; NFR-26 task REL-03).
* **Open CodeQL alerts** (7, in test fixtures, demo apps, a spec script and the snapshot extractor)
  await maintainer triage; see [section 17 checks](evidence/section-17-checks-2026-12-22.md#74-open-p0p1-problems).
* **`extra_hosts` in mapping form** is checked by the launch policy on its values only: the alias
  `host.docker.internal` written as a mapping key with an ordinary address is accepted, while the same
  entry in list form is denied. The `host-gateway` value is denied in both forms, so no route to the
  Docker host opens; the inconsistency is recorded by a strict `xfail` test in
  `workers/runner-launcher/tests/test_policy_deny_branches.py`.
* **Licence review (NFR-30)** is not accepted; the LGPL/MPL dependency decision is open (REL-04).
* The privacy gate is a pattern-based best-effort scan of the listed files; it does not prove the
  absence of personal or secret data ([security model](security-model.md)).

## Quality measurements

* Unit coverage of policy, oracle and state-machine code is measured and enforced at 85 % line
  coverage per file (`coverage` workflow, scope in `scripts/dev/coverage-scope.json`); branch coverage
  is reported for review but has no floor. Coverage is not the only quality proof (Master §17).
