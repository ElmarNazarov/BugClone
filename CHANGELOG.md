# Changelog

All notable changes to BugClone are documented in this file. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Public contracts (REST API, CLI JSON
output and exit codes, capsule format, MCP tools, JSON schemas) follow the deprecation rules in the
Master specification.

## [Unreleased]

### Added

- Quick install from the released, signed images without a clone or an image build:
  `infrastructure/compose/compose.release.yaml` runs the local stack from the ghcr.io 1.0.0 images pinned by
  version tag and digest, and `scripts/install/install.sh` downloads it, checks the pins, verifies every image
  signature with cosign when it is installed (`--require-signatures` to insist), pulls the sandbox images,
  starts the stack on 127.0.0.1 and writes a personal operator token to `~/.bugclone/token`. README
  "Install" and [Install from the released images](docs/getting-started.md#install-from-the-released-images)
  document it, together with the CLI from the release wheels and the demo from the release source archive;
  the `quick-install` workflow runs it on a clean runner. `scripts/dev/pin_release_compose.py` re-pins both
  files from the release manifest after each release (docs/operations/release.md).

## [1.0.0] - 2026-12-25

First GA release of BugClone (Master §16.1, stage 29). It contains everything developed as the 0.9.0
release candidate, which was never tagged. Contract set `CONTRACTS_VERSION` 1.0; the v1 contract
baseline is frozen in this release.

### Added

- `bugclone source add --upload` registers a local commit with the Docker stack: it packs the commit with
  `git archive`, uploads it as a scanned source snapshot and registers a `workspace_snapshot` source with
  the commit and subdir. A plain `--repo` that the stack refuses (`POLICY_DENIED`, non-loopback client)
  now suggests `--upload`. A non-interactive `bugclone export` that stops at the export approval names
  `bugclone capsule download <capsule-id>` for the waiting capsule; running `export` again requested a
  new capsule and a new approval.
- `fresh-install` and `external-validation` workflows and the
  [external validation procedure](docs/operations/external-validation.md): install from the public
  documentation on a clean runner, and use BugClone through the public CLI on services of other
  projects.
- The discovery demo runs against a running stack (`discovery_demo.py --api-url`): the benchmark's
  stack backend can upload each demo revision as a scanned `source_snapshot` artifact and register it as
  a `workspace_snapshot` source (`StackOptions.upload_snapshots`), because the stack API refuses local
  repository paths from a non-loopback client. The source policy is unchanged. The
  `readme-screenshots` workflow now captures the discovery campaign and its verified finding from the web
  UI and records an animated GIF of a run reaching Verified reproduction for the README.
- FP-14 fault proxies in reproduction runs: an approved oracle may declare `fault_proxies`
  (`FaultProfile`s). The reproduction, the capsule replay, the fix verification and experiments place
  them in the sandbox, every evaluation starts a fresh proxy attempt, the run report summarizes the proxy
  decisions (`fault_proxies`) and the capsule carries the `bugclone.fault-events.v1` logs
  (`evidence/fault-events-<service>.json`). A backend without fault proxies fails the run as
  unsupported. `examples/demo-events` now gets its duplicate delivery from this proxy instead of an
  in-app fault switch, and the `demo-events` workflow checks the capsule's fault evidence.
- Master §19.8 discovery demo (`just demo-discovery`, `scripts/demo/discovery_demo.py`). A discovery
  campaign finds the unannounced `warehouse-crm` allocation over-commit. The verification gate makes
  it `VERIFIED_DEFECT`. The same campaign on the fixed revision is the negative control. The signed
  capsule is exported and replayed offline in a fresh home, then checked against the fixed revision.
  The `demo-discovery` workflow runs it weekly and replays on a fresh runner.
- Master §19.8 browser demos: `just demo-screenshot` turns a synthetic screenshot of a broken order
  page, given as the case's only observation, into a UI + API + DB reproduction (the planner grounds
  the OCR values to the page route and its `data-testid` hooks and adds a database precondition).
  `just demo-webkit-only` reproduces a WebKit-only double submission in the demo order system and runs
  the cross-browser lab, which marks it engine-specific (reproduces on WebKit, not on Chromium or
  Firefox). The weekly `demo-browser` workflow runs both and fails unless the results are as expected.
