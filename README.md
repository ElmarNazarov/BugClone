# BugClone

BugClone turns a bug report (screenshots, logs, traces, a description and an authorized source
revision) into a **verified, minimal, replayable Bug Capsule**: an isolated environment, a synthetic
dataset, an executable test and an oracle that proves the same failure happens again. It can also
check whether a proposed fix really removes a reproduced failure, and discover unknown defects in an
application you own under explicit invariants and budgets.

BugClone never claims a reproduction because a model says so. Verdicts come only from a deterministic
oracle that runs in fresh sandboxes with a negative control.

The normative requirements are the Master technical specification
([docs/specifications/technical-specification.md](docs/specifications/technical-specification.md),
Russian). The full documentation starts at [docs/index.md](docs/index.md); a Russian quick start is in
[docs/ru/quickstart.md](docs/ru/quickstart.md).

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

## Decisions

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

## Status

The product is implemented across all stages of the specification. What was measured, scanned and
reviewed is in [docs/evidence](docs/evidence/README.md) with raw numbers, and the work journal (Russian)
is [docs/progress-log.md](docs/progress-log.md). Items that the specification reserves for a
maintainer are prepared but not claimed: the approval of the Master revision (`approved: false`),
acceptance of the benchmark and review evidence, and an independent human review. Profiles that need
host tools absent on the reference host (Android SDK, Xcode, MSVC, Kubernetes, gVisor) return a typed
`BLOCKED` or unsupported result with remediation instead of a simulated success.

## Licence

Apache License 2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE).
