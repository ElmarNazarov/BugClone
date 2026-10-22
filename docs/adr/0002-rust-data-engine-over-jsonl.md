# 0002. Rust data engine invoked as a process over JSONL

* **Status:** accepted
* **Date:** 2026-12-20
* **Decision level:** D1
* **Requirements:** FR-28, FR-29, FR-30, FR-32, NFR-09, NFR-11, BD-08

## Context

Constraint graphs, strongly connected components, row closure, delta-debugging reduction and seeded
synthesis are CPU- and memory-heavy (NFR-09 medium scale: up to 1M rows and 100 tables). NFR-11
requires the engine to be at least twice as fast as a Python baseline on large graph operations or a
documented reason. Native Python extensions are fragile on the reference Windows host, where
Application Control blocks unsigned DLLs (ADR 0010).

## Decision

Implement the engine in Rust (`packages/engine-rs`, crates `protocol`, `constraints`, `reducer`,
`synthesis`, binary `bugclone-engine`). Python talks to it **as a separate process** over a versioned
JSON Lines protocol on stdin/stdout (`packages/engine-bridge`, `bugclone_engine`). The bridge also
contains a pure-Python reference implementation used for the NFR-11 comparison and as a correctness
oracle in tests.

The binary is located through `BUGCLONE_ENGINE_BIN`, then `target/release/bugclone-engine(.exe)`,
then `PATH`. A missing binary is reported as `BLOCKED` with the remediation `just build-engine`.

## Alternatives considered

| Option | Why not chosen |
|---|---|
| PyO3 extension module | A native DLL loaded into the Python process; blocked by Application Control on the reference host and couples crashes to the API/worker process. |
| Pure Python only | Does not meet NFR-11 for large graphs. |
| gRPC service | Adds a long-running service and port without need; JSONL over pipes is simpler and sandbox-friendly. |

## Consequences

* Engine crashes are isolated and surface as typed errors in the bridge.
* The JSONL protocol is a public contract with its own version field and tests on both sides.
* Release builds need a Rust toolchain (ADR 0011); containers build the engine in a separate stage.

## Verification

`cargo test --manifest-path packages/engine-rs/Cargo.toml` (`just test-unit` via
`scripts/dev/run_rust_tests.py`), bridge tests with the reference implementation, NFR-11 benchmark.
