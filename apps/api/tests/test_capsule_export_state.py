# SPDX-License-Identifier: Apache-2.0
"""Capsule export state after the EXPORT_CAPSULE decision, the typed manifest and the signing key route
(contracts 0.11 §7; FR-36, TH-11). Keys are generated per test; no real key material is used."""

from __future__ import annotations

import hashlib
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, generate_private_key
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select, update

from bugclone_api.db.models import Approval
from bugclone_api.services._common import utcnow
from bugclone_domain.models.api import CapsuleManifestOut, SigningKeyOut
from bugclone_domain.models.capsule import CapsuleManifest

from .test_capsules_deletion import ARCHIVE, _build_capsule, _completed_run


async def _built(env, key: str = "cap") -> tuple[dict, str, str]:
    project, case, run_id = await _completed_run(env)
    capsule = (
        await env.client.post(
            f"/api/v1/runs/{run_id}/capsules", json={"idempotency_key": key}, headers=env.owner.headers
        )
    ).json()
    approval_id, artifact_id = await _build_capsule(env, project, capsule["id"], run_id, case["id"])
    return capsule, approval_id, artifact_id


async def _decide(env, approval_id: str, decision: str) -> None:
    approval = (await env.client.get(f"/api/v1/approvals/{approval_id}", headers=env.owner.headers)).json()
    decided = await env.client.post(
        f"/api/v1/approvals/{approval_id}/decide",
        json={"decision": decision, "reviewed_scope_hash": approval["scope_hash"]},
        headers=env.owner.headers,
    )
    assert decided.status_code == 200, decided.text


async def _capsule(env, capsule_id: str) -> dict:
    response = await env.client.get(f"/api/v1/capsules/{capsule_id}", headers=env.owner.headers)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.req("FR-36", "TH-11", "T-21")
@pytest.mark.security
async def test_approved_export_clears_the_pending_pointer_and_downloads_once(env, code) -> None:
    capsule, approval_id, artifact_id = await _built(env)
    assert (await _capsule(env, capsule["id"]))["pending_approval_id"] == approval_id
    await _decide(env, approval_id, "approve")
    approved = await _capsule(env, capsule["id"])
    assert approved["pending_approval_id"] is None and approved["artifact_id"] == artifact_id
    link = await env.client.post(f"/api/v1/artifacts/{artifact_id}/download-link", headers=env.owner.headers)
    assert link.status_code == 200, link.text
    assert link.json()["url"].startswith("/api/v1/artifacts/")
    url = urlparse(link.json()["url"])
    download = await env.client.get(url.path, params=parse_qs(url.query))
    assert download.status_code == 200 and download.content == ARCHIVE

    # The single-use approval is spent: the next link asks for a fresh approval of the same manifest.
    again = await env.client.post(f"/api/v1/artifacts/{artifact_id}/download-link", headers=env.owner.headers)
    assert again.status_code == 403 and code(again) == "APPROVAL_REQUIRED"
    renewed_id = again.json()["error"]["details"]["approval_id"]
    assert renewed_id != approval_id
    renewed = (await env.client.get(f"/api/v1/approvals/{renewed_id}", headers=env.owner.headers)).json()
    assert (renewed["approval_type"], renewed["status"]) == ("EXPORT_CAPSULE", "PENDING")
    assert (await _capsule(env, capsule["id"]))["pending_approval_id"] == renewed_id
    repeat = await env.client.post(f"/api/v1/artifacts/{artifact_id}/download-link", headers=env.owner.headers)
    assert repeat.json()["error"]["details"]["approval_id"] == renewed_id, "no second fresh approval"


@pytest.mark.req("FR-36", "TH-11")
@pytest.mark.security
async def test_rejected_export_is_a_clear_terminal_state(env, code) -> None:
    capsule, approval_id, artifact_id = await _built(env)
    await _decide(env, approval_id, "reject")
    rejected = await _capsule(env, capsule["id"])
    assert rejected["pending_approval_id"] is None and rejected["revoked"] is False
    link = await env.client.post(f"/api/v1/artifacts/{artifact_id}/download-link", headers=env.owner.headers)
    assert link.status_code == 403 and code(link) == "POLICY_DENIED"
    details = link.json()["error"]["details"]
    assert details["approval_id"] == approval_id and details["status"] == "REJECTED"
    assert "capsules" in details["remediation"]
    async with env.session() as session:
        pending = (await session.execute(select(Approval.id).where(Approval.status == "PENDING"))).all()
    assert pending == [], "a rejected export is never re-requested silently"


