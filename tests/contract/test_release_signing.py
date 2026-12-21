# SPDX-License-Identifier: Apache-2.0
"""Release SBOM and signature contracts (NFR-26, TH-10, TH-04).

``release.yml`` keeps its dry run, adds an SPDX and CycloneDX SBOM (pinned syft image) and an image
scan for every run and, on a tag push only, signs and attests the release artifacts keylessly with
cosign. Only that signing job holds ``id-token: write``. Nothing is published.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"

LoadYaml = Callable[[Path], Any]

_PINNED_IMAGE_RE = re.compile(r"^[a-z0-9./-]+:v?\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")


def _steps(job: dict[str, Any]) -> list[dict[str, Any]]:
    return list(job.get("steps", []))


def _runs(job: dict[str, Any]) -> str:
    return "\n".join(str(step.get("run", "")) for step in _steps(job))


def _uses(job: dict[str, Any], prefix: str) -> list[dict[str, Any]]:
    return [step for step in _steps(job) if str(step.get("uses", "")).startswith(prefix)]


# ----------------------------------------------------------------------------- release.yml


@pytest.mark.req("NFR-26", "TH-10")
def test_release_keeps_the_dry_run_and_adds_sbom(load_yaml: LoadYaml) -> None:
    workflow = load_yaml(WORKFLOWS / "release.yml")
    triggers = workflow.get(True, workflow.get("on"))
    assert "workflow_dispatch" in triggers, "the dry-run path stays available"
    assert triggers["push"]["tags"] == ["v*"]
    jobs = workflow["jobs"]
    assert "release_dry_run.py" in _runs(jobs["dry-run"])
    sbom = jobs["sbom"]
    assert "dry-run" in sbom["needs"]
    assert "if" not in sbom, "the SBOM is produced on dry runs as well"
    runs = _runs(sbom)
    assert "scripts/dev/build_images.py" in runs
    assert "scripts/dev/image_scan.py" in runs, "a release scans its own images"
    assert "spdx-json" in runs and "cyclonedx-json" in runs
    assert "SHA256SUMS" in runs
    syft = re.search(r"SYFT_IMAGE:\s*\"?([^\s\"]+)", (WORKFLOWS / "release.yml").read_text(encoding="utf-8"))
    assert syft and _PINNED_IMAGE_RE.match(syft.group(1)), "syft image pinned by version and digest"
    assert _uses(sbom, "actions/upload-artifact@")


@pytest.mark.req("NFR-26", "TH-10", "TH-04")
def test_release_signs_keyless_only_on_tags_with_scoped_oidc(load_yaml: LoadYaml) -> None:
    workflow = load_yaml(WORKFLOWS / "release.yml")
    assert workflow["permissions"] == {"contents": "read"}
    jobs = workflow["jobs"]
    sign = jobs["sign"]
    assert "sbom" in sign["needs"]
    condition = sign["if"]
    assert "github.ref_type == 'tag'" in condition and "github.event_name == 'push'" in condition
    assert sign["permissions"] == {"contents": "read", "id-token": "write"}
    for name, job in jobs.items():
        if name != "sign":
            assert "id-token" not in (job.get("permissions") or {}), f"{name} must not get an OIDC token"
    (installer,) = _uses(sign, "sigstore/cosign-installer@")
    assert re.fullmatch(r"v\d+\.\d+\.\d+", str(installer["with"]["cosign-release"]))
    runs = _runs(sign)
    assert "sha256sum --check SHA256SUMS" in runs
    assert "cosign sign-blob" in runs and "cosign attest-blob" in runs and "cosign verify-blob" in runs
    assert "--bundle" in runs
    assert "--key" not in runs, "signing is keyless (Fulcio/Rekor), no long-lived key"
    assert _uses(sign, "actions/download-artifact@") and _uses(sign, "actions/upload-artifact@")


@pytest.mark.req("NFR-26", "TH-10")
def test_release_never_publishes(load_yaml: LoadYaml) -> None:
    text = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    for forbidden in ("docker push", "git push", "gh release", "npm publish", "uv publish", "twine", "cosign sign "):
        assert forbidden not in text, forbidden
