# Release procedure

How a BugClone release is built, signed, verified and published (Master stage 29, §17; FP-30, G-08,
NFR-26, TH-10). The workflow is `.github/workflows/release.yml`; the helpers are
`scripts/dev/release_pipeline.py` and the user-facing `scripts/dev/release_verify.py`, which every
release ships as `verify-release.py`.

**Nobody but the maintainer releases.** A release exists only after the maintainer pushes a signed tag
*and* approves the `release` environment. Automated agents prepare and rehearse; they never create
version tags, approve the environment, publish a draft release or record an approval.

## What a release contains

| Artefact | Built by job | SBOM | Signed (keyless cosign) |
|---|---|---|---|
| Python wheels and sdists of every uv workspace member | `python` | CycloneDX per package from `uv.lock` (runtime dependencies) | each file (`<file>.sigstore.json`) |
| npm SDK `@bugclone/sdk` (`bugclone-sdk-X.Y.Z.tgz`) | `npm` | SPDX + CycloneDX (syft over the package) | each file |
| Capture extension, Chromium and Firefox (`.zip`) | `npm` | SPDX + CycloneDX (syft over the package) | each file |
| Rust engine for `x86_64-unknown-linux-gnu`, `aarch64-apple-darwin`, `x86_64-pc-windows-msvc` | `engine` | SPDX + CycloneDX (syft over `Cargo.lock`) | each file |
| OCI images (every image of `scripts/dev/build_images.py` whose Dockerfile exists), linux/amd64 | `images` | SPDX + CycloneDX per image (syft over the image), also attached as attestations | image digest + SPDX, CycloneDX and SLSA v1 provenance attestations |
| Helm chart `bugclone-X.Y.Z.tgz`, also pushed as an OCI artefact | `chart` | none (the chart has no dependencies; its images have SBOMs) | the `.tgz` file and the OCI digest |
| Lockfile dependency inventory (`bugclone-X.Y.Z-inventory.cdx.json`) | `preconditions` | is an SBOM | each file |
| `release-manifest.json` (version, commit, assets with SHA-256, image and chart digests) | `sign` | | through `SHA256SUMS` |
| `SHA256SUMS` | `sign` | | `SHA256SUMS.sigstore.json` + SLSA v1 provenance `SHA256SUMS.provenance.sigstore.json` |

Signatures are keyless: the job's GitHub OIDC token gets a short-lived Fulcio certificate whose subject
is the workflow identity `https://github.com/ElmarNazarov/BugClone/.github/workflows/release.yml@refs/tags/vX.Y.Z`
(issuer `https://token.actions.githubusercontent.com`), and every signature is recorded in the public
Rekor transparency log. No long-lived signing key exists.

## Pipeline

1. **preconditions** — release version (the tag without `v`); tag signature check: the tag must be an
   annotated tag whose signature GitHub verified against the tagger's registered GPG or SSH signing key
   and must point at the commit being built (`release_pipeline.py tag-check`); `release_dry_run.py
   --final` (versions, CHANGELOG, contract drift, image pins, inventory); the spec release gate
   (`check_traceability.py --release`). Any failure stops a tag build.
2. **python, npm, engine, images, chart** — build every artefact with its SBOM. Images are built with
   `docker buildx` into OCI archives; nothing is loaded into or pushed from a shared engine.
3. **sign** — pushes the images and the chart by digest into a registry that listens on the runner's
   127.0.0.1 only, assembles the flat release directory (`release_pipeline.py assemble`), signs and
   attests (only on a tag or a rehearsal with `sign=true`) and uploads the release directory and the
   registry storage as workflow artefacts. Only this job and **publish** hold `id-token: write`.
4. **verify** — a fresh job without an OIDC token restores the registry and runs the shipped
   `verify-release.py` and `sha256sum --check`, plus two negative controls: a tampered asset must
   fail the checksum check, and the signatures must fail under a wrong signer identity.
5. **publish** — only on a tag push, and only after a required reviewer approves the `release`
   environment. It copies the signed image and chart digests with their signatures and attestations to
   `ghcr.io/<owner>` (`oras cp -r`, which carries the signatures and attestations stored as OCI referrers; version tags only, never `latest`), verifies them there with
   `verify-release.py --registry ghcr.io/<owner>` and creates a **draft** GitHub release with every
   asset. PyPI (trusted publishing) and npm (provenance) run only when the repository variables
   `RELEASE_PUBLISH_PYPI` / `RELEASE_PUBLISH_NPM` are `true`. A signed rehearsal runs
   **publish-plan** instead, which prints the same commands without running them.

## Rehearsal (dry run)

A rehearsal builds, signs and verifies everything without publishing:

```bash
git push origin HEAD:refs/heads/verify/release-dry-run
gh workflow run release.yml --ref verify/release-dry-run -f sign=true   # omit sign=true: nothing is signed
gh run watch
git push origin --delete verify/release-dry-run                          # afterwards
```