- Stage 29 release documents: `docs/compatibility-matrix.md` (only combinations tested in CI or
  recorded in `docs/evidence`), `docs/support-policy.md` and `docs/upgrade-guide.md` (0.x to 1.0).
- `examples/sample-capsules`: a signed `SOURCE_REFERENCE` and a signed `SOURCE_INCLUDED` capsule
  exported by the product, checked by `tests/contract/test_sample_capsules.py` and verified and
  replayed on a fresh runner by the `sample-capsules` workflow.
- Public contract baseline v1 (`specs/026-benchmark-final-release/contracts/v1`): a snapshot
  of the REST API, CLI, MCP tools, JSON schemas and version identifiers;
  `scripts/spec/check_contract_freeze.py` (part of `just spec-contract-check` and the CI spec job)
  fails on a breaking change without a major version bump or a deprecation register entry (NFR-21).
  Its freeze rules and the support policy cite the Master section each one follows; where the Master is
  silent they are agent-recorded clarifications DEC-016 to DEC-022, pending maintainer confirmation.
  `release_dry_run.py` checks the contract-set version of the release commit (from 1.0.0 on its major
  equals the release major) and, with `--final`, that the baseline includes every additive change.
- Patch comparison demo (Master §19.8, FP-17, FT-12): `just demo-fix-compare`
  (`scripts/demo/fix_compare.py`) compares four candidate fixes for the order demo's capsule, one
  `VERIFY_FIX` run each, and writes the product's fix verdicts and reasons as a comparison table;
  the weekly `demo-fix-compare` workflow asserts each verdict.
- Native device runs through the product (FP-18..20, Master §19.8 native demo cases): `TestPlan.device`
  (`DeviceTarget`, added in 0.14) pins an owner-provided case build and control build on the device host by
  relative path and `sha256:` digest; the LAUNCH_PLAN approval scope covers both digests. The worker
  (`DeviceRunWorkflow`) refuses a missing or changed build before any device starts, runs the baseline, three
  replays and the control build in fresh device sessions through `bugclone_devices`, lets the oracle and the
  verification gate decide, and packages a signed `SOURCE_REFERENCE` device capsule (`app/device-target.json`,
  device launch template, portability prerequisites; no builds inside). `python -m bugclone_orchestrator replay
  --device-builds` replays it offline on a device host after checking the digests and the adapter preflight.
  `scripts/demo/run_native_demo.py` (`just demo-native <android|electron|ios>`) and
  `.github/workflows/demo-native.yml` run the Android, Electron and iOS cases end to end. New worker settings:
  `BUGCLONE_ORCHESTRATOR_DEVICE_BUILDS_DIR` and device boot/install/XCUITest timeouts.
- Helm `worker.runner.mode=kubernetes` (ADR 0015, proposed): cluster- and hardened-profile sandboxes
  run as namespaces on the execution cluster through `KubernetesRunner`. Hardened uses a gVisor
  RuntimeClass and is refused without one. The worker uses a namespaced service account with an
  expiring projected token and a ValidatingAdmissionPolicy. `bootstrap.operatorToken` generates the
  first operator token into a kept Secret, and the migration job registers its digest
  (`python -m bugclone_api operator-token --from-env`). The `cluster-live` workflow submits 20
  concurrent reproduction runs and one hardened run through the API on a 3-node kind cluster
  (`scripts/demo/cluster_api_runs.py`).
- `examples/demo-source-included` (`just demo --case demo-source-included`): the data-only demo with a
  source tree free of secret-like literals, so its verified run exports as a `SOURCE_INCLUDED` capsule;
  the `capsule-replay` workflow replays that capsule on a fresh runner to `VERIFIED_REPRODUCTION`
  with a passing negative control.
- Master §19.7 operational targets: `compose.backup.yaml`, a scheduled backup profile for the Compose
  stack (pg_dump snapshot plus home tar every 5 minutes by default, checksummed, with a restore
  service); `BUGCLONE_RATE_LIMIT_BACKEND=database` shares rate-limit buckets between API worker
  processes, and the Compose API runs two workers; a worker that takes over a run, and the reaper,
  remove the sandboxes of a worker whose heartbeat lease expired. The `ops-targets` workflow gates
  the 50-concurrent-clients latency profile and measures orphan cleanup and the backup-profile RPO/RTO.

