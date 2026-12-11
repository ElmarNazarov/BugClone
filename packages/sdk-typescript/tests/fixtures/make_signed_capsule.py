"""Regenerate ``signed-capsule.json``: a synthetic capsule signed by the real Python signer.

Usage (from the repository root)::

    uv run python packages/sdk-typescript/tests/fixtures/make_signed_capsule.py
    pnpm --filter @bugclone/sdk exec prettier --write tests/fixtures/signed-capsule.json

The TypeScript signature verifier (src/signing.ts) is checked against this file, so the fixture is produced by
``bugclone_capsule`` (``sign_manifest``, ``manifest_bytes``, ``render_checksums``, ``write_bcz``) and the domain's canonical JSON, never
by the code under test. The Ed25519 key is derived from a fixed, public, test-only seed so the output is
reproducible; it signs nothing but this synthetic fixture. The manifest carries floats (``1.0``, ``0.5``) so the
verifier must keep Python's number literals.
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from bugclone_capsule import write_bcz
from bugclone_capsule.build import manifest_bytes, render_checksums
from bugclone_capsule.signing import public_key_fingerprint, sign_manifest
from bugclone_domain.enums import CapsuleVariant, ExportGate, SourceKind, Verdict
from bugclone_domain.models.capsule import (
    CapsuleFile,
    CapsuleManifest,
    CapsulePrivacy,
    CapsuleRuntime,
    CapsuleSource,
    CapsuleVerification,
    ExperimentSummary,
)

HERE = Path(__file__).resolve().parent
SEED = hashlib.sha256(b"bugclone synthetic TypeScript SDK fixture key (test only)").digest()


def main() -> int:
    private = Ed25519PrivateKey.from_private_bytes(SEED)
    private_pem = private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    public_pem = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    fingerprint = public_key_fingerprint(public_pem).split(":", 1)[1]
    key_id = f"sha256:{fingerprint}"

    readme = b"Synthetic capsule for the TypeScript SDK signature tests.\n"
    result = json.dumps({"experiment": "exp-1", "rate": 1.0}).encode()
    manifest = CapsuleManifest(
        capsule_id="cap-ts-fixture",
        case_id="case-ts-fixture",
        run_id="run-ts-fixture",
        created_at=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
        tool_version="0.11.0",
        capsule_variant=CapsuleVariant.SOURCE_REFERENCE,
        verdict=Verdict.VERIFIED_REPRODUCTION,
        source=CapsuleSource(kind=SourceKind.GIT_REVISION, commit="a" * 40),
        runtime=CapsuleRuntime(),
        oracle_sha256="b" * 64,
        verification=CapsuleVerification(),
        privacy=CapsulePrivacy(gate=ExportGate.PASSED),
        files=[
            CapsuleFile(path="README.md", sha256=hashlib.sha256(readme).hexdigest(), bytes=len(readme), role="readme"),
            CapsuleFile(
                path="evidence/experiments/exp-1.json",
                sha256=hashlib.sha256(result).hexdigest(),
                bytes=len(result),
                role="evidence",
            ),
        ],
        limitations=["synthétique: non-ASCII text must hash as UTF-8"],
        experiments=[
            ExperimentSummary(
                experiment_id="exp-1",
                kind="flaky_repeat",
                strict_verdict="VERIFIED_REPRODUCTION",
                match_count=4,
                sample_count=4,
                confidence_interval=(0.5, 1.0),
                profile_fingerprint="sha256:" + "c" * 64,
                result_path="evidence/experiments/exp-1.json",
            )
        ],
    )
    signed = sign_manifest(manifest, private_pem, key_id)
    manifest_json = manifest_bytes(signed)
    with tempfile.TemporaryDirectory(prefix="bctest-ts-fixture-") as tmp:
        folder = Path(tmp) / "capsule"
        (folder / "evidence" / "experiments").mkdir(parents=True)
        (folder / "manifest.json").write_bytes(manifest_json)
        (folder / "README.md").write_bytes(readme)
        (folder / "evidence" / "experiments" / "exp-1.json").write_bytes(result)
        digests = {
            "manifest.json": hashlib.sha256(manifest_json).hexdigest(),
            "README.md": hashlib.sha256(readme).hexdigest(),
            "evidence/experiments/exp-1.json": hashlib.sha256(result).hexdigest(),
        }
        (folder / "checksums.sha256").write_bytes(render_checksums(digests))
        bcz = Path(tmp) / "capsule.bcz"
        write_bcz(folder, bcz)
        archive = bcz.read_bytes()
    fixture = {
        "generator": "tests/fixtures/make_signed_capsule.py (bugclone_capsule signer, synthetic data)",
        "key": {
            "key_id": key_id,
            "algorithm": "ed25519",
            "public_key_pem": public_pem.decode("ascii"),
            "fingerprint_sha256": fingerprint,
        },
        "manifest_hash": signed.manifest_hash(),
        "manifest_json": manifest_json.decode("utf-8"),
        "bcz_base64": base64.b64encode(archive).decode("ascii"),
    }
    out = HERE / "signed-capsule.json"
    out.write_text(json.dumps(fixture, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    sys.stdout.write(f"wrote {out}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
