# SPDX-License-Identifier: Apache-2.0
"""Build the Rust data engine in release mode and report the binary location.

Usage: ``uv run python scripts/dev/build_engine.py [--root PATH] [--debug]``

The binary path is derived from ``cargo metadata`` (honours ``CARGO_TARGET_DIR`` and workspace
settings). Point ``BUGCLONE_ENGINE_BIN`` at it, or rely on the default search of
``target/release/bugclone-engine(.exe)`` (implementation guide §4).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import devlib


def target_directory(cargo: str, manifest: Path, root: Path, env: dict[str, str]) -> Path:
    out = devlib.capture(
        [cargo, "metadata", "--format-version", "1", "--no-deps", "--manifest-path", str(manifest)],
        cwd=root,
        env=env,
    )
    return Path(json.loads(out)["target_directory"])


def main(argv: list[str] | None = None) -> int:
    devlib.configure_stdout()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=devlib.repo_root())
    parser.add_argument("--debug", action="store_true", help="build the debug profile instead of release")
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    manifest = root / devlib.ENGINE_MANIFEST
    if not manifest.is_file():
        return devlib.report(
            devlib.Outcome(
                devlib.EXIT_FAILED,
                f"ERROR: {devlib.ENGINE_MANIFEST.as_posix()} not found; the engine sources are not in this checkout.",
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
    profile_args = [] if args.debug else ["--release"]
    code = devlib.run([cargo, "build", *profile_args, "--manifest-path", str(manifest)], cwd=root, env=env)
    if code != 0:
        print(f"FAILED: cargo build exited with {code}", file=sys.stderr)
        return code
    try:
        target = target_directory(cargo, manifest, root, env)
    except (RuntimeError, ValueError, KeyError) as exc:
        print(f"ERROR: build succeeded but cargo metadata failed: {exc}", file=sys.stderr)
        return devlib.EXIT_FAILED
    suffix = ".exe" if os.name == "nt" else ""
    binary = target / ("debug" if args.debug else "release") / f"{devlib.ENGINE_BINARY}{suffix}"
    if not binary.is_file():
        print(f"ERROR: build finished but {binary} does not exist (is the bin target named {devlib.ENGINE_BINARY}?)")
        return devlib.EXIT_FAILED
    print(f"OK: engine built at {binary}")
    print(f"    set BUGCLONE_ENGINE_BIN={binary} if it is not found automatically")
    return devlib.EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
