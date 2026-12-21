# SPDX-License-Identifier: Apache-2.0
"""Offline-first image builds that fail fast (Master §7.2, FR-19).

An image build runs with ``--network none`` until a human approves ``ENABLE_DEPENDENCY_EGRESS``. In that
offline attempt package managers do not see a network error at once: npm and pip retry DNS lookups and
connections with back-off, and the demo-api ``npm ci`` took about ten minutes to fail (measured on this
host: 597 s) before the approval could even be requested.

Docker passes its predefined proxy build arguments (``HTTP_PROXY``, ``HTTPS_PROXY``, ``ALL_PROXY`` and the
lower-case forms) to every ``RUN`` step without an ``ARG`` declaration in the Dockerfile. For an offline
build they point at the discard port of the build container's own loopback (nothing listens there, and
the namespace has no other interface), so every download is refused at once and the build fails in
about a minute (measured: 71 s for the same ``npm ci``). Predefined proxy arguments are not part of the
build cache key or the image history, and builds with network access are left unchanged.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from bugclone_runner.docker_cli import DockerCLI

FAIL_FAST_PROXY = "http://127.0.0.1:9"
PROXY_BUILD_ARGS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def is_offline_build(args: Sequence[str]) -> bool:
    """``docker build ... --network none ...`` (also ``--network=none``)."""
    if not args or args[0] != "build":
        return False
    items = list(args)
    for index, item in enumerate(items):
        if item == "--network" and index + 1 < len(items) and items[index + 1] == "none":
            return True
        if item == "--network=none":
            return True
    return False


def fail_fast_args(args: Sequence[str]) -> list[str]:
    """``args`` with the fail-fast proxy build arguments for an offline build (others unchanged)."""
    items = list(args)
    if not is_offline_build(items):
        return items
    present = {items[i + 1].split("=", 1)[0] for i, a in enumerate(items[:-1]) if a == "--build-arg"}
    extra: list[str] = []
    for name in PROXY_BUILD_ARGS:
        if name not in present:
            extra += ["--build-arg", f"{name}={FAIL_FAST_PROXY}"]
    return [items[0], *extra, *items[1:]]


class FailFastOfflineDocker(DockerCLI):
    """The runner's ``docker`` CLI with fail-fast offline image builds (see the module docstring)."""

    async def run(self, args: Sequence[str], **kwargs: Any) -> Any:
        return await super().run(fail_fast_args(args), **kwargs)
