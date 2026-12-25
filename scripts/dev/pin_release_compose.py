#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Pin the quick-install compose file and the installer to a published release (FP-30, TH-10).

``infrastructure/compose/compose.release.yaml`` runs the published images by version tag and digest
(``x-bugclone-images``), and ``scripts/install/install.sh`` installs that version by default. After a
release is published, take its ``release-manifest.json`` (a release asset, covered by the signed
``SHA256SUMS``) and rewrite both files from it::

    gh release download vX.Y.Z -R ElmarNazarov/BugClone -p release-manifest.json -D build/release-pins
    uv run python scripts/dev/pin_release_compose.py --manifest build/release-pins/release-manifest.json
    uv run python scripts/dev/pin_release_compose.py --manifest ... --check   # exit 1 when not pinned

Every image of the manifest must be pinned in the compose file and every pinned image must be in the
manifest, so a new or dropped image is an error rather than a stale pin. Nothing is downloaded and
nothing is pushed. Exit status: 0 pinned (or already pinned), 1 changes needed (``--check``) or a
mismatch, 2 unreadable input.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

REGISTRY = "ghcr.io/elmarnazarov/bugclone"
COMPOSE = Path("infrastructure/compose/compose.release.yaml")
INSTALLER = Path("scripts/install/install.sh")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BLOCKED = 2

_VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
#: ``  <name>: &<name>-image ghcr.io/elmarnazarov/bugclone/<name>:<version>@sha256:<digest>``
_PIN_RE = re.compile(
    r"^(?P<lead>  (?P<name>[a-z0-9-]+): &(?P=name)-image )"
    + re.escape(REGISTRY)
    + r"/(?P=name):(?P<version>[0-9A-Za-z.+-]+)@(?P<digest>sha256:[0-9a-f]{64})$",
    re.MULTILINE,
)
_INSTALLER_RE = re.compile(r'^VERSION="\$\{BUGCLONE_VERSION:-(?P<version>[0-9.]+)\}"$', re.MULTILINE)


class PinError(Exception):
    pass


def pins(text: str) -> dict[str, tuple[str, str]]:
    """``name -> (version, digest)`` of the ``x-bugclone-images`` block of a compose file."""
    found: dict[str, tuple[str, str]] = {}
    for match in _PIN_RE.finditer(text):
        if match.group("name") in found:
            raise PinError(f"{match.group('name')} is pinned twice")
        found[match.group("name")] = (match.group("version"), match.group("digest"))
    return found


def manifest_pins(manifest: dict[str, Any]) -> tuple[str, dict[str, str]]:
    version = manifest.get("version")
    if not isinstance(version, str) or not _VERSION_RE.match(version):
        raise PinError("the manifest has no X.Y.Z version")
    images: dict[str, str] = {}
    for image in manifest.get("images") or []:
        name, digest = image.get("name"), image.get("digest")
        if not isinstance(name, str) or not isinstance(digest, str) or not _DIGEST_RE.match(digest):
            raise PinError(f"manifest image entry without a name or sha256 digest: {image!r}")
        images[name] = digest
    if not images:
        raise PinError("the manifest lists no images")
    return version, images


def rewrite_compose(text: str, version: str, images: dict[str, str]) -> str:
    current = pins(text)
    missing = sorted(set(images) - set(current))
    extra = sorted(set(current) - set(images))
    if missing or extra:
        raise PinError(f"compose and manifest disagree: not pinned {missing}, not in the manifest {extra}")

    def replace(match: re.Match[str]) -> str:
        name = match.group("name")
        return f"{match.group('lead')}{REGISTRY}/{name}:{version}@{images[name]}"

    text = _PIN_RE.sub(replace, text)
    return re.sub(r"release\.yml@refs/tags/v[0-9]+\.[0-9]+\.[0-9]+", f"release.yml@refs/tags/v{version}", text)


def rewrite_installer(text: str, version: str) -> str:
    if len(_INSTALLER_RE.findall(text)) != 1:
        raise PinError(f"{INSTALLER} has no single default VERSION line")
    return _INSTALLER_RE.sub(f'VERSION="${{BUGCLONE_VERSION:-{version}}}"', text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pin compose.release.yaml and install.sh to a published release.")
    parser.add_argument("--manifest", type=Path, required=True, help="release-manifest.json of the published release")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2], help="repository root")
    parser.add_argument("--check", action="store_true", help="change nothing; exit 1 when the files are not pinned")
    args = parser.parse_args(argv)
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        compose_path, installer_path = args.root / COMPOSE, args.root / INSTALLER
        compose, installer = (p.read_text(encoding="utf-8") for p in (compose_path, installer_path))
    except (OSError, ValueError) as exc:
        print(f"BLOCKED: cannot read the inputs ({type(exc).__name__}: {exc})", file=sys.stderr)
        return EXIT_BLOCKED
    try:
        version, images = manifest_pins(manifest)
        new_compose = rewrite_compose(compose, version, images)
        new_installer = rewrite_installer(installer, version)
    except PinError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return EXIT_FAILED
    changed = [
        p for p, old, new in ((COMPOSE, compose, new_compose), (INSTALLER, installer, new_installer)) if old != new
    ]
    if args.check:
        if changed:
            print(f"FAIL: not pinned to {version}: {', '.join(p.as_posix() for p in changed)}", file=sys.stderr)
            return EXIT_FAILED
        print(f"OK: {COMPOSE.as_posix()} and {INSTALLER.as_posix()} pin {version} ({len(images)} images)")
        return EXIT_OK
    for path, text in ((compose_path, new_compose), (installer_path, new_installer)):
        path.write_bytes(text.encode("utf-8"))
    state = f"updated {', '.join(p.as_posix() for p in changed)}" if changed else "already pinned"
    print(f"OK: {version} ({len(images)} images): {state}")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
