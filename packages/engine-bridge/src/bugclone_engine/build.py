# SPDX-License-Identifier: Apache-2.0
"""Build the Rust engine: ``python -m bugclone_engine.build [--mode auto|native|docker] [--debug]``.

* ``native``: ``cargo build --release --locked`` for ``packages/engine-rs`` and a ``--version``
  probe of the produced binary.
* ``docker``: ``docker build`` of ``packages/engine-rs/Dockerfile`` (tag ``bugclone/engine:dev``);
  the client uses it when ``BUGCLONE_ENGINE_IMAGE`` is set.
* ``auto`` (default): native when ``cargo`` exists and the binary can be executed, otherwise
  Docker. Hosts whose application-control policy blocks freshly compiled executables (Windows
  Smart App Control) end up on the Docker path; security settings are never changed.

Exit codes: 0 built, 1 build failed, 2 BLOCKED (no usable toolchain).
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from bugclone_engine.client import BINARY_NAME, ENV_ENGINE_BIN, ENV_ENGINE_IMAGE

DEFAULT_IMAGE = "bugclone/engine:dev"
_WIN_APP_CONTROL_BLOCKED = 4551


def engine_dir() -> Path:
    """``packages/engine-rs`` of the repository containing this module or the working directory."""
    for start in (Path(__file__).resolve().parent, Path.cwd().resolve()):
        for d in (start, *start.parents):
            candidate = d / "packages" / "engine-rs"
            if (candidate / "Cargo.toml").is_file():
                return candidate
    raise FileNotFoundError("packages/engine-rs/Cargo.toml not found above this module or the working directory")


def _report(status: str, **fields: Any) -> dict[str, Any]:
    out = {"status": status, **fields}
    sys.stdout.write(json.dumps(out, indent=2) + "\n")
    return out


def probe(binary: Path) -> tuple[bool, str]:
    """Run ``binary --version``; ``(ok, version or reason)``."""
    try:
        proc = subprocess.run([str(binary), "--version"], capture_output=True, timeout=30, check=False)
    except OSError as exc:
        if getattr(exc, "winerror", None) == _WIN_APP_CONTROL_BLOCKED:
            return False, "blocked by Windows Application Control (Smart App Control)"
        return False, f"cannot execute the binary (errno {exc.errno})"
    except subprocess.TimeoutExpired:
        return False, "the binary did not answer --version within 30 s"
    if proc.returncode != 0:
        return False, f"--version exited with status {proc.returncode}"
    return True, proc.stdout.decode("utf-8", errors="replace").strip()


def build_native(root: Path, release: bool) -> tuple[int, Path | None, str]:
    cargo = shutil.which("cargo")
    if cargo is None:
        return 2, None, "cargo is not installed (https://rustup.rs)"
    argv = [cargo, "build", "--locked", "--manifest-path", str(root / "Cargo.toml"), "-p", "bugclone-engine"]
    if release:
        argv.append("--release")
    proc = subprocess.run(argv, check=False)
    if proc.returncode != 0:
        return 1, None, f"cargo build exited with status {proc.returncode}"
    binary = root / "target" / ("release" if release else "debug") / BINARY_NAME
    ok, detail = probe(binary)
    return (0, binary, detail) if ok else (2, binary, detail)


def build_docker(root: Path, image: str) -> tuple[int, str]:
    docker = shutil.which("docker")
    if docker is None:
        return 2, "docker CLI is not installed"
    proc = subprocess.run([docker, "build", "--tag", image, str(root)], check=False)
    if proc.returncode != 0:
        return 1, f"docker build exited with status {proc.returncode}"
    check = subprocess.run(
        [docker, "run", "--rm", "--network", "none", image, "--version"], capture_output=True, check=False
    )
    if check.returncode != 0:
        return 1, "the built image does not run"
    return 0, check.stdout.decode("utf-8", errors="replace").strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the BugClone Rust engine")
    parser.add_argument("--mode", choices=["auto", "native", "docker"], default="auto")
    parser.add_argument("--debug", action="store_true", help="native debug build instead of release")
    parser.add_argument("--image", default=DEFAULT_IMAGE, help="tag for the Docker image")
    args = parser.parse_args(argv)
    try:
        root = engine_dir()
    except FileNotFoundError as exc:
        _report("BLOCKED", reason=str(exc))
        return 2
    native_reason = None
    if args.mode in ("auto", "native"):
        code, binary, detail = build_native(root, release=not args.debug)
        if code == 0:
            _report(
                "OK", mode="native", binary=str(binary), version=detail, hint=f"optional: {ENV_ENGINE_BIN}={binary}"
            )
            return 0
        native_reason = detail
        if args.mode == "native":
            _report("FAILED" if code == 1 else "BLOCKED", mode="native", reason=detail, remediation="use --mode docker")
            return code
    code, detail = build_docker(root, args.image)
    if code == 0:
        _report("OK", mode="docker", image=args.image, version=detail, next=f"set {ENV_ENGINE_IMAGE}={args.image}")
        return 0
    _report(
        "FAILED" if code == 1 else "BLOCKED",
        mode="docker",
        reason=detail,
        native_reason=native_reason,
        remediation="install the Rust toolchain (rustup) or Docker, then run `just build-engine`",
    )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
