# SPDX-License-Identifier: Apache-2.0
"""Uploads end to end through the real sibling packages (bugclone_artifacts, bugclone_media, bugclone_privacy).

All content is synthetic: generated images, a hand-written HAR and fake credentials that match the
detectors' shapes but were never valid anywhere.
"""

from __future__ import annotations

import io
import json
import tempfile
import zipfile
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from PIL import Image

from bugclone_domain.enums import Role

FAKE_AWS_KEY = "AKIAQ7SYNTH3TICKEY12"
FAKE_GITHUB_TOKEN = "ghp_Synth3ticT0kenValue0123456789abcdefAB"
FAKE_SESSION = "sess-synthetic-cookie-0f9e8d7c6b5a"


@pytest.fixture
def short_home() -> Iterator[Path]:
    """The filesystem CAS nests project/classification/sha directories; pytest's per-test temp paths can
    exceed the Windows MAX_PATH limit, so the real store gets a short home of its own."""
    with tempfile.TemporaryDirectory(prefix="bch", ignore_cleanup_errors=True) as root:
        yield Path(root)


def _png(color: tuple[int, int, int] = (200, 30, 30), size: tuple[int, int] = (32, 24)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


def _har() -> bytes:
    har = {
        "log": {
            "version": "1.2",
            "creator": {"name": "synthetic", "version": "1"},
            "entries": [
                {
                    "startedDateTime": "2026-01-01T00:00:00Z",
                    "time": 12,
                    "request": {
                        "method": "POST",
                        "url": f"https://shop.example.test/api/orders?access_token={FAKE_GITHUB_TOKEN}",
                        "httpVersion": "HTTP/1.1",
                        "headers": [
                            {"name": "Authorization", "value": f"Bearer {FAKE_GITHUB_TOKEN}"},
                            {"name": "Cookie", "value": f"session={FAKE_SESSION}"},
                        ],
                        "queryString": [{"name": "access_token", "value": FAKE_GITHUB_TOKEN}],
                        "postData": {"mimeType": "application/json", "text": json.dumps({"aws": FAKE_AWS_KEY})},
                    },
                    "response": {
                        "status": 500,
                        "statusText": "Internal Server Error",
                        "httpVersion": "HTTP/1.1",
                        "headers": [{"name": "Content-Type", "value": "application/json"}],
                        "content": {
                            "size": 40,
                            "mimeType": "application/json",
                            "text": json.dumps({"error": "total mismatch", "debug_key": FAKE_AWS_KEY}),
                        },
                    },
                    "timings": {"send": 1, "wait": 10, "receive": 1},
                }
            ],
        }
    }
    return json.dumps(har).encode("utf-8")


def _zip_bomb() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("data.json", b"0" * (4 * 1024 * 1024))
    return buf.getvalue()


async def _upload(env, project_id: str, content: bytes, *, role: str, name: str, media_type: str, user=None):
    return await env.client.post(
        f"/api/v1/projects/{project_id}/artifacts",
        files={"file": (name, content, media_type)},
        data={"role": role},
        headers=(user or env.owner).headers,
    )


async def _download(env, artifact_id: str, user) -> bytes:
    link = await env.client.post(f"/api/v1/artifacts/{artifact_id}/download-link", headers=user.headers)
    assert link.status_code == 200, link.text
    url = urlparse(link.json()["url"])
    assert not url.scheme and url.path.startswith("/api/v1/artifacts/")
    response = await env.client.get(url.path, params=parse_qs(url.query))
    assert response.status_code == 200, response.text
    return response.content


def _files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()] if root.exists() else []


@pytest.mark.req("FR-03", "FR-04", "NFR-25")
async def test_real_image_upload_is_validated_published_and_downloadable(make_env, short_home) -> None:
    async with make_env(real_ports=True, home=short_home) as env:
        project = await env.create_project()
        png = _png()
        response = await _upload(env, project["id"], png, role="screenshot", name="cart.png", media_type="image/png")
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["status"] == "VALIDATED"
        assert body["media_type"] == "image/png"
        assert body["classification"] == "PROJECT_RESTRICTED"
        assert body["scan"]["blocked_external"] is True  # pixels need a human preview
        assert body["scan"]["notes"][0] == "privacy gate NEEDS_REVIEW"
        assert body["sanitized_artifact_id"] is None
        cas = env.settings.home / "cas"
        assert _files(cas / "quarantine") == []
        blobs = [f for f in _files(cas / "projects") if not f.parent.name.endswith(".refs")]
        assert len(blobs) == 1 and blobs[0].read_bytes() == png
        assert await _download(env, body["id"], env.owner) == png


