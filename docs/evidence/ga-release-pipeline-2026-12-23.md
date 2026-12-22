# GA release pipeline rehearsal (Master stage 29, item 8.1), 2026-12-23

> Automated agent record, pending maintainer acceptance. Nothing in this document marks a
> requirement accepted, and no release was made: no version tag was created on the repository, no
> image, chart or package was pushed to a public registry and no GitHub release exists. IDs: FP-30,
> G-08, NFR-26 (signatures and SBOM part), TH-10. Procedure: [release procedure](../operations/release.md).

## What was run

The release workflow `.github/workflows/release.yml` was dispatched on the temporary branch
`verify/release-dry-run` (deleted afterwards) at commit `76e22bce` (the feature branch commits
"test(release)", "fix(api)" and "feat(release)" on top of `main` `709f7198`). The branch was then rebased onto `main`
`3945f75a` for the pull request (pipeline commit `94efd988`); `git diff 76e22bce 94efd988` over the
workflow, the release scripts, `apps/api` and the release tests is empty. Everything ran on
GitHub-hosted runners; nothing was built on a workstation.

| Run | Inputs | Result | Duration |
|---|---|---|---|
| [51174474454](https://github.com/ElmarNazarov/BugClone/actions/runs/51174474454) | `sign=true` | success (20 jobs; publish skipped by design) | 12 min |
| [51176990061](https://github.com/ElmarNazarov/BugClone/actions/runs/51176990061) | `sign=true` | success (20 jobs; publish skipped by design) | 15 min |
| [51177012700](https://github.com/ElmarNazarov/BugClone/actions/runs/51177012700) | defaults (`sign=false`) | success; the "Sign and attest" and signature-verification steps and publish-plan were skipped, checksums verified | 20 min (queued behind the previous run) |

Earlier iterations on older commits of the same branch, kept for the record: run
[51168956881](https://github.com/ElmarNazarov/BugClone/actions/runs/51168956881) stopped at the spec
release gate (now a warning in a rehearsal, still blocking on a tag); run
[51169183580](https://github.com/ElmarNazarov/BugClone/actions/runs/51169183580) found that a wheel
built from the `bugclone-api` sdist failed (`Forced include not found ... migrations`, fixed in
`apps/api`) and that syft had no writable `/tmp`; run
[51169936752](https://github.com/ElmarNazarov/BugClone/actions/runs/51169936752) was cancelled because
the arm64 macOS pool did not pick up the job for about 10 minutes (the engine for
`aarch64-apple-darwin` is now cross-compiled on `macos-15-intel`); run
[51171952980](https://github.com/ElmarNazarov/BugClone/actions/runs/51171952980) was green on the
commit before the final one.

## What was built (each signed run)

* **Python:** 23 workspace distributions, wheel and sdist each (every wheel built from its sdist),
  plus one CycloneDX SBOM per distribution from `uv.lock`.
* **npm:** `bugclone-sdk-0.9.0.tgz`, the capture extension for Chromium and Firefox (`.zip`), SPDX
  and CycloneDX SBOMs per package.
* **Rust engine:** `x86_64-unknown-linux-gnu` and `aarch64-apple-darwin` (`.tar.gz`),
  `x86_64-pc-windows-msvc` (`.zip`), SPDX and CycloneDX SBOMs over `Cargo.lock`.
* **Images:** api, browser-runner, engine, fault-proxy, mcp, media-tools, runner, web, worker as
  linux/amd64 OCI archives, SPDX and CycloneDX SBOM per image.
* **Helm chart** `bugclone-0.9.0.tgz`, pushed as an OCI artefact to the runner-local registry.
* **Release directory:** 102 assets, `release-manifest.json`, `SHA256SUMS`, `verify-release.py`;
  workflow artifact `release-0.9.0` (about 19.7 MB, kept 30 days); the registry storage with
  images, chart, signatures and attestations as `release-registry` (about 2.0 GB, kept 7 days).

## What was signed and verified

The sign job (the only job with `id-token: write` besides the never-run publish job) signed
keylessly with cosign v3.1.5: every asset and `SHA256SUMS` (Sigstore bundles), a SLSA v1 provenance
attestation of `SHA256SUMS`, each of the 9 images (signature plus SPDX, CycloneDX and SLSA v1
provenance attestations) and the chart digest. The certificates name
`https://github.com/ElmarNazarov/BugClone/.github/workflows/release.yml@refs/heads/verify/release-dry-run`;
the entries are in the public Rekor log.

The verify job, without an OIDC token, restored the registry and ran the `verify-release.py` that
ships in the release:

* `sha256sum --check --strict SHA256SUMS` and `verify-release.py --checksums-only`: all files match
  (102 assets).
* `verify-release.py --registry localhost:5000`: "OK: 141 signature and attestation checks passed"
  in both signed runs (104 blob signatures, the provenance of `SHA256SUMS`, 9 × 4 image checks, the
  chart).
* Negative controls, both refused as required: one byte appended to the first listed asset
  ("SHA-256 mismatch", exit 1), and the untouched release verified under the identity
  `refs/tags/v0.0.0-not-the-signer` ("FAILED: 104 of 104 signature checks", exit 1).

The preconditions job ran `release_dry_run.py` (33 versions consistent, 33 image references
pinned, contract drift ok, 901-component lockfile inventory) and the tag-signature check in its
rehearsal form: the head commit of `main` (`b2c2348f`, a merge commit signed by GitHub) "carries a
signature GitHub verified (reason: valid)". The tag form of the check (annotated tag, verified, on the
built commit) is covered by unit tests only, because no release tag may be created before the
maintainer's approval. The spec release gate reported "RELEASE GATE FAILED (17 gap(s))" (Master
revision not approved, evidence not accepted); a tag build stops there.

The publish-plan job printed the commands the publish job would run: `cosign copy` of each signed
image and chart digest to `ghcr.io/elmarnazarov/...:0.9.0`, `release_verify.py --registry
ghcr.io/elmarnazarov`, `gh release create v0.9.0 --verify-tag --draft` with all assets, `uv publish
--trusted-publishing always` and `npm publish --provenance`. None of them ran.

## Local checks (Windows 11 workstation, automated agent)

* `pytest tests/contract -m "not integration and not docker and not e2e and not slow"`: 404 passed,
  1 failed before this record existed (the documentation link check pointing at this file); 23 tests
  in `tests/contract/test_release_pipeline.py` pass, including building the API sdist and a wheel
  from it.
* `scripts/spec/validate.py`: OK (warning: Master revision not approved).
* `scripts/spec/workflow_guard.py --base origin/main`: OK, no production source changed.
* `scripts/spec/license_audit.py --registry-metadata`: exit 0, 0 unresolved licences.
* `ruff check`, `ruff format --check`, `mypy --strict` on the new scripts: clean.

## Not done, and why

* **No real release, tag or publication.** The publish job runs only on a tag push after a required
  reviewer approves the `release` environment; it was never exercised. GHCR, PyPI and npm were not
  touched. The first real exercise is the maintainer's release.
* **Image scan (NFR-26 CVE part)** is not part of `release.yml`; it stays in the separate image-scan
  work (PR #28), whose open findings need a maintainer decision.
* **Multi-arch images** were not built (linux/amd64 only); see the limitations in the release
  procedure.
* **Master 026 Q&A** says the dry run never signs. The default dispatch still does not sign; the
  rehearsal signs only with `sign=true`, and those signatures carry a branch identity that release
  verification rejects. Whether opt-in rehearsal signing is acceptable is the maintainer's decision.
* Builds are not reproducible bit for bit: image digests differ between the two signed runs.
