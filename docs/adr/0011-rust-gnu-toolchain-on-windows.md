# 0011. Rust `x86_64-pc-windows-gnu` toolchain on Windows hosts

* **Status:** accepted
* **Date:** 2026-12-20
* **Decision level:** D1
* **Requirements:** NFR-11, FR-48, T-30

## Context

The data engine is written in Rust (ADR 0002). The reference Windows host has no Microsoft C++ Build
Tools (MSVC), which the default `x86_64-pc-windows-msvc` target requires for linking.

## Decision

* On Windows, contributors use `stable-x86_64-pc-windows-gnu` (MinGW-w64 linker shipped with the
  toolchain). Linux and macOS use their default stable targets.
* `cargo` lives in `~/.cargo/bin`; `scripts/dev/run_rust_tests.py` and `scripts/dev/build_engine.py`
  prepend it to `PATH` when it is missing and report `BLOCKED` with remediation when Cargo is absent.
* Release binaries for Linux are built inside the `rust` container stage of the worker image; Windows
  release binaries use the GNU target as well.
* The engine has no C dependencies, so the GNU and MSVC targets are functionally equivalent.

## Alternatives considered

| Option | Why not chosen |
|---|---|
| Require MSVC Build Tools | Large licence-bound install; not available on the reference host. |
| Cross-compile Windows binaries from Linux only | Contributors still need local builds for tests. |

## Consequences

Crates with C build scripts that need MSVC must be avoided or vendored with pure-Rust alternatives.

## Verification

`just build-engine` and `just test-unit` (Rust part) on the reference host; CI builds on Linux.