- Master §17 release checks: a `coverage` workflow enforces 85 % line coverage for every policy,
  oracle and state-machine file of the Python and Rust code (`scripts/dev/coverage_gate.py`, scope
  in `scripts/dev/coverage-scope.json`) and reports branch coverage; a `capsule-replay` workflow
  exports a `SOURCE_REFERENCE` and a `SOURCE_INCLUDED` capsule of the demo order system and replays
  them on a fresh runner, including the refusals (no source, tampered capsule, unsupported profile);
  `docs/known-limitations.md` lists what the release does not do yet.
- Composite multi-store datasets (FP-06, FT-04): contracts 0.12 add `LogicalEntityMap`, synthetic
  `FixtureProvenance`, `CompositeBarrierReport` and the `FixtureSet` fields `logical_entity_map_ref`,
  `provenance` and `seed_versions`; `bugclone_datastores.composite.LoadBarrier` restores every store
  only while the application is stopped, checks the logical mapping across stores and starts the
  application only after the barrier is released (PostgreSQL and MongoDB drivers included).
- Full benchmark rounds on GitHub Actions (`benchmark-full`, weekly and on dispatch): both locked
  suites sharded over hosted runners (`python -m bugclone_bench.shards`) and merged into one report,
  an anonymised raw per-case metrics export (`python -m bugclone_bench.raw_metrics`) and the public
  benchmark methodology (`benchmarks/METHODOLOGY.md`, Master §19.7).
- Shared domain contracts (`bugclone_domain`) with JSON Schema export for cases, AppSpec, test
  plans, oracles, oracle results, datasets, capsules, discovery specs and API DTOs.
- Spec-driven development artifacts: constitution, Spec Kit templates, canonical requirement index
  (`specs/requirements.yaml`, 249 IDs), traceability map, feature specs for all feature groups,
  decision register and architecture decision records 0001–0014.
- Spec tooling: `scripts/spec/validate.py`, `check_traceability.py` (including the release gate)
  and `check_contract_drift.py`.
- Cross-platform developer scripts for Rust and JavaScript tests, engine and image builds,
  documentation checks and a release dry run with a lockfile-derived dependency inventory.
- Container images for the API, worker, Web UI and MCP server with non-root users and health
  checks.
- Docker Compose profiles for local, team (Temporal, Caddy TLS, OIDC) and observability
  (OpenTelemetry Collector with redaction, Prometheus, Grafana) deployments.
- Helm chart with restricted Pod Security, default-deny NetworkPolicies, a migration hook, an
  optional evaluation PostgreSQL and a values schema.
- Prometheus alert rules and Grafana dashboards for runs, queue, workers, sandboxes, cleanup,
  policy denials and model usage.
- GitHub workflows for CI, Docker integration suites, release dry run, CodeQL, dependency review,
  dependency audit and the spec guard; Dependabot, issue forms and CODEOWNERS.
- User and operator documentation, Russian quick start, contribution guide and security policy.
- GA release pipeline (Master stage 29, FP-30, NFR-26): `release.yml` builds the Python wheels and
  sdists, the npm SDK and capture extension, the Rust engine for Linux x86_64, macOS arm64 and Windows
  x86_64, every product image (linux/amd64 OCI) and the Helm chart, each with an SBOM, plus
  `SHA256SUMS` and `release-manifest.json`. On a signed annotated tag that GitHub verified (or a
  rehearsal with `sign=true`) it signs and attests keylessly with cosign (SPDX, CycloneDX and SLSA v1
  provenance), verifies everything in a job without an OIDC token with the shipped
  `verify-release.py`, and publishes to GHCR and a draft GitHub release only after the maintainer
  approves the `release` environment. Procedure and checklist: `docs/operations/release.md`.
- A redesigned `README.md` for every reader: plain-language overview, real screenshots of the web UI and
  CLI from the §19.8 demo runs (`docs/assets/readme/`), the demos with one command each, key results
  linked to their evidence records, and a documentation map. The screenshots are produced by the
  `readme-screenshots` workflow (`workflow_dispatch`), which runs the demos on the Compose stack of a
  GitHub-hosted runner and captures the pages with Playwright.

