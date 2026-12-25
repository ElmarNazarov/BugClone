# Known limitations

This page lists what BugClone 1.0.0 does **not** do yet, or does only partly, as
of 2026-12-25. Every item links to the record that shows it. "Not performed" means no run was made,
not that a run failed. The list is part of the release documentation required by Master §17; it is
kept up to date with each change that adds or removes a limitation.

## Release status

* **Released with recorded deviations.** 1.0.0 passed the release gate on 2026-12-25. Parts of the
  history were built before the spec-first and test-first guard existed; this is an accepted deviation
  (DEC-025), see [SDD workflow review](evidence/sdd-workflow-review-2026-12-25.md).
* **No third-party review.** The independent review and external validation behind 1.0 were done by
  the project owner on other projects and a clean CI runner (DEC-026),
  see [external validation](evidence/external-validation-2026-12-24.md).
* **Time-limited security acceptances.** Findings without an upstream fix are accepted until
  2027-01-22 (DEC-023) and 2027-03-24 (DEC-027, DEC-028), with a weekly re-scan:
  see [NFR-26 review](evidence/nfr-26-review-2026-12-25-final.md) and
  [third-party images](operations/third-party-images.md).
* **Images are linux/amd64 only** ([release procedure](operations/release.md)).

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
* **A service without a database cannot reach `VERIFIED_REPRODUCTION` from an HTTP-only plan.** The
  dataset negative control needs trigger predicates over a database schema; for a stateless service
  (no `database` in `bugclone.app.yaml`) the run records "negative control not generated: no trigger
  predicates or dataset schema" and ends `CANDIDATE` even when every replay matches. Seen in the
  external validation on a stateless gateway (3/3 matched, negative control `NOT_RUN`;
  [external validation record](evidence/external-validation-2026-12-24.md)). A sequence negative control
  for user-written plans of stateless services is not offered yet.
