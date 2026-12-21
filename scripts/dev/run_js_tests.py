# SPDX-License-Identifier: Apache-2.0
"""Run the JavaScript/TypeScript workspace tests (``pnpm -r --if-present run test``).

Usage: ``uv run python scripts/dev/run_js_tests.py [--root PATH]``

* ``SKIP`` (exit 0) when none of the ``pnpm-workspace.yaml`` packages exists yet.
* ``BLOCKED`` (exit 2) when pnpm is missing or dependencies are not installed (``pnpm install``).
* Otherwise the exit status of pnpm.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import devlib
import yaml


def workspace_packages(root: Path) -> list[Path]:
    """Directories listed in ``pnpm-workspace.yaml`` that contain a ``package.json``."""
    config = root / "pnpm-workspace.yaml"
    if not config.is_file():
        return []
    data = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
    found: list[Path] = []
    for pattern in data.get("packages") or []:
        if not isinstance(pattern, str) or pattern.startswith("!"):
            continue
        for candidate in sorted(root.glob(pattern)):
            if (candidate / "package.json").is_file() and candidate not in found:
                found.append(candidate)
    return found


def main(argv: list[str] | None = None) -> int:
    devlib.configure_stdout()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=devlib.repo_root())
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    packages = workspace_packages(root)
    if not packages:
        return devlib.report(
            devlib.Outcome(devlib.EXIT_OK, "SKIP: no pnpm workspace packages present; no JS tests to run")
        )
    pnpm = devlib.find_tool("pnpm")
    if pnpm is None:
        return devlib.report(
            devlib.Outcome(
                devlib.EXIT_BLOCKED,
                "BLOCKED: pnpm not found. Install Node.js >= 22 and run `corepack enable` (packageManager pnpm@10).",
            )
        )
    if not (root / "node_modules").is_dir():
        return devlib.report(
            devlib.Outcome(
                devlib.EXIT_BLOCKED, "BLOCKED: JavaScript dependencies are not installed; run `pnpm install`."
            )
        )
    names = ", ".join(p.relative_to(root).as_posix() for p in packages)
    print(f"pnpm workspace packages: {names}")
    code = devlib.run([pnpm, "-r", "--if-present", "run", "test"], cwd=root)
    if code == 0:
        print("OK: pnpm tests passed")
    else:
        print(f"FAILED: pnpm exited with {code}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
