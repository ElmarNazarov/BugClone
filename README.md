# BugClone

<p align="center"><img src="docs/assets/banner.svg" alt="BugClone: report, sandbox, oracle, minimal data, Bug Capsule" width="100%"></p>

<p align="center">
  <a href="https://github.com/ElmarNazarov/BugClone/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/ElmarNazarov/BugClone/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/ElmarNazarov/BugClone/actions/workflows/codeql.yml"><img alt="CodeQL" src="https://github.com/ElmarNazarov/BugClone/actions/workflows/codeql.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/ElmarNazarov/BugClone/actions/workflows/spec-guard.yml"><img alt="Spec guard" src="https://github.com/ElmarNazarov/BugClone/actions/workflows/spec-guard.yml/badge.svg?branch=main"></a>
</p>
<p align="center">
  <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white">
  <img alt="Rust engine" src="https://img.shields.io/badge/Rust-engine-B7410E?style=flat-square&logo=rust&logoColor=white">
  <img alt="TypeScript SDK and Web" src="https://img.shields.io/badge/TypeScript-SDK_and_Web-3178C6?style=flat-square&logo=typescript&logoColor=white">
  <img alt="Docker sandboxes" src="https://img.shields.io/badge/Docker-sandboxes-2496ED?style=flat-square&logo=docker&logoColor=white">
  <img alt="MCP server" src="https://img.shields.io/badge/MCP-server-0F766E?style=flat-square">
  <img alt="version 0.9.0 unreleased" src="https://img.shields.io/badge/version-0.9.0_unreleased-D97706?style=flat-square">
  <a href="LICENSE"><img alt="Apache 2.0 licence" src="https://img.shields.io/badge/licence-Apache_2.0-15803D?style=flat-square"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#project-stage">Project stage</a> ·
  <a href="docs/index.md">Documentation</a> ·
  <a href="docs/ru/quickstart.md">Russian quick start</a>
</p>

BugClone turns a bug report (screenshots, logs, traces, a description and an authorized source
revision) into a **verified, minimal, replayable Bug Capsule**: an isolated environment, a synthetic
dataset, an executable test and an oracle that proves the same failure happens again. It can also
check whether a proposed fix really removes the failure, and look for unknown defects in an
application you own under explicit invariants and budgets.

> **A model never decides the verdict.** Only a deterministic oracle does, running in fresh sandboxes
> with a negative control.

## How it works

```mermaid
flowchart LR
  R[Bug report] --> A[Analysis and plan]
  A --> H{Human approval}
  H --> S[Isolated sandbox]
  S --> O{Deterministic oracle}
  O -->|same failure| M[Minimal synthetic data]
  M --> C[Signed Bug Capsule]
  C --> P[Offline replay]
  C --> F[Fix verification]
```

In the [recorded demo run](docs/evidence/stack-2026-11-29.md), BugClone went from report to verified
fix in **135 s**. It reduced the dataset from **1,054 rows to 5**, matched **3 of 3** replays and
produced a signed capsule of about **30 KB**.

## Quick start

