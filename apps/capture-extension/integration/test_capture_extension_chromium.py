# SPDX-License-Identifier: Apache-2.0
"""Real-browser end-to-end test of the BugClone Capture extension (Chromium build).

The built extension is loaded into Chrome for Testing inside the ``bugclone/browser-runner:dev``
image (non-root, read-only rootfs, no capabilities). ``e2e-chromium.mjs`` records a session on a
local test app through the extension's real background, content script and page hook, exports it
through the preview page and the exported ``.bugclone-evidence.json`` is validated here against
the domain ``EvidenceBundle`` model, together with the privacy guarantees of §12.2 / FT-07.

Docker resources are named ``bctest-*`` and removed afterwards; the test skips cleanly when
Docker or the extension's node toolchain is unavailable.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.models.evidence import EvidenceBundle

APP_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_DIR.parents[1]
DOCKERFILE = REPO_ROOT / "infrastructure" / "runner-images" / "browser-runner" / "Dockerfile"
IMAGE = os.environ.get("BUGCLONE_BROWSER_IMAGE", "bugclone/browser-runner:dev")
SCRIPT = APP_DIR / "integration" / "e2e-chromium.mjs"

# Values the test app puts into the page, URL, form fields, console and API response. None of
# them may appear anywhere in the export.
SECRETS = (
    "Alice Customer",
    "hunter2",
    "SECRET_TOKEN_123",
    "SESSION_SECRET",
    "alice.customer@example.com",
    "99887766",
)

pytestmark = [pytest.mark.docker, pytest.mark.slow]


def _run(args: list[str], *, timeout: float, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, capture_output=True, text=True, timeout=timeout, cwd=cwd, encoding="utf-8", errors="replace"
    )


@pytest.fixture(scope="module")
def runner_image() -> str:
    if shutil.which("docker") is None:
        pytest.skip("docker CLI not installed")
    try:
        info = _run(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        pytest.skip("docker engine not reachable")
    if info.returncode != 0:
        pytest.skip("docker engine not running")
    build = _run(
        ["docker", "build", "-f", str(DOCKERFILE), "--target", "runtime", "-t", IMAGE, str(REPO_ROOT)],
        timeout=1800,
    )
    assert build.returncode == 0, build.stderr[-2000:]
    return IMAGE


@pytest.fixture(scope="module")
def extension_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    node = shutil.which("node")
    if node is None or not (APP_DIR / "node_modules" / "esbuild").exists():
        pytest.skip("node toolchain for apps/capture-extension not installed (run pnpm install)")
    out = tmp_path_factory.mktemp("capture-build")
    proc = _run([node, "scripts/build.mjs", "--target", "chromium", "--out", str(out)], timeout=300, cwd=APP_DIR)
    assert proc.returncode == 0, proc.stderr[-2000:]
    ext = out / "chromium"
    manifest_path = ext / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    # Automation cannot answer the permission prompt or click the toolbar button (activeTab):
    # declare host access up front. The recorder's own origin allowlist is what is under test.
    manifest["host_permissions"] = ["<all_urls>"]
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    return ext


@pytest.fixture(scope="module")
def e2e(runner_image: str, extension_dir: Path, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    out = tmp_path_factory.mktemp("capture-e2e")
    out.chmod(0o777)
    name = f"bctest-capture-{uuid.uuid4().hex[:10]}"
    try:
        proc = _run(
            [
                "docker",
                "run",
                "--rm",
                "--name",
                name,
                "--read-only",
                "--tmpfs",
                "/tmp",  # noqa: S108 - path inside the container
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--memory",
                "2g",
                "--pids-limit",
                "512",
                "-v",
                f"{extension_dir}:/ext:ro",
                "-v",
                f"{out}:/out",
                "-v",
                f"{SCRIPT}:/opt/bugclone/browser-runner/e2e-chromium.mjs:ro",
                "--entrypoint",
                "node",
                runner_image,
                "/opt/bugclone/browser-runner/e2e-chromium.mjs",
                "/ext",
                "/out",
            ],
            timeout=600,
        )
    finally:
        _run(["docker", "rm", "-f", name], timeout=60)
    report_path = out / "report.json"
    assert report_path.exists(), f"no report (exit {proc.returncode}): {proc.stderr[-2000:]}"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["errors"] == [], report["errors"]
    assert proc.returncode == 0, proc.stderr[-2000:]
    return {"out": out, "steps": {s["name"]: s["value"] for s in report["steps"]}}


@pytest.mark.req("FR-06", "FP-08")
def test_recording_lifecycle_in_real_chromium(e2e: dict[str, Any]) -> None:
    steps = e2e["steps"]
    assert steps["start"] == {"ok": True, "error": None, "state": "recording"}
    assert steps["dom_snapshot"]["ok"] is True
    assert steps["stop"] == {"ok": True, "state": "stopped"}
    assert steps["preview_iframe_sandbox"] == ""
    assert steps["preview_page_errors"] == []
    assert steps["discard"] == {"ok": True, "remaining": None}


@pytest.mark.req("FR-06", "TH-05")
def test_exported_bundle_matches_domain_model_and_hash_refs(e2e: dict[str, Any]) -> None:
    out: Path = e2e["out"]
    bundle = EvidenceBundle.model_validate_json((out / "bundle.json").read_text(encoding="utf-8"))
    assert bundle.recorder == "bugclone-capture"
    assert bundle.browser is not None and bundle.browser.startswith("Chrome/")
    assert len(bundle.origin_allowlist) == 1 and bundle.origin_allowlist[0].startswith("http://127.0.0.1:")

    with zipfile.ZipFile(out / "bundle.zip") as z:
        names = z.namelist()
        assert names[0].endswith(".bugclone-evidence.json")
        zipped = EvidenceBundle.model_validate_json(z.read(names[0]))
        files = {n: z.read(n) for n in names[1:]}
    assert {a.name for a in zipped.artifacts} == set(files)
    for art in zipped.artifacts:
        assert hashlib.sha256(files[art.name]).hexdigest() == art.sha256
        assert len(files[art.name]) == art.bytes
    known = {f"sha256:{a.sha256}" for a in zipped.artifacts}
    for event in zipped.events:
        assert set(event.artifact_refs) <= known
    expected = {"screenshot-1.png", "dom-snapshot-1.html", "network.json", "console-errors.log"}
    assert {a.name for a in zipped.artifacts} >= expected


@pytest.mark.req("FR-06", "FT-07")
def test_steps_network_and_errors_are_captured_in_order(e2e: dict[str, Any]) -> None:
    bundle = EvidenceBundle.model_validate_json((e2e["out"] / "bundle.json").read_text(encoding="utf-8"))
    events = bundle.events
    assert [e.relative_ms for e in events] == sorted(e.relative_ms for e in events)
    types = [e.type for e in events]
    for expected in ("navigation", "input", "click", "submit", "network", "console_error", "screenshot", "marker"):
        assert expected in types
    assert types.index("input") < types.index("click") < types.index("submit")
    inputs = [e for e in events if e.type == "input"]
    assert len(inputs) == 1, "the password field must not produce an input event"
    assert inputs[0].locator_candidates[0] == 'role=textbox[name="Full name"]'
    click = next(e for e in events if e.type == "click")
    assert click.locator_candidates[0] == "testid=save-order"
    failed = [e for e in events if e.type == "network" and e.status == 500]
    assert len(failed) == 1 and failed[0].method == "POST"
    assert failed[0].url_pattern is not None and failed[0].url_pattern.endswith("/api/orders/:id")
    assert events[-1].type == "navigation" and events[-1].url_pattern == "[outside origin allowlist]"


@pytest.mark.req("FT-07", "TH-05")
def test_no_secret_or_pii_reaches_any_exported_file(e2e: dict[str, Any]) -> None:
    out: Path = e2e["out"]
    blobs = [(out / "bundle.json").read_bytes()]
    with zipfile.ZipFile(out / "bundle.zip") as z:
        blobs += [z.read(n) for n in z.namelist()]
    for blob in blobs:
        text = blob.decode("utf-8", errors="replace")
        for secret in SECRETS:
            assert secret not in text
    bundle = json.loads((out / "bundle.json").read_text(encoding="utf-8"))
    joined = " ".join(bundle["redactions"])
    assert "query parameter 'token' stripped" in joined
    assert "inputs to password/OTP/payment fields not recorded (1)" in joined
    assert "form fields blacked out in screenshots (2)" in joined


@pytest.mark.req("TH-05", "FP-08")
def test_screenshot_form_fields_are_blacked_out(e2e: dict[str, Any]) -> None:
    px = e2e["steps"]["screenshot_pixels"]
    assert (px["width"], px["height"]) == (1000, 700)
    assert px["name_field"] == [0, 0, 0, 255]
    assert px["password_field"] == [0, 0, 0, 255]
    assert px["background"] == [255, 255, 255, 255]
    assert px["notes"] == ["2 form field region(s) blacked out automatically"]
