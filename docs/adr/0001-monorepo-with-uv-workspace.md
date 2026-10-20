# 0001. Monorepo with a uv workspace and a pnpm workspace

* **Status:** accepted
* **Date:** 2026-12-20
* **Decision level:** D1
* **Requirements:** SDD-04, NFR-21, NFR-26, FR-48

## Context

BugClone consists of a Python control plane and workers, a Rust data engine, TypeScript clients, a
Next.js UI, a browser extension, demos, benchmarks and infrastructure. Contracts (`packages/domain`)
are shared by almost every component and must never drift (SDD-04). Releases must be reproducible
from lockfiles (NFR-26).

## Decision

Use one Git repository with:

* a **uv workspace** declared in the root `pyproject.toml`; every Python component is a hatchling
  package with `src/` layout (`packages/*`, `apps/*`, `workers/*`, `adapters/*`, `mcp/server`,
  `benchmarks/runner`), depending on siblings through `[tool.uv.sources] … { workspace = true }`;
* a **pnpm workspace** (`pnpm-workspace.yaml`) for `apps/web`, `apps/capture-extension`,
  `packages/sdk-typescript` and `packages/browser-runner`;
* a standalone **Cargo workspace** in `packages/engine-rs`;
* a root `justfile` as the single entry point for developer commands, delegating multi-step logic to
  cross-platform Python scripts in `scripts/dev` and `scripts/spec`.

One folder has one owner; root files are owned by the integrator.

## Alternatives considered

| Option | Why not chosen |
|---|---|
| Polyrepo per component | Contract changes would need coordinated releases across repositories; drift checks become cross-repo. |
| Poetry or pip-tools | Slower resolution, no first-class workspace support for many packages. |
| Bazel/Pants | Heavy for contributors; poor Windows ergonomics. |

## Consequences

* One `uv sync --all-packages` installs every Python component; `uv.lock` pins the graph.
* Contract changes and their consumers land in one pull request, guarded by `just spec-contract-check`.
* Each package keeps its own README with public API, limitations and contract gaps.
* The JavaScript lockfile (`pnpm-lock.yaml`) and `uv.lock` are produced by the integrator.

## Verification

`just check` (lint, type check, spec check, contract drift) and CI job `python` in
`.github/workflows/ci.yml`.
