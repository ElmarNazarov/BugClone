# SPDX-License-Identifier: Apache-2.0
"""OIDC bearer tokens via JWKS and per-principal / per-client rate limiting (FR-47, TH-15, NFR-25)."""

from __future__ import annotations

import time
from typing import Any

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from bugclone_api import auth

ISSUER = "https://idp.example.test/realms/bugclone"
AUDIENCE = "bugclone-api"
JWKS_URL = "https://idp.example.test/realms/bugclone/jwks"


@pytest.fixture
def signing_keys() -> dict[str, Any]:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key(), as_dict=True)
    jwk.update({"kid": "k1", "use": "sig", "alg": "RS256"})
    return {"private": private, "other": other, "jwks": {"keys": [jwk]}}


@pytest.fixture
def oidc_cache(monkeypatch: pytest.MonkeyPatch, signing_keys: dict[str, Any]) -> dict[str, int]:
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        assert str(request.url) == JWKS_URL
        return httpx.Response(200, json=signing_keys["jwks"])

    cache = auth.JwksCache(JWKS_URL, 300, transport=httpx.MockTransport(handler))
    monkeypatch.setitem(auth._jwks_caches, JWKS_URL, cache)
    return calls


def _token(key: Any, **overrides: Any) -> str:
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": "alice", "iat": now, "exp": now + 300, "name": "Alice"}
    claims.update(overrides)
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})


OIDC = {"oidc_issuer": ISSUER, "oidc_audience": AUDIENCE, "oidc_jwks_url": JWKS_URL}


@pytest.mark.req("FR-47", "TH-15")
@pytest.mark.security
async def test_oidc_tokens_are_verified_against_jwks(make_env, signing_keys, oidc_cache, code) -> None:
    async with make_env(**OIDC, oidc_operator_subjects=["ops-bob"]) as env:
        good = _token(signing_keys["private"])
        me = await env.client.get("/api/v1/me", headers={"Authorization": f"Bearer {good}"})
        assert me.status_code == 200, me.text
        assert me.json()["auth_method"] == "oidc"
        assert me.json()["display_name"] == "Alice"
        principal_id = me.json()["id"]
        again = await env.client.get("/api/v1/me", headers={"Authorization": f"Bearer {good}"})
        assert again.json()["id"] == principal_id
        assert oidc_cache["count"] == 1

        for bad in (
            _token(signing_keys["other"]),
            _token(signing_keys["private"], aud="someone-else"),
            _token(signing_keys["private"], iss="https://evil.example.test"),
            _token(signing_keys["private"], exp=int(time.time()) - 600),
        ):
            response = await env.client.get("/api/v1/me", headers={"Authorization": f"Bearer {bad}"})
            assert response.status_code == 401
            assert code(response) == "UNAUTHENTICATED"

        unsigned = jwt.encode({"iss": ISSUER, "aud": AUDIENCE, "sub": "x"}, key=None, algorithm="none")
        assert (await env.client.get("/api/v1/me", headers={"Authorization": f"Bearer {unsigned}"})).status_code == 401

        project = await env.create_project("Team")
        hidden = await env.client.get(f"/api/v1/projects/{project['id']}", headers={"Authorization": f"Bearer {good}"})
        assert hidden.status_code == 404

        operator = _token(signing_keys["private"], sub="ops-bob")
        workers = await env.client.get("/api/v1/admin/workers", headers={"Authorization": f"Bearer {operator}"})
        assert workers.status_code == 200
        plain = await env.client.get("/api/v1/admin/workers", headers={"Authorization": f"Bearer {good}"})
        assert plain.status_code == 403


@pytest.mark.req("NFR-02", "TH-15")
@pytest.mark.security
async def test_per_principal_rate_limit_returns_429_with_retry_after(make_env, code) -> None:
    async with make_env(rate_limit_per_second=0.01, rate_limit_burst=3) as env:
        statuses = [(await env.client.get("/api/v1/me", headers=env.owner.headers)).status_code for _ in range(4)]
        assert statuses[:3] == [200, 200, 200]
        limited = await env.client.get("/api/v1/me", headers=env.owner.headers)
        assert limited.status_code == 429
        assert code(limited) == "QUOTA_EXCEEDED"
        assert int(limited.headers["retry-after"]) >= 1
        other = await env.user("other")
        assert (await env.client.get("/api/v1/me", headers=other.headers)).status_code == 200


@pytest.mark.req("TH-15", "NFR-25")
@pytest.mark.security
async def test_repeated_auth_failures_are_throttled_per_client(make_env, code) -> None:
    async with make_env(auth_failure_burst=2) as env:
        bad = {"Authorization": "Bearer bct_" + "y" * 43}
        first = [(await env.client.get("/api/v1/me", headers=bad)).status_code for _ in range(2)]
        assert first == [401, 401]
        throttled = await env.client.get("/api/v1/me", headers=bad)
        assert throttled.status_code == 429
        assert code(throttled) == "QUOTA_EXCEEDED"


@pytest.mark.req("FR-47", "TH-15")
@pytest.mark.security
def test_symmetric_or_none_oidc_algorithms_are_rejected(tmp_path) -> None:
    from pydantic import ValidationError

    from bugclone_api.settings import Settings

    for algorithms in (["HS256"], ["none"], ["RS256", "HS512"], []):
        with pytest.raises(ValidationError):
            Settings(home=tmp_path, oidc_algorithms=algorithms)
    assert Settings(home=tmp_path, oidc_algorithms="RS256,ES256").oidc_algorithms == ["RS256", "ES256"]
