# SPDX-License-Identifier: Apache-2.0
"""Run the Rust engine test suite (``cargo test``) when the engine workspace is present.

Usage: ``uv run python scripts/dev/run_rust_tests.py [--root PATH] [-- extra cargo test args]``

* ``SKIP`` (exit 0) when ``packages/engine-rs/Cargo.toml`` does not exist yet.
* ``BLOCKED`` (exit 2) when Cargo is not installed; ``~/.cargo/bin`` is searched even when it is not
  on ``PATH`` (rustup default on Windows, see ADR 0011).
* Otherwise the exit status of ``cargo test``.

``--mode auto`` (default) runs ``cargo test`` natively and, when Windows Application Control blocks the
locally built build scripts or test binaries (os error 4551, ADR 0010/0011), runs the suite again in a
pinned Rust container. ``--mode docker`` goes straight to the container. The container keeps its
``target`` directory and Cargo registry in named volumes, so nothing Linux-specific lands in the checkout.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

import devlib

RUST_IMAGE = "rust:1.92-slim-trixie"
APP_CONTROL_MARKERS = ("os error 4551", "Application Control policy")
#: The gnu toolchain without its binutils (``dlltool``) cannot link ``windows-sys``: also a host gap.
TOOLCHAIN_MARKERS = ("error calling dlltool",)


def run_native(cargo: str, manifest: Path, root: Path, cargo_args: list[str]) -> tuple[int, bool]:
    """Run ``cargo test`` natively; return (exit code, blocked by Application Control)."""
    env = devlib.tool_env([devlib.cargo_home_bin()])
    argv = [cargo, "test", "--manifest-path", str(manifest), *cargo_args]
    print("$ " + " ".join(argv), flush=True)
    try:
        completed = subprocess.run(
            argv, cwd=root, env=env, check=False, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        )
    except OSError as exc:
        print(f"ERROR: cannot start cargo: {exc.strerror or exc}", file=sys.stderr)
        return 127, False
    output = completed.stdout.decode("utf-8", errors="replace")
    sys.stdout.write(output)
    markers = APP_CONTROL_MARKERS + TOOLCHAIN_MARKERS
    blocked = completed.returncode != 0 and any(marker in output for marker in markers)
    return completed.returncode, blocked


RUSTUP_HINT = (
    "Install Rust with rustup (Windows: stable-x86_64-pc-windows-gnu, "
    "see docs/adr/0011-rust-gnu-toolchain-on-windows.md)"
)


def run_docker(root: Path, cargo_args: list[str], *, cargo_missing: bool = False) -> int:
    docker = shutil.which("docker")
    if docker is None:
        if cargo_missing:
            message = (
                "BLOCKED: cargo not found on PATH or in ~/.cargo/bin, and the docker CLI is not available for the "
                f"container fallback. {RUSTUP_HINT}, or install Docker."
            )
        else:
            message = "BLOCKED: docker CLI not found; cannot run cargo test in a container."
        return devlib.report(devlib.Outcome(devlib.EXIT_BLOCKED, message))
    engine_dir = (root / devlib.ENGINE_MANIFEST).parent
    argv = [
        docker,
        "run",
        "--rm",
        "--volume",
        f"{engine_dir}:/src",
        "--volume",
        "bugclone-cargo-registry:/usr/local/cargo/registry",
        "--volume",
        "bugclone-engine-target:/src/target",
        "--workdir",
        "/src",
        RUST_IMAGE,
        "cargo",
        "test",
        "--workspace",
        "--locked",
        *cargo_args,
    ]
    return devlib.run(argv, cwd=root)


def main(argv: list[str] | None = None) -> int:
    devlib.configure_stdout()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=devlib.repo_root())
    parser.add_argument("--mode", choices=["auto", "native", "docker"], default="auto")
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
    if args.mode == "docker":
        code = run_docker(root, args.cargo_args)
    else:
        cargo = devlib.find_cargo()
        if cargo is None and args.mode == "native":
            return devlib.report(
                devlib.Outcome(
                    devlib.EXIT_BLOCKED,
                    f"BLOCKED: cargo not found on PATH or in ~/.cargo/bin. {RUSTUP_HINT}.",
                )
            )
        if cargo is None:
            print("cargo not found; running the Rust tests in a container", flush=True)
            code = run_docker(root, args.cargo_args, cargo_missing=True)
        else:
            code, blocked = run_native(cargo, manifest, root, args.cargo_args)
            if blocked and args.mode == "auto":
                print(
                    "Application Control or an incomplete host toolchain blocked the native build; "
                    "running cargo test in a container",
                    flush=True,
                )
                code = run_docker(root, args.cargo_args)
    if code == 0:
        print("OK: cargo test passed")
    else:
        print(f"FAILED: cargo test exited with {code}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
