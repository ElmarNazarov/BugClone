# SPDX-License-Identifier: Apache-2.0
"""Contents of the Web UI image (NFR-30, NFR-26).

The image scan of 2026-12-24 (image-scan run 51582288513) found two things in `bugclone/web` that the
server never uses:

* `sharp` with its prebuilt libvips (`@img/sharp-libvips-linux-x64`, LGPL-3.0-or-later), traced into the
  Next.js standalone output as an optional dependency of `next`. The UI imports no `next/image`, so
  image optimisation is switched off and the build removes the packages: the shipped image then carries
  no LGPL code from this source (NFR-30, licence audit finding `weak-copyleft-review`).
* the npm CLI of the Node.js base image, whose bundled `tar` had HIGH findings with a fixed version
  (NFR-26). The runtime runs `node` only.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
WEB_DOCKERFILE = REPO_ROOT / "infrastructure" / "docker" / "web.Dockerfile"
NEXT_CONFIG = REPO_ROOT / "apps" / "web" / "next.config.ts"


def _stage(name: str) -> str:
    """The instructions of one build stage of the web Dockerfile, continuation lines joined."""
    text = WEB_DOCKERFILE.read_text(encoding="utf-8").replace("\\\n", " ")
    stages = re.split(r"^FROM\s+\S+\s+AS\s+", text, flags=re.MULTILINE)
    for stage in stages[1:]:
        if stage.split(None, 1)[0] == name:
            return stage
    raise AssertionError(f"stage {name!r} missing in {WEB_DOCKERFILE.name}")


@pytest.mark.req("NFR-30")
def test_web_ui_serves_images_unoptimized_so_sharp_is_never_loaded() -> None:
    text = NEXT_CONFIG.read_text(encoding="utf-8")
    assert re.search(r"images:\s*\{\s*unoptimized:\s*true", text), "next.config must set images.unoptimized"
    sources = (REPO_ROOT / "apps" / "web" / "src").rglob("*.ts*")
    assert not [p for p in sources if "next/image" in p.read_text(encoding="utf-8")], "next/image needs sharp"


@pytest.mark.req("NFR-30")
def test_web_image_build_removes_sharp_and_libvips_and_fails_if_any_remains() -> None:
    build = _stage("build")
    removal = re.search(r"find /out \\\( -name 'sharp@\*' -o -name '@img\+sharp\*' \\\) -prune -exec rm -rf", build)
    assert removal, "the build stage must delete the sharp and @img/sharp-* packages from the standalone output"
    assert "find /out -xtype l -delete" in build, "dangling pnpm links to the removed packages must go too"
    check = re.search(r"if find /out [^;]*sharp-libvips[^;]*\| grep -q \.; then [^;]*; exit 1; fi", build)
    assert check, "the build must fail when a libvips package is still in the standalone output"


@pytest.mark.req("NFR-26")
def test_web_runtime_image_ships_no_npm_cli() -> None:
    runtime = _stage("runtime")
    for path in ("/usr/local/lib/node_modules/npm", "/usr/local/bin/npm", "/usr/local/bin/npx"):
        assert re.search(rf"rm -rf [^;&|]*{re.escape(path)}(\s|$)", runtime), f"{path} must be removed"
    commands = [line for line in runtime.splitlines() if line.startswith(("CMD", "HEALTHCHECK"))]
    assert commands and not [line for line in commands if re.search(r"\bnp[mx]\b", line)]
