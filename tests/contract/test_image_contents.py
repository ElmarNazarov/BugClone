# SPDX-License-Identifier: Apache-2.0
"""Contents of the product images and of the team overlay's Temporal services (NFR-26).

The image scans of 2026-12-24 (image-scan runs 51582288513 and 51585484931) left HIGH and CRITICAL
findings that an upstream release fixes:

* `browser-runner`: the npm CLI of the Playwright base image, whose bundled `tar` had 22 HIGH findings
  with a fixed version. The executor runs `node` only, so the runtime stage ships no package manager;
  production dependencies are installed in a separate stage.
* `worker`: the Go tools it bundles are pinned exactly (kubectl by URL and checksum, the Docker CLI
  image by index digest) so that a bump is a reviewed change.
* the team overlay: `temporalio/auto-setup` was discontinued after 1.29.7, whose Temporal binaries
  carry CRITICAL findings fixed in later releases. The overlay runs `temporalio/server` and does the
  schema and namespace setup with one-shot `temporalio/admin-tools` jobs of the same release.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BROWSER_RUNNER = REPO_ROOT / "infrastructure" / "runner-images" / "browser-runner" / "Dockerfile"
WORKER = REPO_ROOT / "infrastructure" / "docker" / "worker.Dockerfile"
COMPOSE_DIR = REPO_ROOT / "infrastructure" / "compose"

LoadYaml = Callable[[Path], Any]


def _stage(path: Path, name: str) -> str:
    """The instructions of one build stage, continuation lines joined."""
    text = path.read_text(encoding="utf-8").replace("\\\n", " ")
    for stage in re.split(r"^FROM\s+\S+\s+AS\s+", text, flags=re.MULTILINE)[1:]:
        if stage.split(None, 1)[0] == name:
            return stage
    raise AssertionError(f"stage {name!r} missing in {path.name}")


@pytest.mark.req("NFR-26")
def test_browser_runner_runtime_ships_no_package_manager() -> None:
    runtime = _stage(BROWSER_RUNNER, "runtime")
    for path in ("/usr/local/lib/node_modules/npm", "/usr/local/bin/npm", "/usr/local/bin/npx"):
        assert re.search(rf"rm -rf [^;&|]*{re.escape(path)}(\s|$)", runtime), f"{path} must be removed"
    assert "command -v npm || command -v npx" in runtime, "the build must fail when npm is still on PATH"
    assert not re.search(r"^RUN\s+npm\b", runtime, flags=re.MULTILINE), "the runtime stage must not run npm"
    assert "COPY --from=deps /opt/bugclone/browser-runner/node_modules" in runtime
    assert "npm install --omit=dev --ignore-scripts --no-package-lock" in _stage(BROWSER_RUNNER, "deps")
    entry = [line for line in runtime.splitlines() if line.startswith(("ENTRYPOINT", "CMD"))]
    assert entry and not [line for line in entry if "npm" in line or "npx" in line], entry


@pytest.mark.req("NFR-26", "TH-10")
def test_worker_go_tools_are_pinned_exactly() -> None:
    text = WORKER.read_text(encoding="utf-8")
    assert re.search(r"^ARG DOCKER_CLI_IMAGE=docker:\d+\.\d+\.\d+-cli@sha256:[0-9a-f]{64}$", text, re.MULTILINE)
    kubectl = re.search(
        r"^ADD --checksum=sha256:[0-9a-f]{64} --chmod=0755 \\\n\s+https://dl\.k8s\.io/release/v\d+\.\d+\.\d+/bin/linux/amd64/kubectl ",
        text,
        re.MULTILINE,
    )
    assert kubectl, "kubectl must be downloaded from an exact release with a checksum"

