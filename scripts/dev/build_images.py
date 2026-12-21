# SPDX-License-Identifier: Apache-2.0
"""Build the BugClone container images.

Usage::

    uv run python scripts/dev/build_images.py [--only NAME ...] [--tag dev] [--dry-run] [--root PATH]

Images (build context = repository root unless noted; per-Dockerfile ``*.dockerignore`` files apply):

==============  ======================================================  ===================================
name            Dockerfile                                              tag
==============  ======================================================  ===================================
engine          packages/engine-rs/Dockerfile (context: engine-rs)      bugclone/engine:<tag>
runner          infrastructure/runner-images/runner/Dockerfile          bugclone/runner:<tag>
browser-runner  infrastructure/runner-images/browser-runner/Dockerfile  bugclone/browser-runner:<tag>
                (target ``runtime``)
api             infrastructure/docker/api.Dockerfile                    bugclone/api:<tag>
worker          infrastructure/docker/worker.Dockerfile                 bugclone/worker:<tag>
web             infrastructure/docker/web.Dockerfile                    bugclone/web:<tag>
mcp             infrastructure/docker/mcp.Dockerfile                    bugclone/mcp:<tag>
media-tools     infrastructure/docker/media-tools.Dockerfile            bugclone/media-tools:<tag>
fault-proxy     infrastructure/runner-images/fault-proxy/Dockerfile     bugclone/fault-proxy:<tag>
==============  ======================================================  ===================================

The stack images (runner .. mcp) are always listed: a Dockerfile that does not exist yet is skipped
with a ``SKIP`` note (its owner has not delivered it). ``engine``, ``media-tools`` and
``fault-proxy`` are optional images: they are built when their Dockerfile exists and otherwise
reported with a ``NOTE``. The engine image runs the Rust engine on hosts without a native build
(``BUGCLONE_ENGINE_IMAGE``); the media-tools image runs ffmpeg/tesseract where they are not
installed (``BUGCLONE_MEDIA_IMAGE``); the fault-proxy image is the FP-14 proxy the runner places in
a sandbox network for an approved fault profile (``BUGCLONE_FAULT_PROXY_IMAGE``).
The script never pushes images.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import devlib


@dataclass(frozen=True)
class ImageSpec:
    name: str
    dockerfile: str
    repository: str
    context: str = "."
    target: str | None = None
    optional: bool = False


IMAGES: tuple[ImageSpec, ...] = (
    ImageSpec(
        "engine", "packages/engine-rs/Dockerfile", "bugclone/engine", context="packages/engine-rs", optional=True
    ),
    ImageSpec("runner", "infrastructure/runner-images/runner/Dockerfile", "bugclone/runner"),
    ImageSpec(
        "browser-runner",
        "infrastructure/runner-images/browser-runner/Dockerfile",
        "bugclone/browser-runner",
        target="runtime",
    ),
    ImageSpec("api", "infrastructure/docker/api.Dockerfile", "bugclone/api"),
    ImageSpec("worker", "infrastructure/docker/worker.Dockerfile", "bugclone/worker"),
    ImageSpec("web", "infrastructure/docker/web.Dockerfile", "bugclone/web"),
    ImageSpec("mcp", "infrastructure/docker/mcp.Dockerfile", "bugclone/mcp"),
    ImageSpec("media-tools", "infrastructure/docker/media-tools.Dockerfile", "bugclone/media-tools", optional=True),
    ImageSpec(
        "fault-proxy", "infrastructure/runner-images/fault-proxy/Dockerfile", "bugclone/fault-proxy", optional=True
    ),
)

_TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")


def build_command(docker: str, spec: ImageSpec, root: Path, tag: str) -> list[str]:
    argv = [
        docker,
        "build",
        "--file",
        str(root / spec.dockerfile),
        "--tag",
        f"{spec.repository}:{tag}",
        "--label",
        "org.opencontainers.image.source=bugclone",
    ]
    if spec.target:
        argv += ["--target", spec.target]
    argv.append(str(root / spec.context) if spec.context != "." else str(root))
    return argv


def main(argv: list[str] | None = None) -> int:
    devlib.configure_stdout()
    parser = argparse.ArgumentParser(description="Build BugClone container images (never pushes).")
    parser.add_argument("--root", type=Path, default=devlib.repo_root())
    parser.add_argument("--only", action="append", choices=[i.name for i in IMAGES], help="build only these images")
    parser.add_argument("--tag", default="dev", help="image tag (default: dev); 'latest' is refused")
    parser.add_argument("--dry-run", action="store_true", help="print the docker commands without running them")
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    if args.tag == "latest" or not _TAG_RE.match(args.tag):
        print("ERROR: --tag must be a valid, explicit tag other than 'latest'", file=sys.stderr)
        return devlib.EXIT_FAILED
    selected = [i for i in IMAGES if not args.only or i.name in args.only]
    docker = devlib.find_tool("docker")
    if docker is None and not args.dry_run:
        return devlib.report(
            devlib.Outcome(
                devlib.EXIT_BLOCKED, "BLOCKED: docker CLI not found; install Docker Desktop or Docker Engine."
            )
        )
    docker_cmd = docker or "docker"
    built: list[str] = []
    skipped: list[str] = []
    notes: list[str] = []
    failed: list[str] = []
    for spec in selected:
        if not (root / spec.dockerfile).is_file():
            if spec.optional:
                notes.append(f"optional image {spec.name} not built ({spec.dockerfile} not present)")
            else:
                skipped.append(f"{spec.name} ({spec.dockerfile} not present)")
            continue
        argv_ = build_command(docker_cmd, spec, root, args.tag)
        if args.dry_run:
            print("DRY-RUN $ " + " ".join(argv_))
            built.append(f"{spec.repository}:{args.tag}")
            continue
        code = devlib.run(argv_, cwd=root)
        if code == 0:
            built.append(f"{spec.repository}:{args.tag}")
        else:
            failed.append(f"{spec.name} (exit {code})")
    verb = "would build" if args.dry_run else "built"
    print(f"{verb}: {', '.join(built) if built else 'nothing'}")
    for note in skipped:
        print(f"SKIP: {note}")
    for note in notes:
        print(f"NOTE: {note}")
    if failed:
        print(f"FAILED: {', '.join(failed)}", file=sys.stderr)
        return devlib.EXIT_FAILED
    if not built:
        print("NOTE: no Dockerfile present for the selected images")
    return devlib.EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
