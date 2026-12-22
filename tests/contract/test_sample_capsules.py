# SPDX-License-Identifier: Apache-2.0
"""Published sample capsules (FR-48, T-17, T-32; stage 29 GA item 8.2).

``examples/sample-capsules`` holds one signed capsule of each variant, exported by the product in the
``capsule-replay`` workflow. These checks need no Docker: the files are the ones listed in
``index.json``, each capsule passes full verification with its public key and expected manifest hash, and
the readable ``manifest.json`` copy is byte-identical to the manifest inside the archive. The replay itself
runs in ``.github/workflows/sample-capsules.yml``.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from bugclone_capsule import verify_capsule
from bugclone_domain.models.capsule import CapsuleManifest

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLES = REPO_ROOT / "examples" / "sample-capsules"
INDEX: dict[str, Any] = json.loads((SAMPLES / "index.json").read_text(encoding="utf-8"))
ENTRIES = {entry["name"]: entry for entry in INDEX["capsules"]}


@pytest.mark.req("FR-48", "T-32")
def test_both_capsule_variants_are_published() -> None:
    assert sorted(e["variant"] for e in ENTRIES.values()) == ["SOURCE_INCLUDED", "SOURCE_REFERENCE"]
    for name, entry in ENTRIES.items():
        assert (SAMPLES / name).is_dir()
        assert entry["file"].startswith(f"{name}/") and entry["public_key"].startswith(f"{name}/")


@pytest.mark.req("FR-48", "T-17", "T-32")
@pytest.mark.parametrize("name", sorted(ENTRIES))
def test_a_sample_capsule_verifies_with_its_key_and_recorded_hashes(name: str) -> None:
    entry = ENTRIES[name]
    capsule = SAMPLES / entry["file"]
    assert hashlib.sha256(capsule.read_bytes()).hexdigest() == entry["sha256"]
    report = verify_capsule(
        capsule,
        public_key_pem=(SAMPLES / entry["public_key"]).read_bytes(),
        require_signature=True,
        expected_manifest_hash=entry["manifest_hash"],
    )
    errors = [(i.code, i.message) for i in report.issues if i.severity == "error"]
    assert report.valid, errors
    assert report.signature_verified is True
    assert report.manifest_hash == entry["manifest_hash"]


@pytest.mark.req("FR-48", "T-32")
@pytest.mark.parametrize("name", sorted(ENTRIES))
def test_the_manifest_copy_matches_the_archive_and_the_index(name: str) -> None:
    entry = ENTRIES[name]
    with zipfile.ZipFile(SAMPLES / entry["file"]) as archive:
        inside = archive.read("manifest.json")
    copy = (SAMPLES / name / "manifest.json").read_bytes()
    assert copy == inside
    manifest = CapsuleManifest.model_validate_json(copy)
    assert manifest.schema_version == "bugclone.capsule.v1"
    assert manifest.capsule_id == entry["capsule_id"]
    assert manifest.capsule_variant.value == entry["variant"]
    assert manifest.verdict.value == entry["verdict"] == "VERIFIED_REPRODUCTION"
    assert manifest.source.commit == entry["source_commit"]
    assert manifest.source.source_included is (entry["variant"] == "SOURCE_INCLUDED")
    assert manifest.verification.negative_control == "PASS"
    run = json.loads((SAMPLES / name / "run.json").read_text(encoding="utf-8"))
    assert run["verdict"] == "VERIFIED_REPRODUCTION"
    assert run["matched_replays"] == run["total_replays"] >= 3
