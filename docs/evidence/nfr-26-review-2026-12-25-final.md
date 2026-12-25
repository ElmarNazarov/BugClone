# Automated agent review: NFR-26 after the confirmed third-party risk approval DEC-028 (2026-12-25)

**Report committed** 2026-12-25

> **Automated agent review, pending maintainer acceptance.** Nothing here accepts NFR-26, a risk or
> an exception. An automated agent compared the latest image scan and lockfile audits of `main` (after
> PR #79) and the release pipeline with NFR-26 and with decisions DEC-023, DEC-027 and DEC-028, all
> confirmed by the maintainer. Result: **pass**. Every CRITICAL finding is matched to an unexpired
> DEC-023 or DEC-027 entry, every HIGH finding is covered by DEC-027 (product images) or DEC-028
> (pinned third-party images), each with a remediation schedule, the lockfiles are enforced and their
> audits are clean, and signing and SBOM generation are proven by signed rehearsals. The 1.0 artefacts
> themselves are signed only by the tag build of the real release (see "Signatures and SBOM").

| Field | Value |
|---|---|
| Requirement | NFR-26 (internal specification §13.3): release CVE scan with no unmitigated critical vulnerability in shipped dependencies; high severity addressed or covered by a documented, validated risk approval with a remediation schedule; dependency versions locked; signatures and SBOM |
| Earlier records | [nfr-26-review-2026-12-25.md](nfr-26-review-2026-12-25.md) (partial: 192 third-party HIGH without an approval), [nfr-26-triage-2026-12-24.md](nfr-26-triage-2026-12-24.md), [nfr-26-temporal-1-31-2026-12-24.md](nfr-26-temporal-1-31-2026-12-24.md), [nfr-26-vulnerability-scans-2026-12-24.md](nfr-26-vulnerability-scans-2026-12-24.md) (all partial); signing and SBOM: [ga-release-pipeline-2026-12-23.md](ga-release-pipeline-2026-12-23.md) |
| Decisions | DEC-023 (time-limited acceptance of 3 CRITICAL image findings and the pillow advisory CVE-2026-137940, until 2027-01-22), DEC-027 (product-image HIGH findings, the worker's kubectl/buildx/compose HIGH findings and the third-party CRITICAL `gosu` finding, until 2027-03-24, with a remediation schedule), DEC-028 (HIGH findings in the third-party images pinned by the Compose files, until 2027-03-24, with a remediation schedule). DEC-023 and DEC-027 confirmed on 2026-12-24 (`specs/decision-confirmations.json`, PR #77); DEC-028 confirmed by the maintainer on 2026-12-25 (change log of the internal decision register; public copy in `specs/decision-confirmations.json` through PR #80) |
| Tree | `main` `2063bd88` (merge of PR #79, 2026-12-25T01:29Z); lockfiles and `security/` unchanged since `9ffb2926` (`git diff --stat` empty) |
| Executed by | automated agent; not a maintainer review |
| Raw data | [image-scan 51702027872 summary](data/nfr-26-review-2026-12-25-final/image-scan-51702027872-summary.json) (every CRITICAL and HIGH finding with package, installed and fixed version), [cargo-audit summary](data/nfr-26-review-2026-12-25-final/cargo-audit-summary-2026-12-25-final.json) |

## Runs and commands

| # | Run or command | Result |
|---|---|---|
| 1 | `image-scan` on `main` `2063bd88` (push of the PR #79 merge, 2026-12-25T01:29Z), [51702027872](https://github.com/ElmarNazarov/BugClone/actions/runs/51702027872); Trivy 0.77.0, DB 2026-12-24T19:11Z | success; gate "fail on any CRITICAL finding in a product image": `pass`; 3 accepted entries (`security/trivyignore.yaml`), 0 blocked; product totals CRITICAL 0, HIGH 585; third-party totals CRITICAL 1, HIGH 179 |
| 2 | `security-audit` on `main` `2063bd88` (dispatched by this agent, 2026-12-25T08:33Z), [51755937494](https://github.com/ElmarNazarov/BugClone/actions/runs/51755937494) | success: pnpm audit "No known vulnerabilities found"; pip-audit gate "0 failing, 1 accepted, 0 stale" (pillow 13.0.0 CVE-2026-137940, accepted until 2027-01-22) |
| 3 | `python scripts/spec/cve_scan.py --only rust` (2026-12-25T08:34Z; cargo-audit 0.23.0 in a throwaway `rust:1.92-slim-trixie` container, RustSec advisory-db last updated 2026-12-24, 1 691 advisories) | exit 0; 67 crates of `packages/engine-rs/Cargo.lock` scanned, 0 advisories |
| 4 | Comparison of the HIGH findings of run 1 with run [51650967366](https://github.com/ElmarNazarov/BugClone/actions/runs/51650967366) (the scan of the earlier record, itself identical to the triage scan 51605494019); keys: image, CVE, package, installed version | product images: identical in all 9 images (0 added, 0 removed); third-party images: identical distinct finding sets for postgres (32), caddy (22), grafana 13.4.0 → 13.4.1 (27), prometheus (6) and temporalio/ui (10) |
| 5 | Docker Hub tag listing and tag digest of every pinned third-party image (2026-12-25T08:33Z) | each pin is the newest patch of its line and its index digest equals the current upstream build: `postgres:16.16-alpine`, `caddy:2.11.9`, `grafana/grafana:13.4.1`, `prom/prometheus:v3.17.0`, `temporalio/ui:2.61.0`, `otel/opentelemetry-collector-contrib:0.167.0` (only nightlies above it) |
| 6 | `gh run list --workflow release.yml`; `git diff --stat 76e22bce origin/main -- .github/workflows/release.yml scripts/dev/release_*.py` | latest successful signed rehearsals: [51174474454](https://github.com/ElmarNazarov/BugClone/actions/runs/51174474454) and [51176990061](https://github.com/ElmarNazarov/BugClone/actions/runs/51176990061) (2026-12-22, `sign=true`, commit `76e22bce`); since then only `release_dry_run.py` changed (`e816451e`, a contract-set version precondition), not the build, SBOM, signing or verification steps |
| 7 | `ci` on `main` `2063bd88`, [51702027983](https://github.com/ElmarNazarov/BugClone/actions/runs/51702027983) | success (installs with the locked lockfiles) |

No new release rehearsal was dispatched: a `sign=true` rehearsal writes signatures to the public
Sigstore transparency log (`release.yml`: "public Sigstore log"), so it is not side-effect free, and
the pipeline steps it would exercise are unchanged since the 2026-12-22 rehearsals (command 6).

## CRITICAL: no unmitigated finding

| Scope | Findings in the current scans | Matched to | Expires |
|---|---|---|---|
| Product images (9) | 0 open; 3 accepted: CVE-2026-115490, CVE-2026-116375 (`libmbedcrypto16` 3.6.6-0.1~deb13u1), CVE-2026-6653 (`libxml2` 2.12.7+dfsg+really2.9.14-2.1+deb13u3) in worker and media-tools | DEC-023: exactly these three IDs and package versions (`security/trivyignore.yaml`, purl-limited); mitigation is the FFmpeg input policy | 2027-01-22 (or earlier on a version change) |
| Python lockfile | pillow 13.0.0 CVE-2026-137940 (accepted by the pip-audit gate, run 2) | DEC-023 (`security/pip-audit-exceptions.toml`); no product use of `PIL.ImageMath`, guarded by a contract test | 2027-01-22 |
| JavaScript and Rust lockfiles | 0 (runs 2 and 3) | - | - |
| Third-party images (8) | 1: `gosu` CVE-2025-68121 (Go stdlib v1.24.6) in `postgres:16.16-alpine` | DEC-027: this finding in this image; not reachable (gosu only drops privileges at container start); re-pin when the official image is rebuilt (the pin is still the current upstream build, command 5) | 2027-03-24 |

Every CRITICAL finding is matched to a confirmed decision entry, none of which has expired on
2026-12-25. There is no CRITICAL finding outside these entries.

## HIGH: covered by DEC-027 and DEC-028

| Product image | HIGH | with a fixed version | Covered by |
|---|---:|---:|---|
| api | 81 | 0 | DEC-027 (no fixed upstream build) |
| browser-runner | 2 | 0 | DEC-027 |
| engine | 52 | 0 | DEC-027 |
| fault-proxy | 53 | 0 | DEC-027 |
| mcp | 53 | 0 | DEC-027 |
| media-tools | 103 | 0 | DEC-027 |
| runner | 53 | 0 | DEC-027 |
| web | 52 | 0 | DEC-027 |
| worker | 136 | 19 | DEC-027: 117 without a fixed build; the 19 with a fix are in `usr/local/bin/kubectl` (5), `docker-buildx` (7) and `docker-compose` (7), the tool binaries DEC-027 names |
| **Product total** | **585** | **19** | all covered; the finding set equals the triaged one (command 4) |

| Third-party image pinned in Compose (tag and digest) | Profile | HIGH | with a fixed version | Covered by |
|---|---|---:|---:|---|
| `postgres:16.16-alpine` | local (default), team, backup | 32 | 32 | DEC-028 |
| `caddy:2.11.9` | team (public TLS entry point) | 22 | 21 | DEC-028 (re-pin within 7 days of a fixing upstream release) |
| `temporalio/ui:2.61.0` | team | 15 | 15 | DEC-028 |
| `grafana/grafana:13.4.1` | observability (optional) | 98 | 98 | DEC-028 (13.4.0 had 111) |
| `prom/prometheus:v3.17.0` | observability (optional) | 12 | 12 | DEC-028 |
| `otel/opentelemetry-collector-contrib:0.167.0` | observability | 0 | 0 | DEC-028 names it; nothing to cover |
| `temporalio/server:1.31.7`, `temporalio/admin-tools:1.31.7` | team | 0 | 0 | - |
| **Third-party total** | | **179** | | all covered |

"With a fixed version" in a third-party image means a fixed version of the vulnerable package exists
(mostly Go modules compiled into the upstream binaries); no newer upstream build of the pinned line
exists (command 5), so the project can only re-pin when upstream rebuilds.

Remediation schedules (both confirmed with their decisions):

* **DEC-027 (product images):** the weekly `image-scan` (cron `41 4 * * 3`) re-scans every image;
  images are rebuilt on fixed base packages and the tool binaries are bumped when fixed releases ship,
  at the latest at each release; the two possibly reachable items (glibc iconv, gstreamer-bad H.265 in
  WebKit) are reviewed first; the whole triage is repeated at expiry (2027-03-24).
* **DEC-028 (third-party images):** each image is pinned to its newest upstream patch release before
  1.0 and on every BugClone release (true today, command 5; PR #79 moved Grafana to 13.4.1 and pinned
  every image by digest, enforced by `tests/contract/test_image_contents.py`); the weekly
  `image-scan` re-scans them; `caddy` is re-pinned within 7 days of an upstream release that fixes a
  HIGH finding; the triage is repeated at expiry (2027-03-24); operators who replace an image take over
  its patching (`docs/operations/third-party-images.md`).
* The weekly `security-audit` (cron `23 4 * * 2`) does the same for the lockfiles.

## Locked dependency versions

| Check | Result |
|---|---|
| Lockfiles | `uv.lock`, `pnpm-lock.yaml`, `packages/engine-rs/Cargo.lock` committed; CI installs with `uv sync --all-packages --locked`, `pnpm install --frozen-lockfile` and `cargo clippy --locked` (run 7: success) |
| Images | every third-party image is pinned by tag and index digest (contract test of PR #79); the release preconditions (`release_dry_run.py`) check that every image reference is pinned |
| Audits | runs 2 and 3: 0 open advisories in the three lockfiles (one accepted under DEC-023) |

## Signatures and SBOM

`.github/workflows/release.yml` builds an SBOM for every shippable artefact (CycloneDX per Python
distribution from `uv.lock`; SPDX and CycloneDX from syft per npm package, for the Rust engine and per
image). On a tag build `sign` is forced to `true`, and the sign job signs keylessly with cosign:
every asset and `SHA256SUMS` (Sigstore bundles plus SLSA v1 provenance), every image (signature plus
SPDX, CycloneDX and provenance attestations) and the chart. A separate job without an OIDC token then
verifies like a user, including negative controls. Publishing happens only on a tag push, after that
verification and the maintainer's approval of the `release` environment.

Proof of the mechanism: the signed rehearsals 51174474454 and 51176990061 built 102 assets plus 9
images with their SBOMs and passed "141 signature and attestation checks"; the tampered asset and the
wrong signer identity were refused (details in the [rehearsal record](ga-release-pipeline-2026-12-23.md)).
The build, SBOM, signing and verification steps are unchanged since (command 6).

**The 1.0 artefacts themselves are signed at the tag release.** Their signatures and SBOMs are made
only by the tag build of the real release, which also re-runs the spec release gate and refuses to
publish if signing or verification fails. This record proves the mechanism, not those future
signatures; the rehearsal SBOMs describe the images of 2026-12-22.

## Result

| NFR-26 part | State |
|---|---|
| No unmitigated CRITICAL in shipped dependencies | met: 0 open; 3 image findings and the pillow advisory under DEC-023 (until 2027-01-22), `gosu` under DEC-027 (until 2027-03-24) |
| HIGH addressed or under a validated risk approval with a remediation schedule | met: 585 product-image HIGH under DEC-027, 179 third-party HIGH under DEC-028, both with the schedules above |
| Locked dependency versions | met |
| Signatures and SBOM | met by the release pipeline, proven by the signed rehearsals; applied to the 1.0 artefacts by the tag build |

**NFR-26: pass**, as of `main` `2063bd88` on 2026-12-25. The result depends on time-limited
decisions: DEC-023 expires on 2027-01-22 and DEC-027/DEC-028 on 2027-03-24; after that, or if a new
CRITICAL finding appears in a weekly scan, NFR-26 has to be reviewed again.