### Fixed

- iOS: an XCUITest run is now an infrastructure error, and is retried instead of judged, when every
  one of its failures is an XCTest automation timeout: "Timed out while evaluating UI query" or
  "Timed out while synthesizing event" (FP-19, FT-15).
- The web UI presents a `VERIFY_FIX` run by its fix verdict: the run header, the completion notice, the
  Verification tab, the report summary and the runs tables no longer show "Not evaluated" or "Finished
  without a verified reproduction" for a fix run, and each fix verdict is explained.
- `GET /runs/{id}/report` of a `VERIFY_FIX` run states the fix verdict and its reasons (`summary`,
  `verification.reasons`, outcomes and negative control on the patch) instead of a generic summary.
- The sandbox executor opens one connection per oracle request: a target that closes a kept-alive
  connection after a 500 no longer turns the next request into an `INFRA_ERROR` (a fix that broke
  accepted requests was reported `INCONCLUSIVE` instead of `REGRESSION_FOUND`).
- The pytest runtime rendered into capsules (`bugclone_oracle/render/_pytest_runtime.py`) also opens
  one connection per request, so an offline capsule replay against a target that closes the connection
  after a 500 reports the violated rule instead of a scenario infrastructure error. Capsules exported
  earlier, including the published `examples/sample-capsules`, keep the previous runtime.
- A local `bugclone replay --source DIR` refuses a directory of another revision before any command
  (`SOURCE_MISMATCH`, exit code 14): a git working tree is checked by its `HEAD` commit and its tracked
  files, a plain directory by the `content_sha256` that capsules now record in `app/source.lock.json`
  (Master §17, NFR-20, T-32). Capsules exported earlier keep the lockfile-only check.
- `scripts/dev/export_capsule_variant.py` reviews the `EXPORT_CAPSULE` approval that a capsule download
  asks for (with `--yes` only) instead of failing.
- The export leak gate scans tar and tar.gz members (the `SOURCE_INCLUDED` source archive) instead of
  blocking them as an unrecognised binary; links, devices, unreadable or oversized archives still block
  (T-10, NFR-24). The demo sources still trip the `PASSWORD` and `HIGH_ENTROPY` detectors, so their
  `SOURCE_INCLUDED` export stays blocked (docs/known-limitations.md).
- `scripts/demo/run_demo.py` resolves a relative `--work-dir` before `git archive` runs in the demo
  repository, and creates the parent directory of `--summary-json`.
- BugCloneBench reproduction (FP-29):
  - synthesis runs after a reference match and is pinned to the rows the oracle names; it only
    replaces a reference that reproduced;
  - a counted witness gets its child rows;
  - a synthesized dataset is checked only with checks that do not read the actions;
  - concurrent identical uploads share one artifact;
  - a dataset already evaluated is not evaluated or recorded again (flaky oracles);
  - the in-process bench worker runs as many cases as the runner drives;
  - benchmark shards keep the worker log.

  Run 50925848670: `core.synthetic_share` 0.357 -> 0.771, `core.vrr` 0.792 -> 0.906, holdout
  0.739 -> 0.913, zero false VERIFIED.
- Discovery recall (BD-22): walk strategies explore sibling-first orderings and transition the
  newest resource not yet transitioned, a rejected step is retried once with its next value, a
  data-caused hand-off is decided by the dataset negative control of the approved trigger, the full
  benchmark round gives the shard workers the dataset engine, and the bench scores a typed refusal as
  the answer of an infra scenario that expects it. DiscoveryBench recall 10/24 -> 24/24 (run 50903972980).

- The `warehouse-crm` demo verifies: its reference predicates carry `allocation-consistency-rule`,
  so the dataset negative control can no longer drop a confirmed allocation while keeping the stored
  `allocated_quantity` (before: negative control `MATCHED_FAILURE`, run `CANDIDATE`).
- Dataset reduction of `warehouse-allocation-overcommit` reaches the benchmark bound (6–14 rows):
  the oracle variable `order_id` now names `public.sales_orders#3015`, and the synthetic accounts the
  evaluator mints tokens for are reduction roots, so the closure-first candidate is a loadable test
  state. Before, the reduction had no roots, started from all 942 rows and stopped at about 130–320
  rows with `budget_exhausted`; now the closure has 11 rows and the result is 10 rows,
  `one_minimal`, after 13–21 candidate evaluations. Later reducer row passes check one removal per
  row instead of a ddmin from granularity 1.
