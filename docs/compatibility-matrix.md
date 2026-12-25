# Compatibility matrix

This matrix lists only what has actually been exercised: a CI workflow of this repository or a
recorded run in [docs/evidence](evidence/README.md). Every row names its source. A combination that
is not listed, or is marked **not tested**, is not supported by this release, even if it may work.
Master §2.3 and §19 certify concrete profiles, not every combination of components.

Status values:

* **tested (CI)**: a workflow of this repository runs it; the evidence column names a green run.
* **tested (local)**: recorded on the maintainer's development host, not in CI.
* **BLOCKED**: the product returns a typed `BLOCKED` result with remediation on this host.
* **not tested**: no run exists; nothing is claimed.

Product version: 1.0.0. Contract set `CONTRACTS_VERSION` 1.0. Rows marked tested cite the runs that
produced them, most of them on the 0.9.0 release candidate; see the [support policy](support-policy.md).

## Host profiles

| Profile | Tested versions | Status | Source |
|---|---|---|---|
| Linux, Compose stack (small profile, 4 vCPU / 16 GiB) | GitHub `ubuntu-latest` (Ubuntu 26.04.1), Docker Engine 29.4.2, Compose 5.1.3 | tested (CI) | `host-profiles.yml`; [NFR-01/19 record](evidence/nfr-01-19-host-profiles-2026-12-21.md) |
| Linux, reference profile (8 threads / 32 GiB) | none | not tested | [NFR-01/19 record](evidence/nfr-01-19-host-profiles-2026-12-21.md) |
| Linux, unit, contract, integration, coverage, capsule replay | GitHub `ubuntu-24.04` | tested (CI) | `ci.yml`, `integration.yml`, `coverage.yml`, `capsule-replay.yml`; [section 17 checks](evidence/section-17-checks-2026-12-22.md) |
| Linux distributions other than GitHub's Ubuntu images | none | not tested | — |
| Windows 11 + Docker Desktop (WSL 2), Compose stack | Windows 11 Pro 10.0.26300, Docker 29.7.2, Compose 5.4.0 | tested (local) | [stack record](evidence/stack-2026-11-29.md), [small profile install](evidence/wave4-stack-small-profile-install.md) |
| Windows, native engine and data gate (MSVC) | `windows-latest` (Windows Server 2025, VS 2026), MSVC cl 19.52, rustc 1.100.1 | tested (CI) | `native-ios-windows.yml`; [stage 22 iOS/Windows](evidence/stage-22-ios-windows-2026-12-22.md) |
| Windows, sandboxed runs on a CI runner | Windows-containers Docker engine only | BLOCKED | [stage 22 iOS/Windows](evidence/stage-22-ios-windows-2026-12-22.md) |
| macOS as a product host (Docker Desktop + Compose) | none | not tested | — |
| macOS for the iOS simulator gate | `macos-15-intel` and `macos-15`, macOS 15.8.3 | tested (CI) | [stage 22 iOS/Windows](evidence/stage-22-ios-windows-2026-12-22.md) |

Master T-30 asks for a demo smoke on Linux, macOS and Windows/WSL2; only Linux (CI) and
Windows/WSL2 (local) have records. The minimum versions in [Getting started](getting-started.md)
(Docker Engine 24, Compose 2.24, uv 0.11, just 1.20, Git 2.40) are not tested as minimums.

## Toolchains

| Component | Tested | Declared range | Status of the rest of the range | Source |
|---|---|---|---|---|
| Python | 3.12 (CI), 3.12.9 (local); images `python:3.12.12` | `>=3.12` | 3.13+ not tested | all workflows (`PYTHON_VERSION`) |
| uv | 0.11.32 | — | other versions not tested | all workflows (`UV_VERSION`) |
| Node.js | 24 (24.24.0) | `engines >=22` | Node 22 not tested | `ci.yml`, `integration.yml`; [stage 22 Android/Electron](evidence/stage-22-android-electron-2026-12-22.md) |
| pnpm | 10.34.10 | — | — | `package.json` |
| Rust | stable (CI, unpinned), nightly-2026-12-15 (coverage), 1.92 (worker image), 1.100.1 (Windows) | MSRV 1.80 | MSRV not tested | `ci.yml`, `coverage.yml`, `infrastructure/docker/worker.Dockerfile` |

## Containers and orchestration

| Component | Tested versions | Status | Source |
|---|---|---|---|
| Docker Engine / Compose | 29.4.2 / 5.1.3 (CI); Docker Desktop 29.7.2 / 5.4.0 (local) | tested | [NFR-01/19 record](evidence/nfr-01-19-host-profiles-2026-12-21.md) |
| Kubernetes (kind) | kind v0.33.0, `kindest/node:v1.36.4`, 3 nodes | tested (CI) | `cluster-live.yml`; [stage 24 cluster/gVisor](evidence/stage-24-cluster-gvisor-2026-12-22.md) |
| Kubernetes 1.27 to 1.35 | chart `kubeVersion >=1.27.0-0`; 1.27 and 1.33 only rendered offline (kubeconform) | not tested live | [team and Helm record](evidence/wave4-stack-team-helm.md) |
| Helm | 3.22.2 | tested (CI) | `cluster-live.yml` |
| gVisor (`runsc`) | release 20261214.0 (Docker runtime and kind RuntimeClass) | tested (CI) | [stage 24 cluster/gVisor](evidence/stage-24-cluster-gvisor-2026-12-22.md) |
| Multi-VM clusters, managed Kubernetes | none | not tested | [stage 24 cluster/gVisor](evidence/stage-24-cluster-gvisor-2026-12-22.md) |
| Temporal (team workflow backend) | server `temporalio/server:1.31.7` with `temporalio/admin-tools:1.31.7` setup jobs, both pinned by index digest (core schema 1.19, visibility schema 1.14; 1.30.10 and before it `temporalio/auto-setup:1.29.7`, discontinued upstream, only on unreleased checkouts of 2026-12-24), SDK temporalio 1.38.0 | server starts; the Temporal worker fails at start (known xfail) | [team and Helm record](evidence/wave4-stack-team-helm.md), [NFR-26 triage](evidence/nfr-26-triage-2026-12-24.md) |
| Team TLS entry point, Temporal UI | `caddy:2.11.9`, `temporalio/ui:2.61.0`, both pinned by index digest | tested (CI): team e2e | `integration.yml`, [third-party images](operations/third-party-images.md) |
| Observability overlay | `grafana/grafana:13.4.1` (13.4.0 before 2026-12-25), `prom/prometheus:v3.17.0`, `otel/opentelemetry-collector-contrib:0.167.0`, all pinned by index digest | tested (CI): observability e2e | `integration.yml`, [third-party images](operations/third-party-images.md) |