Requirements: Docker Desktop or Docker Engine with Compose v2, [uv](https://docs.astral.sh/uv/),
[just](https://just.systems/), Git. Node.js 24 and pnpm 10 only for Web UI or TypeScript SDK work.

```powershell
just setup          # uv sync --all-packages and pnpm install
just build-images   # builds the bugclone/*:dev images locally (nothing is pushed)
just up             # local single-user stack, every port bound to 127.0.0.1
just demo --yes     # report -> analysis -> reproduction -> verified capsule -> verified fix
just down           # stops the stack and keeps the data volumes
```

Ports: API 7460, Web UI 7461, MCP 7462. Other demos: `just demo --list-cases`. The small host profile
(4 CPU threads, 16 GiB) is `just up --small`; a team deployment with PostgreSQL, Temporal, OIDC, TLS and
Helm is described in the [operator guide](docs/operator-guide.md).

## Project stage

**Now: release candidate preparation for 0.9.0.** All 26 feature areas have code; **61 of 121** planned
tasks are closed with evidence. The rest are still open because their tests or evidence are incomplete.

| Area | Master stages | Specs | Tasks closed |
|---|---|---|---|
| Foundation and governance | 1 to 2 | [001](specs/001-sdd-governance/spec.md), [002](specs/002-projects-access-audit/spec.md) | `███░░░░░░░` 4/13 |
| Intake, privacy and analysis | 3, 8 | [003](specs/003-intake-evidence-privacy/spec.md) | `█████░░░░░` 3/6 |
| Runtime isolation and oracle | 4 to 5 | [004](specs/004-runtime-isolation/spec.md), [005](specs/005-oracle-verification/spec.md) | `████░░░░░░` 5/13 |
| Data engine and synthetic data | 6 to 7 | [006](specs/006-data-engine/spec.md) | `███░░░░░░░` 2/7 |
| Durable workflow and capsules | 9 to 10 | [007](specs/007-capsule-replay/spec.md), [008](specs/008-durable-workflow/spec.md) | `███████░░░` 6/9 |
| Web UI, capture and MCP | 12 to 13 | [009](specs/009-mcp-server/spec.md), [013](specs/013-web-ui-capture/spec.md) | `██░░░░░░░░` 1/5 |
| CI and fix verification | 14 | [010](specs/010-github-ci-fix-verification/spec.md) | `░░░░░░░░░░` 0/2 |
| Operations, quality and release | 11, 15 to 17 | [011](specs/011-operations-llm-admin/spec.md), [012](specs/012-release-docs-extensibility/spec.md), [014](specs/014-quality-attributes/spec.md), [015](specs/015-threat-model/spec.md) | `█████░░░░░` 10/21 |
| Adapters, visual and async labs | 18 to 20 | [016](specs/016-adapters-multistore/spec.md), [017](specs/017-cross-browser-visual-lab/spec.md), [018](specs/018-distributed-async-flaky/spec.md) | `█████░░░░░` 6/12 |
| Source analysis and fix lab | 21 | [019](specs/019-source-analysis-fix-lab/spec.md) | `██████████` 3/3 |
| Native adapters and integrations | 22 to 23 | [020](specs/020-native-adapters/spec.md), [021](specs/021-integrations-ecosystem/spec.md) | `██████████` 8/8 |
| Team and scalable deployment | 24 | [022](specs/022-team-scalable-deployment/spec.md) | `██░░░░░░░░` 1/4 |
| Autonomous discovery | 25 to 27 | [023](specs/023-discovery-core/spec.md), [024](specs/024-discovery-strategies/spec.md), [025](specs/025-discovery-verification-platform/spec.md) | `███████░░░` 10/14 |
| Full benchmark and final release | 28 to 29 | [026](specs/026-benchmark-final-release/spec.md) | `█████░░░░░` 2/4 |

Task states come from `specs/*/tasks.md`. Requirement coverage is reported by `just spec-trace`.

**Before 0.9.0 can be released**

- [ ] Close the remaining tasks and the gaps in the [traceability report](docs/evidence/evidence-traceability-report.md)
- [ ] Run the full locked benchmark suites
- [ ] Get maintainer acceptance of the evidence and approval of the Master specification
- [ ] Complete an independent human review

Android SDK, Xcode, MSVC, Kubernetes and gVisor were absent on the reference host. Profiles that need
them return a typed `BLOCKED` or unsupported result instead of a simulated success. Measurements and
reviews, including failed and partial ones, are in [docs/evidence](docs/evidence/README.md). What
this release does not do yet is listed in [Known limitations](docs/known-limitations.md).

## Interfaces

All interfaces share one REST API (`/api/v1`) and one permission model:

| Interface | Where |
|---|---|
| CLI `bugclone` (stable `--json`, CI exit codes) | [apps/cli](apps/cli), [docs/cli.md](docs/cli.md) |
| REST API (FastAPI, OpenAPI) | [apps/api](apps/api), [docs/api.md](docs/api.md) |
| Web UI (Next.js, English and Russian) | [apps/web](apps/web) |
| Python and TypeScript SDKs | [packages/sdk-python](packages/sdk-python), [packages/sdk-typescript](packages/sdk-typescript) |
| MCP server (stdio and Streamable HTTP) | [mcp/server](mcp/server) |
| Browser capture extension (consent recorder) | [apps/capture-extension](apps/capture-extension) |

## Repository map

| Path | Contents |
|---|---|
| `packages/domain` | Shared contracts (Pydantic); `schemas/` is generated from them |
| `packages/engine-rs`, `packages/engine-bridge` | Rust constraint and reduction engine and its Python bridge |
| `packages/oracle`, `packages/capsule`, `packages/privacy`, `packages/discovery`, ... | Core libraries |
| `workers/orchestrator`, `workers/runner-launcher`, `workers/media-worker` | Durable workflows, sandbox runner, OCR and video frames |
| `adapters/` | App, datastore, dependency and device adapters |
| `examples/` | Four fictional demo applications with planted defects |
| `benchmarks/` | BugCloneBench, DiscoveryBench and NFR measurements |
| `infrastructure/` | Dockerfiles, Compose, Helm, observability |
| `specs/` | Spec-driven artifacts: 26 features with spec, plan, tasks and analyze records |
| `docs/` | User, operator and architecture documentation, ADRs, evidence |

The coordination rules for contributors and coding agents are in [AGENTS.md](AGENTS.md) and
[docs/architecture/implementation-guide.md](docs/architecture/implementation-guide.md).

## Checks

```powershell
just check              # ruff, mypy strict, spec validation, contract drift
just test-unit          # Python, Rust and TypeScript unit and contract tests
just test-integration   # Docker suites (bctest-* resources, always cleaned up)
just e2e                # whole-stack end-to-end tests
just spec-trace         # requirement -> test traceability
```

<details>
<summary><b>Key architecture decisions</b></summary>

Decisions taken where the specification leaves a choice are recorded, with their level under the
change-control process of Master §20.7, in
[docs/specifications/decisions.md](docs/specifications/decisions.md); long-lived ones are ADRs in
[docs/adr](docs/adr/README.md). The most visible ones:

* **Monorepo** with a uv workspace (Python 3.12), a pnpm workspace and a Rust workspace (ADR 0001).
* **Data engine** in Rust over JSON Lines, called through a bridge; on hosts where native binaries are
  blocked it runs from the `bugclone/engine` image (ADR 0002, ADR 0010).
* **Durable execution**: a local executor over the metadata database by default, Temporal optional in
  the team profile (ADR 0003).
* **Sandboxes** are Docker containers on internal networks without egress; dependency egress for image
  builds needs a human approval bound to the AppSpec hash (ADR 0004).
* **Metadata**: SQLite in the local profile, PostgreSQL in the team profile (ADR 0005).
* **Synthetic data only** by default; raw uploads never reach logs, prompts or capsules (ADR 0006).
* **Oracle-only verdicts**: no verdict is ever taken from model output (ADR 0007).
* **Bug Capsule** format with an Ed25519 signature and offline replay (ADR 0008).
* **MCP** over stdio locally and Streamable HTTP for teams; humans approve, MCP never does (ADR 0009).
* **Windows reference host**: tools run as `python -m ...` because Application Control blocks unsigned
  launchers; Rust uses the gnu toolchain or the Rust container (ADR 0010, ADR 0011).
* **Versioning** of the API and the schemas is additive within a major version (ADR 0013).
* **Licence**: Apache 2.0 (ADR 0014).
* The Helm chart does not run sandboxes inside the cluster; the worker targets a dedicated runner host
  (DEC-010). Benchmarks are organised as versioned suites (DEC-014, awaiting maintainer confirmation).

</details>

## Contributing and security

Start with [CONTRIBUTING.md](CONTRIBUTING.md) and the [feature specs](specs). Report vulnerabilities
as described in [SECURITY.md](SECURITY.md). The normative requirements are in the
[Master technical specification](docs/specifications/technical-specification.md) (Russian).

## Licence

Apache License 2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE).
