# 0010. Dependency pins for hosts with Windows Application Control

* **Status:** accepted
* **Date:** 2026-12-20
* **Decision level:** D1
* **Requirements:** NFR-26, T-30, FR-48

## Context

The reference development host runs Windows 11 with Windows Application Control (WDAC/Smart App
Control). It refuses to load unsigned native binaries that are not on its allow list. Observed:

| Component | Symptom |
|---|---|
| `hypothesis>=6.156` (`_native` extension) | `DLL load failed … Application Control policy` |
| mypy mypyc-compiled wheels | import blocked |
| SQLAlchemy 2.1 Cython extensions | import blocked |
| `temporalio` (Rust bridge) | import blocked |
| `psycopg[binary]` | import blocked |
| uv-generated console-script launchers such as `pytest.exe` | process creation refused (os error 4551) |

Working: cryptography, Pillow, asyncpg, orjson, numpy, pydantic, pymongo, redis, aiokafka, mcp,
boto3, pypdf, uvicorn[standard], pyjwt[crypto]; Next.js, vitest, esbuild, lightningcss.

## Decision

* Pin `hypothesis>=6.120,<6.156` and `sqlalchemy>=2.0.36,<2.1`.
* Build mypy from source: `[tool.uv] no-binary-package = ["mypy"]`.
* Use `asyncpg` on the host; `psycopg` only inside Linux images.
* Import `temporalio` lazily, only in the Temporal worker entry point, which runs in Linux containers
  (ADR 0003).
* Run tests as **`uv run python -m pytest`** (module invocation through the signed Python
  interpreter) instead of the `pytest.exe` launcher. The CLI entry point `bugclone-export-schemas` is
  unaffected on the reference host; scripts in `scripts/` invoke modules with `sys.executable -m`.
* When a new dependency fails with the Application Control message, prefer a pure-Python version or
  `no-binary-package`, and record it here.

## Alternatives considered

| Option | Why not chosen |
|---|---|
| Ask contributors to disable Application Control | Weakens a security control the project does not own. |
| Develop only in WSL2 | Windows support is a product requirement (T-30); native Windows CLI must keep working. |

## Consequences

* The root `justfile` should use `uv run python -m pytest` (requested from the integrator).
* CI runs on Linux and is unaffected, but the pins keep lockfiles identical across platforms.
* Pins are revisited when upstream ships signed binaries or the policy changes.

## Verification

`uv sync --all-packages` and `uv run python -m pytest packages/domain -q` on the reference host;
`docs/troubleshooting.md` documents the symptoms.