## Browsers

| Engine | Tested version | Status | Source |
|---|---|---|---|
| Playwright | 1.66.1 (`mcr.microsoft.com/playwright:v1.66.1-noble`) | — | `infrastructure/runner-images/browser-runner/Dockerfile` |
| Chromium | 161.0.8219.4 | tested (local): verified reproduction 3/3; Web UI e2e in CI | [browsers record](evidence/wave4-runner-faults-browsers.md), `integration.yml` |
| Firefox | 162.0.1 | tested (local) | [browsers record](evidence/wave4-runner-faults-browsers.md) |
| WebKit | 27.2 | tested (local) | [browsers record](evidence/wave4-runner-faults-browsers.md) |

## Native applications

| Platform | Tested versions | Status | Source |
|---|---|---|---|
| Android | emulator 37.3.10.0, `system-images;android-34;default;x86_64` (API 34) on Linux with KVM | tested (CI): known defect and negative control | [stage 22 Android/Electron](evidence/stage-22-android-electron-2026-12-22.md) |
| iOS | Xcode 16.4, iOS 26.2 simulator, iPhone 16 | tested (CI); physical devices not tested | [stage 22 iOS/Windows](evidence/stage-22-ios-windows-2026-12-22.md) |
| Electron | 45.8.2 (CDP driver, Xvfb, Linux) | tested (CI); other Electron versions not tested | [stage 22 Android/Electron](evidence/stage-22-android-electron-2026-12-22.md) |

## Datastores and dependencies

| Store | Tested image | Status | Source |
|---|---|---|---|
| PostgreSQL 16 (product metadata) | `postgres:16.16-alpine` (Compose and Helm pinned by index digest) | tested (CI) | `compose.local.yaml`, `cluster-live.yml`, [NFR-01/19 record](evidence/nfr-01-19-host-profiles-2026-12-21.md) |
| PostgreSQL 17 (application under test) | `postgres:17.5-alpine` | tested (CI) | `cluster-live.yml`, [browsers record](evidence/wave4-runner-faults-browsers.md) |
| MongoDB | `mongo:7.0` | tested (local) | [FP-06 composite dataset](evidence/fp-06-composite-dataset-2026-12-21.md) |
| MySQL | `mysql:8.4` | Docker test exists; no recorded run | `workers/runner-launcher/tests/test_docker_seeding.py` |
| SQLite | standard library (3.38+ declared) | not tested at a recorded version | [datastore adapters](../adapters/datastores/README.md) |
| Redis | `redis:7.4-alpine` as a dependency service | tested (local); no Redis store driver ships | [browsers record](evidence/wave4-runner-faults-browsers.md), [known limitations](known-limitations.md) |
| Kafka, RabbitMQ | `apache/kafka:3.9.0`, `rabbitmq:4.0-alpine` | not tested (no recorded run) | [dependency adapters](../adapters/dependencies/README.md) |

## Interfaces and formats

| Contract | Version | Compatibility rule | Source |
|---|---|---|---|
| REST API | base path `/api/v1` | frozen v1 surface, checked by `scripts/spec/check_contract_freeze.py` | [contract baseline](../specs/026-benchmark-final-release/contracts/v1/README.md) |
| CLI | exit codes 0, 10–15 (Master §10.2); `--json` output | frozen v1 surface | [CLI reference](cli.md) |
| MCP tools | tool contract `1`; MCP Python SDK 1.30.0 (`mcp>=1.20,<2`); transport tests use protocol revision 2025-06-18 | frozen v1 surface | `mcp/server/tests` |
| Capsule format | `bugclone.capsule.v1` (other schema versions are refused before replay) | frozen v1 surface; [published sample capsules](../examples/sample-capsules/README.md) | [Capsule format](capsule-format.md) |
| JSON schemas | all `bugclone.*.v1` identifiers under `schemas/` | frozen v1 surface | [contract baseline](../specs/026-benchmark-final-release/contracts/v1/README.md) |

Capsule replay on a fresh runner: `SOURCE_REFERENCE` with the exact source revision and
`SOURCE_INCLUDED` from the capsule's own source both pass on GitHub `ubuntu-24.04`; refusals (no
source, tampered capsule, wrong revision, unsupported profile) are checked in the same workflow
(`capsule-replay.yml`; [section 17 follow-up](evidence/section-17-followup-2026-12-22.md)).

## Integrations

GitLab, Jira, Linear and Slack are tested against contract fixtures only; live verification was not
performed ([known limitations](known-limitations.md)).

## How this matrix is maintained

A row changes only together with a CI workflow or an evidence record that shows the run. Widening a
declared range (for example Node 22 or Kubernetes 1.27) needs a run on that version first. A change to
the public support matrix is a maintainer decision (Master §20.7).
