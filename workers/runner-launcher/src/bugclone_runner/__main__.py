# SPDX-License-Identifier: Apache-2.0
"""``python -m bugclone_runner`` - operator helpers.

* ``images build [--image runner|fault-proxy] [--tag T] [--repo-root P] [--no-cache] [--dry-run]`` - build
  ``bugclone/runner:dev`` (default) or the FP-14 sandbox fault proxy ``bugclone/fault-proxy:dev``
* ``preflight [--backend docker|kubernetes]`` - capability report as JSON (exit 1 if any BLOCKED
  component is required for the local trusted profile)
* ``reap [--executor-id ID] [--home P]`` - clean expired sandboxes owned by an executor
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from bugclone_domain.enums import SupportLevel
from bugclone_runner.images import (
    SANDBOX_IMAGES,
    RepoRootNotFoundError,
    build_fault_proxy_image,
    build_runner_image,
    find_repo_root,
    image_build_argv,
)
from bugclone_runner.settings import default_home

_REQUIRED_LOCAL = {"docker-cli", "docker-engine", "docker-compose", "runner-image"}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m bugclone_runner", description="BugClone runner launcher tools")
    sub = parser.add_subparsers(dest="command", required=True)

    images = sub.add_parser("images", help="runner image helpers")
    images_sub = images.add_subparsers(dest="images_command", required=True)
    build = images_sub.add_parser("build", help="build a sandbox image (runner by default)")
    build.add_argument("--image", choices=sorted(SANDBOX_IMAGES), default="runner")
    build.add_argument("--tag", default=None, help="image tag (default: the image's :dev tag)")
    build.add_argument("--repo-root", type=Path, default=None)
    build.add_argument("--no-cache", action="store_true")
    build.add_argument("--dry-run", action="store_true", help="print the docker argv without running it")
    build.add_argument("--timeout", type=float, default=1800.0)

    pre = sub.add_parser("preflight", help="report backend capabilities as JSON")
    pre.add_argument("--backend", choices=["docker", "kubernetes"], default="docker")
    pre.add_argument("--home", type=Path, default=None)

    reap = sub.add_parser("reap", help="clean up expired sandboxes of one executor")
    reap.add_argument("--executor-id", default="local-docker")
    reap.add_argument("--home", type=Path, default=None)
    return parser


def _images_build(args: argparse.Namespace) -> int:
    try:
        root = find_repo_root(args.repo_root)
    except RepoRootNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    tag = args.tag or SANDBOX_IMAGES[args.image][1]
    if args.dry_run:
        print(json.dumps(image_build_argv(root, args.image, tag=tag, no_cache=args.no_cache)))
        return 0
    build = build_fault_proxy_image if args.image == "fault-proxy" else build_runner_image
    result = asyncio.run(build(root, tag=tag, no_cache=args.no_cache, timeout_s=args.timeout))
    if result.returncode == 127:
        print("docker CLI not found on PATH", file=sys.stderr)
        return 2
    sys.stderr.write(result.err_text(64 * 1024))
    if not result.ok:
        failed = f"{args.image} image build failed (exit {result.returncode}, timed_out={result.timed_out})"
        print(failed, file=sys.stderr)
        return 1
    print(tag)
    return 0


def _preflight(args: argparse.Namespace) -> int:
    home = args.home or default_home()
    if args.backend == "docker":
        from bugclone_runner.docker_runner import DockerRunner

        reports = asyncio.run(DockerRunner(home=home).preflight())
        required = _REQUIRED_LOCAL
    else:
        from bugclone_runner.kubernetes import KubernetesRunner

        reports = asyncio.run(KubernetesRunner(home=home).preflight())
        required = {r.component for r in reports}
    print(json.dumps([r.model_dump(mode="json") for r in reports], indent=2))
    blocked = [r for r in reports if r.level is SupportLevel.BLOCKED and r.component in required]
    return 1 if blocked else 0


def _reap(args: argparse.Namespace) -> int:
    from bugclone_runner.docker_runner import DockerRunner

    runner = DockerRunner(home=args.home or default_home(), executor_id=args.executor_id)
    receipts = asyncio.run(runner.reap_expired())
    print(json.dumps([r.model_dump(mode="json") for r in receipts], indent=2))
    return 0 if all(r.cleaned for r in receipts) else 1


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "images":
        return _images_build(args)
    if args.command == "preflight":
        return _preflight(args)
    return _reap(args)


if __name__ == "__main__":
    raise SystemExit(main())