- Submitting a plan or starting a run no longer fails with a spurious `409 VERSION_CONFLICT` when
  the analysis worker records its result at the same moment. The plan link on the analysis and the
  run start on the case are single conditional updates that bump the version without requiring the
  one the request read, the worker's case transition skips a case a run already took, and a late
  analysis result keeps a plan the user submitted meanwhile. Editing a case from a stale
  `expected_version` is still a `VERSION_CONFLICT`. The demo waits while the analysis is
  `PENDING` or `RUNNING` (before, it only waited for `PENDING`) and retries a rolled-back plan
  submission with one idempotency key, like the run start.
- A discovery finding promoted to `VERIFIED_DEFECT` now names the capsule its verification run
  packaged (`FindingOut.capsule_id`), so the finding replays and exports as a capsule (BD-18).
  Before, `capsule_id` stayed empty and the DiscoveryBench capsule replay gate failed on every
  verified finding.
- Registering the same invariant version from concurrent requests (two campaigns of one project)
  answers every request with the one record instead of `409 CONFLICT`; before, concurrently run
  DiscoveryBench scenarios of one application ended `ERROR`.
- `bugclone discover run --wait` and `discover wait` take a CI policy: `--fail-on-severity` and
  `--known-findings` (BD-21).
- An API invariant (documented HTTP status rules) is now handed off for verification: its oracle
  declared `invariant_violation`, a category its status checks cannot produce, so the triage replay
  of the very failure ended `DIFFERENT_FAILURE` and the candidate never reached `VERIFIED_DEFECT`.
- A discovery campaign reports `COMPLETED` only after the verification run of every hand-off is
  enqueued; before, a client could see a handed-off candidate without its reproduction run.
- The `bugclone-api` sdist now carries the Alembic migrations, so a wheel built from it (as a release
  and PyPI build it) bundles them; before, building a wheel from the sdist failed.

### Security

- Third-party Compose images (NFR-26, decision DEC-028, confirmed by the maintainer; risk approval until 2027-03-24): every image BugClone does not build
  is pinned by tag and index digest, one pin per image across the Compose files, the Helm chart's
  `postgresql.image` and the Docker-marked tests, and a contract test fails on a tag without a digest.
  Each sits on the newest upstream patch of its minor line: Grafana 13.4.0 to 13.4.1; `postgres:16.16-alpine`,
  `caddy:2.11.9`, `temporalio/ui:2.61.0`, `prom/prometheus:v3.17.0` and
  `otel/opentelemetry-collector-contrib:0.167.0` are already the newest patch and are now pinned to
  the digest of their current upstream build. The tests' Caddy image moves from 2.10.2 to the Compose pin.
  `docs/operations/third-party-images.md` lists the pins and says that an operator who replaces one of
  these images takes over its patching.