@pytest.mark.req("FR-36", "TH-11")
@pytest.mark.security
async def test_expired_export_approval_is_renewed_on_the_next_link(env, code) -> None:
    capsule, approval_id, artifact_id = await _built(env, key="expiring")
    async with env.tx() as session:
        await session.execute(update(Approval).where(Approval.id == approval_id).values(expires_at=utcnow()))
    assert (await _capsule(env, capsule["id"]))["pending_approval_id"] is None
    link = await env.client.post(f"/api/v1/artifacts/{artifact_id}/download-link", headers=env.owner.headers)
    assert link.status_code == 403 and code(link) == "APPROVAL_REQUIRED"
    fresh = link.json()["error"]["details"]["approval_id"]
    assert fresh != approval_id
    await _decide(env, fresh, "approve")
    ok = await env.client.post(f"/api/v1/artifacts/{artifact_id}/download-link", headers=env.owner.headers)
    assert ok.status_code == 200, ok.text


@pytest.mark.req("FR-36", "T-16")
async def test_manifest_route_answers_the_typed_manifest(env, code) -> None:
    project, case, run_id = await _completed_run(env)
    capsule = (
        await env.client.post(
            f"/api/v1/runs/{run_id}/capsules", json={"idempotency_key": "m"}, headers=env.owner.headers
        )
    ).json()
    unbuilt = await env.client.get(f"/api/v1/capsules/{capsule['id']}/manifest", headers=env.owner.headers)
    assert unbuilt.status_code == 409 and code(unbuilt) == "CONFLICT"
    await _build_capsule(env, project, capsule["id"], run_id, case["id"])
    response = await env.client.get(f"/api/v1/capsules/{capsule['id']}/manifest", headers=env.owner.headers)
    assert response.status_code == 200
    body = CapsuleManifestOut.model_validate(response.json())
    assert body.manifest.manifest_hash() == body.manifest_hash
    assert isinstance(body.manifest, CapsuleManifest) and body.manifest.capsule_id == capsule["id"]
    schema = (await env.client.get("/openapi.json")).json()
    ref = schema["paths"]["/api/v1/capsules/{capsule_id}/manifest"]["get"]["responses"]["200"]["content"]
    assert ref["application/json"]["schema"]["$ref"].endswith("/CapsuleManifestOut")


def _public_pem(private: Ed25519PrivateKey) -> bytes:
    return private.public_key().public_bytes(
        encoding=serialization.Encoding.PEM, format=serialization.PublicFormat.SubjectPublicKeyInfo
    )


def _key_dir(env) -> Path:
    path = Path(env.settings.home) / "keys"
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.mark.req("FR-36", "T-16")
@pytest.mark.security
async def test_signing_key_route_serves_only_the_public_half(env, code, monkeypatch) -> None:
    monkeypatch.delenv("BUGCLONE_CAPSULE_SIGNING_KEY_FILE", raising=False)
    missing = await env.client.get("/api/v1/capsules/signing-key", headers=env.owner.headers)
    assert missing.status_code == 503 and code(missing) == "BACKEND_UNAVAILABLE"
    details = missing.json()["error"]["details"]
    assert (
        details["file"] == "capsule-ed25519.pub.pem" and "BUGCLONE_CAPSULE_SIGNING_KEY_FILE" in details["remediation"]
    )
    assert str(env.settings.home) not in missing.text, "absolute deployment paths stay out of responses"

    private = Ed25519PrivateKey.generate()
    (_key_dir(env) / "capsule-ed25519.pub.pem").write_bytes(_public_pem(private))
    response = await env.client.get("/api/v1/capsules/signing-key", headers=env.owner.headers)
    assert response.status_code == 200, response.text
    key = SigningKeyOut.model_validate(response.json())
    raw = private.public_key().public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    assert key.fingerprint_sha256 == hashlib.sha256(raw).hexdigest()
    assert key.key_id == f"sha256:{key.fingerprint_sha256}" and key.algorithm == "ed25519"
    assert "PRIVATE" not in response.text
    loaded = serialization.load_pem_public_key(key.public_key_pem.encode("ascii"))
    assert loaded.public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw) == raw

    anonymous = await env.client.get("/api/v1/capsules/signing-key")
    assert anonymous.status_code == 401
    reader = await env.user("key-reader")
    assert (await env.client.get("/api/v1/capsules/signing-key", headers=reader.headers)).status_code == 200


