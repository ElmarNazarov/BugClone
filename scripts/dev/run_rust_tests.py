"""Run the Rust engine test suite (``cargo test``) when the engine workspace is present.

Usage: ``uv run python scripts/dev/run_rust_tests.py [--root PATH] [-- extra cargo test args]``

* ``SKIP`` (exit 0) when ``packages/engine-rs/Cargo.toml`` does not exist yet.
* ``BLOCKED`` (exit 2) when Cargo is not installed; ``~/.cargo/bin`` is searched even when it is not
  on ``PATH`` (rustup default on Windows, see ADR 0011).
* Otherwise the exit status of ``cargo test``.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import devlib


def main(argv: list[str] | None = None) -> int:
    devlib.configure_stdout()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=devlib.repo_root())
    parser.add_argument("cargo_args", nargs="*", help="extra arguments passed to cargo test (after --)")
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    manifest = root / devlib.ENGINE_MANIFEST
    if not manifest.is_file():
        return devlib.report(
            devlib.Outcome(
                devlib.EXIT_OK, f"SKIP: {devlib.ENGINE_MANIFEST.as_posix()} not present; no Rust tests to run"
            )
        )
    cargo = devlib.find_cargo()
    if cargo is None:
        return devlib.report(
            devlib.Outcome(
                devlib.EXIT_BLOCKED,
                "BLOCKED: cargo not found on PATH or in ~/.cargo/bin. Install Rust with rustup "
                "(Windows: stable-x86_64-pc-windows-gnu, see docs/adr/0011-rust-gnu-toolchain-on-windows.md).",
            )
        )
    env = devlib.tool_env([devlib.cargo_home_bin()])
    code = devlib.run([cargo, "test", "--manifest-path", str(manifest), *args.cargo_args], cwd=root, env=env)
    if code == 0:
        print("OK: cargo test passed")
    else:
        print(f"FAILED: cargo test exited with {code}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