* Without `sign=true` nothing is signed (Master 026 Q&A: the dry run does not sign); checksums are
  still verified. With `sign=true` the signatures are real Sigstore signatures in the public Rekor log,
  but their certificate names the branch (`...release.yml@refs/heads/verify/release-dry-run`), so
  the verification of a release (identity `...@refs/tags/vX.Y.Z`) rejects them.
* In a rehearsal the tag check verifies the signature of the head commit of `main` (a merge commit
  that GitHub signs), which exercises the same API path; no release tag exists.
* The spec release gate is reported as a warning in a rehearsal; it blocks a tag build.

## One-time setup (maintainer)

1. **Tag signing key.** Register a GPG or SSH key as a *signing* key in your GitHub account
   (Settings → SSH and GPG keys) and configure git, for example with SSH:
   `git config --global gpg.format ssh` and `git config --global user.signingkey ~/.ssh/id_ed25519.pub`.
   GitHub must show the tag as *Verified*; the workflow checks exactly that.
2. **Tag ruleset.** Repository Settings → Rules → Rulesets: target tags `v*`, restrict creation,
   update and deletion to the maintainer (bypass list), so only the maintainer can start a release.
3. **Environment `release`.** Settings → Environments → New environment `release`: required
   reviewer = maintainer, "Prevent self-review" off (a single maintainer approves their own release),
   deployment branches and tags = tags matching `v*`. The approval of this environment is the final
   approval of the release.
4. **GHCR.** After the first publish, set the packages `bugclone/*` and `charts/bugclone` to public
   and link them to the repository.
5. **PyPI and npm (optional).** Add a trusted publisher for every Python distribution on PyPI
   (repository `ElmarNazarov/BugClone`, workflow `release.yml`, environment `release`) and a trusted
   publisher for `@bugclone/sdk` on npm; then set the repository variables `RELEASE_PUBLISH_PYPI=true`
   and `RELEASE_PUBLISH_NPM=true`. Without them those registries are not touched.

## Version bumps of the release commit

Version numbers change only in the release commit, never ahead of it: `1.0.0` belongs to the GA
release, which exists only after the maintainer's final approval of stage 29 (Master §16.1: "1.0 GA —
только финальный этап 29"; stage 29 gate). The release commit of `X.Y.Z` makes these changes, and
`uv run python scripts/dev/release_dry_run.py --version X.Y.Z --final` fails until they are all in:

| What | Where | Value in the release commit | Checked by `release_dry_run.py` |
|---|---|---|---|
| Product version | root `pyproject.toml` and `package.json`, every uv workspace member, every pnpm workspace package, `packages/engine-rs` Cargo manifests, `TOOL_VERSION` in `packages/domain/src/bugclone_domain/version.py`, Helm `Chart.yaml` `version` and `appVersion` | `X.Y.Z` | yes (version mismatch is an error) |
| Image tags of the chart | `infrastructure/helm/bugclone/values.yaml`: `image.tag`, `config.runnerImage`, `config.browserImage` | `X.Y.Z` | pins only (no `latest`); compare by hand |
| Contract set | `CONTRACTS_VERSION` in `version.py`; a new entry in the "Decisions" list of `packages/domain/README.md`; the pinned value in `packages/domain/tests/test_wave4_contracts.py` | `1.0` for 1.0.0 (clarification DEC-016); afterwards major = product major, minor counts additive contract changes | yes: from 1.0.0 on its major must equal the release major |
| v1 contract baseline | `specs/026-benchmark-final-release/contracts/v1/`, refreshed with `uv run python scripts/spec/check_contract_freeze.py --update` after the bumps above (its `versions.json` then records the new `CONTRACTS_VERSION`) | the surface the release ships | yes: with `--final`, a baseline whose `contracts_version` differs from `CONTRACTS_VERSION`, an additive change missing from it or an unregistered breaking change is an error (clarification DEC-018) |
| Changelog | `CHANGELOG.md` | `## [X.Y.Z] - YYYY-MM-DD` (not *Unreleased*) | yes |
| Release documents | status lines of `docs/support-policy.md`, `SECURITY.md` (supported versions), `docs/compatibility-matrix.md`, `docs/upgrade-guide.md` and the v1 baseline README (1.0.0: "frozen in 1.0.0") | the released version | no (review) |