@pytest.mark.req("FR-36", "T-16")
@pytest.mark.security
@pytest.mark.parametrize("content", ["private", "ec", "garbage", "huge"])
async def test_signing_key_route_never_serves_a_wrong_key(env, code, monkeypatch, content: str) -> None:
    monkeypatch.delenv("BUGCLONE_CAPSULE_SIGNING_KEY_FILE", raising=False)
    if content == "private":
        data = Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    elif content == "ec":
        data = (
            generate_private_key(SECP256R1())
            .public_key()
            .public_bytes(encoding=serialization.Encoding.PEM, format=serialization.PublicFormat.SubjectPublicKeyInfo)
        )
    elif content == "garbage":
        data = b"-----BEGIN PUBLIC KEY-----\nnot base64\n-----END PUBLIC KEY-----\n"
    else:
        data = b"A" * (64 * 1024)
    (_key_dir(env) / "capsule-ed25519.pub.pem").write_bytes(data)
    response = await env.client.get("/api/v1/capsules/signing-key", headers=env.owner.headers)
    assert response.status_code == 503 and code(response) == "BACKEND_UNAVAILABLE"
    assert "remediation" in response.json()["error"]["details"]
    assert "PRIVATE KEY" not in response.text


@pytest.mark.req("FR-36", "T-16")
async def test_signing_key_paths_follow_the_worker_settings(make_env, tmp_path, code) -> None:
    explicit_dir = tmp_path / "k"
    explicit_dir.mkdir()
    private = Ed25519PrivateKey.generate()
    (explicit_dir / "worker.pub.pem").write_bytes(_public_pem(private))
    async with make_env(capsule_signing_key_file=explicit_dir / "worker.pem") as env:
        response = await env.client.get("/api/v1/capsules/signing-key", headers=env.owner.headers)
        assert response.status_code == 200, response.text
    (explicit_dir / "only-public.pem").write_bytes(_public_pem(private))
    async with make_env(capsule_signing_public_key_file=explicit_dir / "only-public.pem") as env:
        again = await env.client.get("/api/v1/capsules/signing-key", headers=env.owner.headers)
        assert again.json()["key_id"] == response.json()["key_id"]


@pytest.mark.req("FR-36", "T-16")
async def test_signing_key_matches_what_the_orchestrator_signs_with(env, monkeypatch) -> None:
    signing = pytest.importorskip("bugclone_orchestrator.signing", reason="needs the orchestrator worker package")
    monkeypatch.delenv(signing.ENV_KEY_FILE, raising=False)
    worker_key = signing.signing_key(Path(env.settings.home))
    response = await env.client.get("/api/v1/capsules/signing-key", headers=env.owner.headers)
    assert response.status_code == 200, response.text
    assert response.json()["key_id"] == worker_key.key_id


@pytest.mark.req("FR-36", "TH-11")
@pytest.mark.security
async def test_two_capsules_of_one_run_keep_their_own_pending_export(env) -> None:
    project, case, run_id = await _completed_run(env)
    ids = []
    for key in ("cap-a", "cap-b"):
        capsule = (
            await env.client.post(
                f"/api/v1/runs/{run_id}/capsules", json={"idempotency_key": key}, headers=env.owner.headers
            )
        ).json()
        approval_id, _ = await _build_capsule(env, project, capsule["id"], run_id, case["id"])
        ids.append((capsule["id"], approval_id))
    assert ids[0][0] != ids[1][0]
    for capsule_id, approval_id in ids:
        approval = (await env.client.get(f"/api/v1/approvals/{approval_id}", headers=env.owner.headers)).json()
        assert approval["status"] == "PENDING", approval
        assert (await _capsule(env, capsule_id))["pending_approval_id"] == approval_id
