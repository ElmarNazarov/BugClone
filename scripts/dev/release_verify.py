#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verify a BugClone release: checksums, keyless signatures, attestations (FP-30, NFR-26, TH-10).

Shipped with every release as `verify-release.py`; it needs only Python 3.10+ and, for the signature
checks, cosign (https://docs.sigstore.dev/cosign/system_config/installation/)::

    python3 verify-release.py --dir DIR --repo OWNER/NAME --tag vX.Y.Z [--registry ghcr.io/OWNER]
                              [--ref REF] [--skip-images] [--checksums-only]

1. Every file listed in `SHA256SUMS` exists and matches its SHA-256; no other file is present except the
   Sigstore bundles (`<asset>.sigstore.json`) of listed assets; `release-manifest.json` agrees with it.
2. `SHA256SUMS` and every asset carry a keyless cosign signature whose Fulcio certificate was issued to
   the release workflow of the tag (`https://github.com/OWNER/NAME/.github/workflows/release.yml@refs/tags/vX.Y.Z`,
   issuer `https://token.actions.githubusercontent.com`), recorded in the Rekor transparency log, and the
   SLSA v1 provenance attestation of `SHA256SUMS` verifies under the same identity.
3. Each image and the Helm chart in the manifest (by digest, in `--registry`) has a signature and SPDX,
   CycloneDX and SLSA provenance attestations (images) from the same identity.

Exit status: 0 verified, 1 a check failed, 2 BLOCKED (cosign not installed; nothing is assumed).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

SUMS = "SHA256SUMS"
MANIFEST = "release-manifest.json"
BUNDLE = ".sigstore.json"
PROVENANCE_BUNDLE = "SHA256SUMS.provenance.sigstore.json"
ISSUER = "https://token.actions.githubusercontent.com"
WORKFLOW = ".github/workflows/release.yml"
DEFAULT_SERVER = "https://github.com"

_LINE_RE = re.compile(r"^([0-9a-f]{64})  ([A-Za-z0-9_][A-Za-z0-9_.+-]*)$")
_TIMEOUT = 300


def parse_sums(text: str) -> list[tuple[str, str]]:
    """(sha256, name) pairs of a SHA256SUMS file; ValueError on a malformed or unsafe line."""
    entries: list[tuple[str, str]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        match = _LINE_RE.match(line)
        if not match or match.group(2) in (".", ".."):
            raise ValueError(f"{SUMS} line {number} is malformed or names an unsafe path")
        entries.append((match.group(1), match.group(2)))
    if len({name for _, name in entries}) != len(entries):
        raise ValueError(f"{SUMS} lists a file twice")
    return entries


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_checksums(directory: Path) -> list[str]:
    """Problems found by the checksum check (empty list when the release directory is intact)."""
    sums = directory / SUMS
    if not sums.is_file():
        return [f"{SUMS} not found in {directory}"]
    try:
        entries = parse_sums(sums.read_text(encoding="utf-8"))
    except ValueError as exc:
        return [str(exc)]
    problems: list[str] = []
    listed = {name for _, name in entries}
    for expected, name in entries:
        path = directory / name
        if not path.is_file():
            problems.append(f"{name}: missing")
        elif _sha256(path) != expected:
            problems.append(f"{name}: SHA-256 mismatch")
    for path in sorted(p for p in directory.iterdir() if p.is_file()):
        name = path.name
        if name == SUMS or name in listed:
            continue
        if name in (f"{SUMS}{BUNDLE}", PROVENANCE_BUNDLE):
            continue
        if name.endswith(BUNDLE) and name[: -len(BUNDLE)] in listed:
            continue
        problems.append(f"{name}: not listed in {SUMS}")
    if MANIFEST in listed and not problems:
        manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
        sums_by_name = {name: digest for digest, name in entries}
        for asset in manifest.get("assets", []):
            if sums_by_name.get(asset.get("name")) != asset.get("sha256"):
                problems.append(f"{asset.get('name')}: manifest and {SUMS} disagree")
    elif MANIFEST not in listed:
        problems.append(f"{MANIFEST}: not listed in {SUMS}")
    return problems


def certificate_identity(repo: str, ref: str, server: str = DEFAULT_SERVER) -> str:
    return f"{server}/{repo}/{WORKFLOW}@{ref}"


def cosign_commands(
    manifest: Mapping[str, Any], directory: Path, identity: str, *, registry: str | None, cosign: str
) -> list[list[str]]:
    """cosign invocations that verify the release keylessly (nothing runs here)."""
    who = ["--certificate-identity", identity, "--certificate-oidc-issuer", ISSUER]
    sums = directory / SUMS
    commands = [
        [cosign, "verify-blob", "--bundle", str(directory / f"{SUMS}{BUNDLE}"), *who, str(sums)],
        [
            cosign,
            "verify-blob-attestation",
            "--bundle",
            str(directory / PROVENANCE_BUNDLE),
            "--type",
            "slsaprovenance1",
            *who,
            str(sums),
        ],
    ]
    for asset in manifest.get("assets", []):
        path = directory / str(asset["name"])
        bundle = directory / f"{asset['name']}{BUNDLE}"
        commands.append([cosign, "verify-blob", "--bundle", str(bundle), *who, str(path)])
    if registry:
        for image in manifest.get("images", []):
            ref = f"{registry}/{image['repository']}@{image['digest']}"
            commands.append([cosign, "verify", *who, ref])
            for kind in ("spdxjson", "cyclonedx", "slsaprovenance1"):
                commands.append([cosign, "verify-attestation", "--type", kind, *who, ref])
        chart = manifest.get("chart")
        if chart:
            commands.append([cosign, "verify", *who, f"{registry}/{chart['repository']}@{chart['digest']}"])
    return commands


def _run(argv: Sequence[str]) -> int:
    try:
        completed = subprocess.run(list(argv), capture_output=True, text=True, timeout=_TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"  error: {type(exc).__name__}", file=sys.stderr)
        return 127
    if completed.returncode != 0:
        for line in (completed.stderr or completed.stdout).strip().splitlines()[-3:]:
            print(f"  {line}", file=sys.stderr)
    return completed.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify a BugClone release (checksums, signatures, attestations).")
    parser.add_argument("--dir", type=Path, default=Path("."), help="directory with the downloaded release assets")
    parser.add_argument("--repo", required=True, help="GitHub repository OWNER/NAME that built the release")
    parser.add_argument("--tag", required=True, help="release tag, e.g. v1.0.0")
    parser.add_argument("--ref", help="signer ref (default: refs/tags/<tag>); a rehearsal uses its branch ref")
    parser.add_argument("--server", default=DEFAULT_SERVER, help="GitHub server URL")
    parser.add_argument("--registry", help="registry namespace of the images and chart (e.g. ghcr.io/owner)")
    parser.add_argument("--skip-images", action="store_true", help="do not verify images and chart")
    parser.add_argument("--checksums-only", action="store_true", help="verify SHA256SUMS only (no signatures)")
    args = parser.parse_args(argv)
    directory: Path = args.dir.resolve()

    problems = verify_checksums(directory)
    for problem in problems:
        print(f"FAIL: {problem}", file=sys.stderr)
    if problems:
        return 1
    manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    count = len(manifest.get("assets", []))
    print(f"OK: {SUMS} matches every listed file ({count} assets, version {manifest.get('version')})")
    if args.checksums_only:
        print("NOTE: signatures were not checked (--checksums-only)")
        return 0
    if not manifest.get("signed"):
        print("FAIL: the release manifest says this build was not signed", file=sys.stderr)
        return 1
    cosign = shutil.which("cosign")
    if cosign is None:
        print("BLOCKED: cosign not found; install it to verify signatures (or pass --checksums-only).", file=sys.stderr)
        return 2
    identity = certificate_identity(args.repo, args.ref or f"refs/tags/{args.tag}", args.server)
    registry = None if args.skip_images else (args.registry or manifest.get("registry"))
    if not args.skip_images and not registry and (manifest.get("images") or manifest.get("chart")):
        print("FAIL: --registry is required to verify the images and chart (or pass --skip-images)", file=sys.stderr)
        return 1
    failed = 0
    commands = cosign_commands(manifest, directory, identity, registry=registry, cosign=cosign)
    for command in commands:
        kind = [f"({command[command.index('--type') + 1]})"] if "--type" in command else []
        label = " ".join([Path(command[0]).name, command[1], *kind, command[-1]])
        if _run(command) == 0:
            print(f"OK: {label}")
        else:
            failed += 1
            print(f"FAIL: {label}", file=sys.stderr)
    if failed:
        print(f"FAILED: {failed} of {len(commands)} signature checks", file=sys.stderr)
        return 1
    print(f"OK: {len(commands)} signature and attestation checks passed for {identity}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
