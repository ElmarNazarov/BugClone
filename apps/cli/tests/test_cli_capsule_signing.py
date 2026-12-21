# SPDX-License-Identifier: Apache-2.0
"""Capsule commands of contracts 0.11: the deployment signing key, Ed25519 signature verification (offline with a
pinned key, or of a stored capsule by id) and local replay of workspace-snapshot capsules (``--source DIR``,
``--allow-dependency-egress``). The orchestrator is replaced by a double; signatures are made by the real signer.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from bugclone_domain.enums import ExitCode
from bugclone_domain.enums import Verdict as _Verdict


# ------------------------------------------------------------------------------------------- signatures
@pytest.fixture(scope="module")
def keypair() -> tuple[bytes, bytes]:
    signing = pytest.importorskip("bugclone_capsule.signing", reason="bugclone-capsule (the signer) not installed")
    pytest.importorskip("cryptography", reason="cryptography is needed to sign and verify capsules")
    return signing.generate_signing_keypair()  # type: ignore[no-any-return]


def _key_payload(public_pem: bytes) -> dict[str, Any]:
    from bugclone_capsule.signing import public_key_fingerprint

    fingerprint = public_key_fingerprint(public_pem).split(":", 1)[1]
    return {
        "key_id": f"sha256:{fingerprint}",
        "algorithm": "ed25519",
        "public_key_pem": public_pem.decode("ascii"),
        "fingerprint_sha256": fingerprint,
    }


@pytest.fixture
def signed_bcz(tmp_path: Path, keypair: tuple[bytes, bytes]) -> tuple[Path, dict[str, Any]]:
    from bugclone_capsule import CapsuleSigningKey, build_capsule, write_bcz

    from .conftest import make_capsule_inputs

    private_pem, public_pem = keypair
    key = _key_payload(public_pem)
    folder = tmp_path / "signed-src"
    build_capsule(
        out_dir=folder,
        inputs=make_capsule_inputs(),
        signing=CapsuleSigningKey(private_key_pem=private_pem, key_id=key["key_id"]),
    )
    out = tmp_path / "signed.bcz"
    write_bcz(folder, out)
    return out, key


@pytest.mark.req("TH-12", "FR-36")
def test_signing_key_is_shown_and_pinned_to_a_file(
    cli: Any, api: respx.MockRouter, tmp_path: Path, keypair: tuple[bytes, bytes], as_json: Any
) -> None:
    key = _key_payload(keypair[1])
    api.get("/capsules/signing-key").mock(return_value=httpx.Response(200, json=key))
    pinned = tmp_path / "key.json"
    result = cli("capsule", "signing-key", "--output", str(pinned), "--json")
    assert result.exit_code == 0, result.stderr
    assert as_json(result)["key_id"] == key["key_id"]
    assert json.loads(pinned.read_text(encoding="utf-8"))["fingerprint_sha256"] == key["fingerprint_sha256"]
    refused = cli("capsule", "signing-key", "--output", str(pinned))
    assert refused.exit_code == ExitCode.INFRA_OR_CONFIG


@pytest.mark.req("TH-12", "FR-36")
def test_signing_key_with_a_wrong_fingerprint_is_an_integrity_error(
    cli: Any, api: respx.MockRouter, keypair: tuple[bytes, bytes]
) -> None:
    key = {**_key_payload(keypair[1]), "key_id": "sha256:" + "0" * 64, "fingerprint_sha256": "0" * 64}
    api.get("/capsules/signing-key").mock(return_value=httpx.Response(200, json=key))
    result = cli("capsule", "signing-key")
    assert result.exit_code == ExitCode.DENIED
    assert "inconsistent signing key" in result.stderr


@pytest.mark.req("TH-12", "FR-36")
def test_verify_signature_offline_with_a_pinned_key(
    cli: Any, api: respx.MockRouter, tmp_path: Path, signed_bcz: tuple[Path, dict[str, Any]], as_json: Any
) -> None:
    bcz, key = signed_bcz
    pinned = tmp_path / "key.json"
    pinned.write_text(json.dumps(key), encoding="utf-8")
    fetched = api.get("/capsules/signing-key")
    result = cli("capsule", "verify-signature", str(bcz), "--key", str(pinned), "--json")
    assert result.exit_code == 0, result.stderr
    data = as_json(result)
    assert (data["valid"], data["reason"], data["key_id"]) == (True, "verified", key["key_id"])
    assert not fetched.called  # offline: the pinned key is used


@pytest.mark.req("TH-12", "FR-36")
def test_verify_signature_rejects_an_unsigned_capsule_and_another_key(
    cli: Any,
    api: respx.MockRouter,
    tmp_path: Path,
    capsule_bcz: Path,
    signed_bcz: tuple[Path, dict[str, Any]],
    as_json: Any,
) -> None:
    from bugclone_capsule.signing import generate_signing_keypair

    bcz, key = signed_bcz
    api.get("/capsules/signing-key").mock(return_value=httpx.Response(200, json=key))
    unsigned = cli("capsule", "verify-signature", str(capsule_bcz), "--json")
    assert unsigned.exit_code == ExitCode.DENIED
    assert as_json(unsigned)["reason"] == "unsigned"
    other = tmp_path / "other.pem"
    other.write_bytes(generate_signing_keypair()[1])
    mismatch = cli("capsule", "verify-signature", str(bcz), "--key", str(other), "--json")
    assert mismatch.exit_code == ExitCode.DENIED
    assert as_json(mismatch)["reason"] == "key_mismatch"
    wrong_hash = cli("capsule", "verify-signature", str(bcz), "--manifest-hash", "sha256:" + "0" * 64, "--json")
    assert wrong_hash.exit_code == ExitCode.DENIED
    assert as_json(wrong_hash)["reason"] == "hash_mismatch"


@pytest.mark.req("TH-12", "FR-36")
def test_verify_signature_of_a_stored_capsule_by_id(
    cli: Any, api: respx.MockRouter, payloads: Any, signed_bcz: tuple[Path, dict[str, Any]], as_json: Any
) -> None:
    import zipfile

    bcz, key = signed_bcz
    with zipfile.ZipFile(bcz) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    from bugclone_sdk.signing import manifest_hash

    digest = manifest_hash(manifest)
    api.get("/capsules/cap1").mock(return_value=httpx.Response(200, json={**payloads.capsule, "manifest_hash": digest}))
    api.get("/capsules/cap1/manifest").mock(
        return_value=httpx.Response(200, json={"manifest_hash": digest, "manifest": manifest})
    )
    api.get("/capsules/signing-key").mock(return_value=httpx.Response(200, json=key))
    result = cli("capsule", "verify-signature", "cap1", "--json")
    assert result.exit_code == 0, result.stderr
    assert as_json(result)["manifest_hash"] == digest


# ------------------------------------------------------------------------------------------- local replay
def _fake_orchestrator(monkeypatch: pytest.MonkeyPatch, replay: Any) -> None:
    fake = types.ModuleType("bugclone_orchestrator")
    fake.replay_capsule = replay  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "bugclone_orchestrator", fake)


@pytest.mark.req("FR-37", "NFR-17")
def test_local_replay_passes_the_source_directory_and_egress_consent(
    cli: Any, capsule_bcz: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, as_json: Any
) -> None:
    seen: dict[str, Any] = {}

    def replay_capsule(
        path: Path,
        *,
        repetitions: int | None = None,
        home: Path | None = None,
        source: Path | None = None,
        allow_dependency_egress: bool = False,
    ) -> dict[str, Any]:
        seen.update(source=source, allow_dependency_egress=allow_dependency_egress)
        return {
            "status": "COMPLETED",
            "verdict": _Verdict.VERIFIED_REPRODUCTION.value,
            "source": str(source),
            "source_verified": True,
        }

    _fake_orchestrator(monkeypatch, replay_capsule)
    src = tmp_path / "app-src"
    src.mkdir()
    result = cli("replay", str(capsule_bcz), "--source", str(src), "--allow-dependency-egress", "--json")
    assert result.exit_code == ExitCode.DEFECT_REPRODUCED, result.stderr
    assert seen == {"source": src.resolve(), "allow_dependency_egress": True}
    assert "dependency egress allowed" in result.stderr
    plain = cli("replay", str(capsule_bcz), "--json")
    assert plain.exit_code == ExitCode.DEFECT_REPRODUCED
    assert seen == {"source": None, "allow_dependency_egress": False}


@pytest.mark.req("FR-37", "NFR-17")
def test_local_replay_refuses_options_it_cannot_honour(
    cli: Any, capsule_bcz: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Path] = []

    def old_replay(path: Path, *, repetitions: int | None = None) -> dict[str, Any]:
        calls.append(path)
        return {"status": "COMPLETED", "verdict": "VERIFIED_REPRODUCTION"}

    _fake_orchestrator(monkeypatch, old_replay)
    src = tmp_path / "app-src"
    src.mkdir()
    unsupported = cli("replay", str(capsule_bcz), "--source", str(src))
    assert unsupported.exit_code == ExitCode.INFRA_OR_CONFIG and "--source" in unsupported.stderr
    missing = cli("replay", str(capsule_bcz), "--source", str(tmp_path / "nope"))
    assert missing.exit_code == ExitCode.INFRA_OR_CONFIG and "not a directory" in missing.stderr
    server = cli("replay", "cap-remote", "--allow-dependency-egress")
    assert server.exit_code == ExitCode.INFRA_OR_CONFIG and "local replays only" in server.stderr
    assert calls == []


@pytest.mark.req("FR-37", "NFR-17")
def test_local_replay_reports_a_blocked_source_requirement(
    cli: Any, capsule_bcz: Path, monkeypatch: pytest.MonkeyPatch, as_json: Any
) -> None:
    def replay_capsule(path: Path, *, source: Path | None = None) -> dict[str, Any]:
        return {
            "status": "FAILED",
            "blocked": True,
            "error_code": "SOURCE_REQUIRED",
            "message": "this workspace-snapshot capsule carries no source archive",
            "remediation": "pass --source DIR with the snapshotted workspace",
        }

    _fake_orchestrator(monkeypatch, replay_capsule)
    result = cli("replay", str(capsule_bcz), "--json")
    assert result.exit_code != 0
    assert "replay blocked: this workspace-snapshot capsule carries no source archive" in result.stderr
    assert "remediation: pass --source DIR" in result.stderr
    assert as_json(result)["result"]["error_code"] == "SOURCE_REQUIRED"