@pytest.mark.req("FR-03", "FR-05", "T-10")
@pytest.mark.security
async def test_real_har_upload_gets_a_redacted_sanitized_copy(make_env, short_home) -> None:
    async with make_env(real_ports=True, home=short_home) as env:
        project = await env.create_project()
        response = await _upload(
            env, project["id"], _har(), role="har", name="checkout.har", media_type="application/json"
        )
        assert response.status_code == 201, response.text
        raw = response.json()
        assert raw["scan"]["blocked_external"] is True
        assert raw["scan"]["findings_count"] >= 1
        assert FAKE_GITHUB_TOKEN not in response.text and FAKE_AWS_KEY not in response.text
        sanitized_id = raw["sanitized_artifact_id"]
        assert sanitized_id
        meta = await env.client.get(f"/api/v1/artifacts/{sanitized_id}", headers=env.owner.headers)
        assert meta.status_code == 200
        assert meta.json()["classification"] == "PROJECT_SANITIZED"
        assert meta.json()["status"] == "PUBLISHED"
        developer = await env.user("dev")
        await env.add_member(project["id"], developer.id, Role.DEVELOPER)
        denied = await env.client.post(f"/api/v1/artifacts/{raw['id']}/download-link", headers=developer.headers)
        assert denied.status_code == 403  # raw upload stays restricted
        content = await _download(env, sanitized_id, developer)
        text = content.decode("utf-8")
        for secret in (FAKE_GITHUB_TOKEN, FAKE_AWS_KEY, FAKE_SESSION):
            assert secret not in text
        assert json.loads(text)["log"]["_bugclone"]["sanitized"] is True


@pytest.mark.req("FR-03", "FR-05", "T-10")
@pytest.mark.security
async def test_real_log_upload_with_secrets_is_blocked_and_redacted(make_env, short_home) -> None:
    async with make_env(real_ports=True, home=short_home) as env:
        project = await env.create_project()
        log = f"2026-01-01 ERROR checkout failed aws_key={FAKE_AWS_KEY} token {FAKE_GITHUB_TOKEN}\n".encode()
        response = await _upload(env, project["id"], log, role="log", name="app.log", media_type="text/plain")
        assert response.status_code == 201, response.text
        scan = response.json()["scan"]
        assert scan["notes"][0] == "privacy gate BLOCKED"
        assert set(scan["finding_kinds"]) >= {"api_key", "token"}
        sanitized = await _download(env, response.json()["sanitized_artifact_id"], env.owner)
        assert FAKE_AWS_KEY.encode() not in sanitized and FAKE_GITHUB_TOKEN.encode() not in sanitized
        assert b"[REDACTED:" in sanitized


@pytest.mark.req("FR-03", "NFR-08", "T-02")
@pytest.mark.security
async def test_real_validator_rejections_map_to_typed_errors(make_env, code, short_home) -> None:
    async with make_env(real_ports=True, home=short_home) as env:
        project = await env.create_project()
        bomb = await _upload(
            env, project["id"], _zip_bomb(), role="evidence_bundle", name="bundle.zip", media_type="application/zip"
        )
        assert bomb.status_code == 413, bomb.text
        assert code(bomb) == "PAYLOAD_TOO_LARGE"
        assert bomb.json()["error"]["details"]["code"] in {"compression_ratio_exceeded", "expanded_size_exceeded"}

        pdf_as_png = await _upload(
            env, project["id"], b"%PDF-1.7\n%synthetic\n", role="screenshot", name="x.png", media_type="image/png"
        )
        assert pdf_as_png.status_code == 415, pdf_as_png.text
        assert code(pdf_as_png) == "UNSUPPORTED_MEDIA"

        corrupt = _png()[:40] + b"\x00" * 64
        broken = await _upload(env, project["id"], corrupt, role="screenshot", name="y.png", media_type="image/png")
        assert broken.status_code == 422, broken.text
        assert code(broken) == "VALIDATION_FAILED"

        cas = env.settings.home / "cas"
        assert _files(cas / "quarantine") == [] and _files(cas / "projects") == []
        assert list(env.settings.tmp_dir.glob("*")) == []


@pytest.mark.req("FR-45", "FR-46")
async def test_capabilities_report_real_ports(make_env, short_home) -> None:
    async with make_env(real_ports=True, home=short_home) as env:
        response = await env.client.get("/api/v1/capabilities", headers=env.owner.headers)
        assert response.status_code == 200
        components = {c["component"]: c for c in response.json()["components"]}
        for name in ("artifact-store", "upload-validator", "privacy-scanner", "upload-sanitizer"):
            assert components[name]["level"] == "supported", components[name]
        assert "isolated process" in components["upload-validator"]["detail"]
        assert "text-redaction" not in components
        assert any(name.startswith("media-tools:") for name in components)