The schema identifiers (`bugclone.*.v1`), the REST base path `/api/v1` and the MCP tool contract do
not change in a 1.x release commit; a major version of one of them is a breaking change under NFR-21
and needs the deprecation process of the [support policy](../support-policy.md#deprecation).

## Release checklist (maintainer)

- [ ] Master §17 gate and the §19.8 checklist are complete; the Master revision is approved and the
      evidence accepted (otherwise the spec release gate stops the tag build).
- [ ] NFR-26: the image scan is green or the remaining findings carry an approved risk decision
      (the scan runs in its own workflow, not in `release.yml`).
- [ ] The release commit makes the [version bumps](#version-bumps-of-the-release-commit) (`release_dry_run.py` lists them), `CHANGELOG.md` has
      `## [X.Y.Z] - YYYY-MM-DD`, `docs/known-limitations.md` is current, and
      `uv run python scripts/dev/release_dry_run.py --version X.Y.Z --final` passes locally.
- [ ] A signed rehearsal (`sign=true`) of the release commit is green.
- [ ] Create and push the signed annotated tag on the release commit of `main`:
      `git tag -s vX.Y.Z -m "BugClone X.Y.Z"`, `git tag -v vX.Y.Z`, `git push origin vX.Y.Z`.
- [ ] The release run shows "OK: tag vX.Y.Z carries a signature GitHub verified" and green
      **verify**; optionally download the `release-X.Y.Z` artefact and run `verify-release.py` yourself.
- [ ] **Final approval:** approve the pending deployment to the `release` environment (Actions →
      the run → Review deployments). Only now is anything published.
- [ ] Review the draft GitHub release and publish it; make the GHCR packages public.
- [ ] Pin the quick install to the new release ([below](#after-the-release-pin-the-quick-install)) in a
      pull request `chore(release): pin the quick install to X.Y.Z`.
- [ ] Verify from the public copies (next section) and record your decision yourself
      (`scripts/spec/maintainer.py` is for the maintainer only).

If anything fails before the approval, delete nothing: fix forward with a new patch version. A tag
that was pushed but not approved publishes nothing; delete it only if no artefact was published.

## After the release: pin the quick install

`infrastructure/compose/compose.release.yaml` (the quick install of README "Install") pins every product
image by version tag and digest, and `scripts/install/install.sh` installs that version by default. The
digests exist only once the release is published, so the pins follow in a pull request after the
publication (a commit on `main`; the installer takes the compose file from the tag when it pins the
version and from `main` otherwise):

```bash
gh release download vX.Y.Z -R ElmarNazarov/BugClone -p release-manifest.json -D build/release-pins
uv run python scripts/dev/pin_release_compose.py --manifest build/release-pins/release-manifest.json
uv run python scripts/dev/pin_release_compose.py --manifest build/release-pins/release-manifest.json --check
```

The script takes the version and the digests from the manifest (an asset covered by the signed
`SHA256SUMS`), rewrites `x-bugclone-images`, the signer identity in the compose file's comments and the
installer's default version, and refuses a manifest whose images differ from the pinned ones. Then update
the version that README "Install" and docs/getting-started.md "Install from the released images" name,
and dispatch the `quick-install` workflow on the branch. `tests/contract/test_release_compose.py` checks
that the compose file pins the product version and a digest for every image of
`scripts/dev/build_images.py`; between the release commit and this pull request it reports a skip that
names the missing pin, and any other mismatch fails.

## Verifying a release (users)

Download all assets of the GitHub release into one directory, install
[cosign](https://docs.sigstore.dev/cosign/system_config/installation/) and run:

```bash
python3 verify-release.py --dir . --repo ElmarNazarov/BugClone --tag vX.Y.Z --registry ghcr.io/elmarnazarov
```

It checks every file against `SHA256SUMS`, the keyless signatures and the SLSA provenance of
`SHA256SUMS` and of every asset, and the signatures and SPDX, CycloneDX and provenance attestations
of every image and of the chart in GHCR. Exit 0 means verified, 1 a failed check, 2 blocked (cosign
missing). `--checksums-only` needs no cosign; `--skip-images` skips the registry.

The same checks by hand:

```bash
sha256sum --check SHA256SUMS
ID=https://github.com/ElmarNazarov/BugClone/.github/workflows/release.yml@refs/tags/vX.Y.Z
ISS=https://token.actions.githubusercontent.com
cosign verify-blob --bundle SHA256SUMS.sigstore.json --certificate-identity "$ID" --certificate-oidc-issuer "$ISS" SHA256SUMS
cosign verify --certificate-identity "$ID" --certificate-oidc-issuer "$ISS" ghcr.io/elmarnazarov/bugclone/api:X.Y.Z
cosign verify-attestation --type spdxjson --certificate-identity "$ID" --certificate-oidc-issuer "$ISS" \
  ghcr.io/elmarnazarov/bugclone/api:X.Y.Z
helm pull oci://ghcr.io/elmarnazarov/charts/bugclone --version X.Y.Z
```

Install the chart from GHCR with `--set global.imageRegistry=ghcr.io/elmarnazarov/` so the pods pull
the signed images.

## Limitations

* Images are built for **linux/amd64** only: the worker image downloads an amd64 `kubectl`, and the
  Master host profile names Linux x86_64 as the primary host. On Apple silicon, Docker Desktop runs the
  images under emulation. A multi-arch build is a change request.
* The Rust crates are not published (`publish = false`); the engine ships as binaries.
* The engine SBOM is derived from `Cargo.lock` and includes development dependencies; the npm SBOMs
  are derived from the package manifests.
* The publish job cannot be exercised without publishing; a rehearsal runs its plan only.