- Container image findings (NFR-26): the worker image ships kubectl v1.36.8 instead of v1.36.4 (16 of
  its 21 HIGH findings fixed) and pins the `docker:29.10.2-cli` image by index digest; the
  browser-runner runtime no longer ships the npm CLI and corepack of the Playwright base image (22 HIGH
  findings with a fixed version in npm's bundled `tar`), its production dependencies are installed in a
  separate build stage and the build fails if npm is left on `PATH`. HIGH findings in product images:
  624 before, 585 after.
- The team Compose overlay runs `temporalio/server:1.31.7` instead of `temporalio/auto-setup:1.29.7`,
  which Temporal no longer publishes and whose binaries carried 9 CRITICAL findings (0 now). Two one-shot
  `temporalio/admin-tools:1.31.7` jobs replace what auto-setup did at start: `temporal-schema` creates
  and upgrades the PostgreSQL schemas, `temporal-namespace` registers the `bugclone` namespace; API,
  worker and Temporal UI start after it. The server reads an empty dynamic configuration from
  `infrastructure/compose/temporal-dynamicconfig.yaml`. Both Temporal images are pinned by tag and index
  digest; 1.31.7 brings Go 1.26.12 and `golang.org/x/net` 0.64.0 (the 42 HIGH findings of the 1.30.10
  server and admin-tools images fixed, 0 left; `docs/evidence/nfr-26-temporal-1-31-2026-12-24.md`) and
  core schema 1.19 / visibility schema 1.14, which `temporal-schema` applies. No released version
  shipped a Temporal 1.29 database, so the overlay skips 1.30 (decision DEC-027, confirmed by the maintainer); a
  database created from an unreleased checkout runs once with the 1.30.10 images first. The remaining HIGH and CRITICAL image findings are triaged
  in `docs/evidence/nfr-26-triage-2026-12-24.md`; no new exception was added.
- The Web UI image no longer ships `sharp` and its prebuilt libvips (LGPL-3.0-or-later), which were
  traced into the Next.js standalone output but never used (image optimisation is now off; the UI has no
  `next/image`), nor the npm CLI of the Node.js base image (22 HIGH findings with a fixed version in its
  bundled `tar`). The image build fails if a libvips package is left (NFR-30, NFR-26).
- Licensing (NFR-30): ADR 0014 records the maintainer-confirmed amendment DEC-024 (unmodified,
  dynamically loaded LGPL libraries with licence text and source pointer are allowed; today only
  `psycopg` in the runner image). `NOTICE` and `THIRD-PARTY-NOTICES.md` no longer call it pending and
  no longer list libvips as shipped, since the web image does not contain it.
- The Python dependency audit runs through `scripts/dev/pip_audit_gate.py`: an advisory passes only
  while a time-limited entry of `security/pip-audit-exceptions.toml` accepts it for the exact package
  version and no fixed version exists. pillow 13.0.0 CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9, no upstream
  fix yet) is accepted until 2027-01-22 on the repository owner's instruction of 2026-12-23; no product
  code uses the affected `PIL.ImageMath`, and a contract test keeps it that way (NFR-26).
- The launch policy checks mapping-form `extra_hosts` entries like list entries: a
  `host.docker.internal` key is denied as `host_gateway` (FR-11, TH-03).
- The Docker socket is mounted only into the worker of the local trusted profile; team and
  Kubernetes deployments use a dedicated runner host over Docker TLS.
- All third-party images and CI actions are pinned.
- Container image vulnerability scan (`image-scan.yml`, `scripts/dev/image_scan.py`): the product
  images are scanned with a pinned Trivy image; any CRITICAL finding in a product image fails the
  job, and JSON and SARIF reports are uploaded as artifacts (NFR-26). The three CRITICAL Debian CVEs
  that have no fix (CVE-2026-115490, CVE-2026-116375 in libmbedcrypto16; CVE-2026-6653 in libxml2) are
  accepted until 2027-01-22 on the repository owner's instruction of 2026-12-23. The acceptance is in
  `security/trivyignore.yaml`, limited to the exact package versions, with the FFmpeg input policy as
  mitigation.
- All Debian-based product images moved to Debian 13.8 (trixie) bases pinned by tag and digest
  (Python 3.12.16, Node 24.24.0) and apply pending Debian security updates at build time. This cut
  CRITICAL image findings from 53 to 6 (NFR-26).
- FFmpeg and ffprobe accept only local MP4/QuickTime, Matroska/WebM and AVI files: every call passes
  `-protocol_whitelist file`, `-format_whitelist mov,matroska,avi` and an explicit `-f`, and DASH, IMF,
  HLS and URL inputs such as `rist://` are rejected with a typed error before FFmpeg runs (NFR-26, TH-04).
- The Python SDK always builds a certificate-validating TLS context; `verify` accepts `True` or an
  existing CA bundle file or directory and refuses anything else.
- Built capsule directories, extracted capsules and extracted media archives are written with
  owner-only permissions (0600).
- Linear-time parsing replaces backtracking-prone patterns in the TypeScript SDK (URLs, PEM keys),
  the traceability scanner and the WebVTT caption builder, which now escapes cue markup.
- A pnpm override pins parse5 to ^8.1.1 (GHSA-wp8c-jm64-5g84, NFR-26) for the dev-only
  `addons-linter > cheerio` chain of the capture extension; nothing shipped at runtime used parse5 7.

[1.0.0]: https://github.com/ElmarNazarov/BugClone/releases/tag/v1.0.0
