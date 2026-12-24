# Architecture decision records

ADRs record decisions with lasting architectural impact (Master §20.7). Follow the structure of the
existing ADRs (status, date, decision level, requirements, deciders; then Context, Decision,
Alternatives considered, Consequences and Verification); number sequentially; never rewrite an
accepted ADR — supersede it with a new one.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-monorepo-with-uv-workspace.md) | Monorepo with a uv workspace and a pnpm workspace | accepted |
| [0002](0002-rust-data-engine-over-jsonl.md) | Rust data engine invoked as a process over JSONL | accepted |
| [0003](0003-local-durable-executor-with-optional-temporal.md) | Local durable executor by default, Temporal optional | accepted |
| [0004](0004-docker-internal-network-sandbox.md) | Docker sandbox on an internal network; Docker socket only in the trusted worker | accepted |
| [0005](0005-sqlite-lite-postgresql-team.md) | SQLite for lite mode, PostgreSQL for team mode | accepted |
| [0006](0006-synthetic-only-data-by-default.md) | Synthetic-only data by default | accepted |
| [0007](0007-oracle-only-verdicts.md) | Verdicts come only from the deterministic oracle and verification gate | accepted |
| [0008](0008-bug-capsule-format.md) | Bug Capsule format (`.bcz`) | accepted |
| [0009](0009-mcp-transports.md) | MCP over stdio and Streamable HTTP with REST-equivalent authorization | accepted |
| [0010](0010-windows-application-control-pins.md) | Dependency pins for hosts with Windows Application Control | accepted |
| [0011](0011-rust-gnu-toolchain-on-windows.md) | Rust `x86_64-pc-windows-gnu` toolchain on Windows hosts | accepted |
| [0012](0012-spec-kit-compatible-sdd-tooling.md) | Spec Kit-compatible SDD artifacts with in-repo guard scripts | accepted |
| [0013](0013-api-and-schema-versioning.md) | Public API and schema versioning | accepted |
| [0014](0014-apache-2-licensing.md) | Apache-2.0 licensing and dependency licence policy | accepted |
| [0015](0015-kubernetes-sandbox-worker.md) | Kubernetes sandbox mode for the Helm worker | proposed |