* **Onboarding your own application is manual.** Outside the demos, BugClone needs a
  `bugclone.app.yaml` (services, health checks, database schema) and, unless the analysis proposes a
  plan, a human-written test plan (oracle and trigger predicates) submitted with `bugclone plan
  submit`. The deterministic planner proposes a plan only when the case's `--expected` text is a
  checkable predicate (for example `status == 200`) and the evidence agrees; a plain-text report without
  `ERROR` records is flagged as conflicting with a reported HTTP 500. A service bound to 127.0.0.1 or
  without a `Dockerfile` needs a small change before it can run in the sandbox
  ([Getting started §7](getting-started.md#7-your-own-application)).
* **Flaky and distributed bugs** are classified (`FLAKY`, bounded repetitions); a deterministic
  reproduction is not guaranteed (Master R15).
* **Autonomous discovery** explores only an authorized lab with bounded actions; it does not promise
  to find every defect, and DOM/HTTP coverage is not code coverage ([discovery](discovery.md)).

## Capsules and replay

* **The export leak gate blocks `SOURCE_INCLUDED` capsules of the bundled demo applications.** The
  gate scans the embedded source archive, and the source of `demo-order-system`, `demo-api`,
  `demo-data-only` and `warehouse-crm` has lines that its detectors report: an assignment of an
  environment value to a variable named `password` is a `PASSWORD` finding and a Compose
  required-variable interpolation a `HIGH_ENTROPY` finding. A `PASSWORD` finding is a hard block, so
  their `SOURCE_INCLUDED` capsules end `BLOCKED`. Narrowing the detectors is a privacy-rule change that
  needs a maintainer decision (Master §20.7) and is not made. The synthetic example
  [`demo-source-included`](../examples/demo-source-included/README.md), whose source holds no such
  literals, is exported `SOURCE_INCLUDED` and replayed on a fresh runner
  ([section 17 follow-up](evidence/section-17-followup-2026-12-22.md)).
* **`SOURCE_INCLUDED` capsules carry no dependency cache.** They embed the source and the
  hash-locked dependency pins, not downloaded packages. On a fresh host the image build of a replay
  needs `--allow-dependency-egress` (your explicit consent; the replay itself stays offline) or a
  pre-populated package cache / pre-loaded image. Recorded by the fresh-runner replay in
  [section 17 checks](evidence/section-17-checks-2026-12-22.md#72-capsule-replay-on-a-fresh-host).
* **A plain `--source` directory is checked by content only for capsules that record it.** A local
  replay refuses a source directory of another revision before any command (`SOURCE_MISMATCH`, exit
  14). A git working tree is checked by its `HEAD` commit and tracked files; a plain directory by the
  `content_sha256` of the capsule's source lock, which capsules exported before this release do not
  have: for those the replay still reports `source_verified: false` and compares the lockfiles only.
  A plain directory with extra files (build outputs) does not match the digest and is refused; pass a
  clean `git archive` or a git checkout of the recorded commit
  ([section 17 follow-up](evidence/section-17-followup-2026-12-22.md)).

## Platforms and profiles

* **Native profiles.** Android SDK, Xcode and MSVC are absent on the reference host, where these
  profiles return a typed `BLOCKED` result with remediation. In CI, the Android emulator (API 34),
  the iOS simulator (Xcode 16.4) and Electron 45.8.2 runs pass with a known defect and a negative
  control, and the Windows/MSVC engine and data gate passes; sandboxed runs on a Windows runner stay
  `BLOCKED` ([Android/Electron](evidence/stage-22-android-electron-2026-12-22.md),
  [iOS/Windows](evidence/stage-22-ios-windows-2026-12-22.md)). The same three cases also run through the
  product (device runs, signed device capsules, offline replay); on hosted runners an iOS device run
  sometimes lost its run lease and restarted, with an unexplained cause
  ([§19.8 native demo](evidence/demo-19-8-native-2026-12-23.md)). Physical devices were not tested.
* **Cluster profile.** The cluster profile and gVisor (`runsc`) run only on a 3-node kind cluster in
  CI (Kubernetes 1.36.4); multi-VM and managed clusters were not tested
  ([cluster/gVisor](evidence/stage-24-cluster-gvisor-2026-12-22.md)). The
  [compatibility matrix](compatibility-matrix.md) lists every tested version.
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

* **pillow 13.0.0 CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9** (medium, `PIL.ImageMath` integer division)
  is open in `uv.lock`: 13.0.0 is the latest pillow on PyPI and the advisory lists no patched version
  (checked 2026-12-23). It is accepted until **2027-01-22** on the repository owner's instruction of
  2026-12-23 pending an upstream fix, through `security/pip-audit-exceptions.toml`; the audit fails
  again on expiry, when a fixed version is published or when the locked version changes. Mitigation: no
  product code uses `PIL.ImageMath`, enforced by
  `tests/contract/test_pip_audit_gate.py::test_product_never_uses_pillow_imagemath`
  ([SECURITY.md](../SECURITY.md#accepted-dependency-advisories)).
* **3 CRITICAL OS-package CVEs without a Debian fix** (CVE-2026-115490 and CVE-2026-116375 in
  libmbedcrypto16, CVE-2026-6653 in libxml2) remain in the worker and media-tools images (6 findings).
  The image scan accepts them until **2027-01-22** on the repository owner's instruction of 2026-12-23,
  pending Debian fixes, through `security/trivyignore.yaml`. Mitigation: the FFmpeg input policy from
  PR #45. Each entry is limited to the exact package version and expires, and every other CRITICAL
  finding still fails the gate. See the
  [image scan record](evidence/nfr-26-image-scan-2026-12-21.md#follow-up-2026-12-23-time-limited-acceptance)
  (NFR-26 task REL-03).
* **Open CodeQL alerts** (7, in test fixtures, demo apps, a spec script and the snapshot extractor)
  await maintainer triage; see [section 17 checks](evidence/section-17-checks-2026-12-22.md#74-open-p0p1-problems).
* **Licence review (NFR-30)** is not accepted; the LGPL/MPL dependency decision is open (REL-04).
* The privacy gate is a pattern-based best-effort scan of the listed files; it does not prove the
  absence of personal or secret data ([security model](security-model.md)).

## Quality measurements

* Unit coverage of policy, oracle and state-machine code is measured and enforced at 85 % line
  coverage per file (`coverage` workflow, scope in `scripts/dev/coverage-scope.json`); branch coverage
  is reported for review but has no floor. Coverage is not the only quality proof (Master §17).
