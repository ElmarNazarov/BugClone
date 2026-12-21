# SPDX-License-Identifier: Apache-2.0
"""Health, error envelope, request ids, security headers, CORS, body limits and metrics."""

from __future__ import annotations

import pytest

from bugclone_domain.enums import Scope


@pytest.mark.req("FR-46", "NFR-02")
async def test_healthz_is_served_with_and_without_prefix(env) -> None:
    for path in ("/healthz", "/api/v1/healthz"):
        response = await env.client.get(path)
        assert response.status_code == 200
        assert response.json()["status"] == "ok"


@pytest.mark.req("FR-46", "NFR-25")
async def test_readyz_hides_dependencies_from_anonymous_callers(env) -> None:
    anonymous = await env.client.get("/readyz")
    assert anonymous.status_code == 200
    assert anonymous.json() == {"ready": True, "dependencies": {}}
    operator = await env.client.get("/api/v1/readyz", headers=env.owner.headers)
    deps = operator.json()["dependencies"]
    assert deps["database"] is True and deps["migrations"] is True and deps["artifact_store"] is True


@pytest.mark.req("FR-40", "NFR-28")
async def test_errors_use_the_envelope_with_request_id(env, code) -> None:
    missing_auth = await env.client.get("/api/v1/me", headers={"X-Request-ID": "req-123"})
    assert missing_auth.status_code == 401
    assert code(missing_auth) == "UNAUTHENTICATED"
    assert missing_auth.json()["error"]["request_id"] == "req-123"
    assert missing_auth.headers["x-request-id"] == "req-123"
    assert missing_auth.headers["www-authenticate"] == "Bearer"

    unknown_route = await env.client.get("/api/v1/does-not-exist", headers=env.owner.headers)
    assert unknown_route.status_code == 404
    assert code(unknown_route) == "NOT_FOUND"

    generated = await env.client.get("/api/v1/me", headers={"X-Request-ID": "bad id with spaces"})
    assert generated.headers["x-request-id"] != "bad id with spaces"
    assert len(generated.headers["x-request-id"]) == 36


@pytest.mark.req("FR-40", "TH-13")
async def test_validation_errors_do_not_echo_input_values(env, code) -> None:
    secret = "AKIAABCDEFGHIJKLMNOP-super-secret"
    response = await env.client.post("/api/v1/projects", json={"name": "x", "slug": secret}, headers=env.owner.headers)
    assert response.status_code == 422
    assert code(response) == "VALIDATION_FAILED"
    assert secret not in response.text
    assert response.json()["error"]["details"]["errors"][0]["loc"][-1] == "slug"


@pytest.mark.req("NFR-25", "TH-15")
async def test_security_headers_and_cors(env) -> None:
    response = await env.client.get("/api/v1/healthz")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"

    preflight = await env.client.options(
        "/api/v1/projects",
        headers={"Origin": "http://127.0.0.1:7461", "Access-Control-Request-Method": "POST"},
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "http://127.0.0.1:7461"
    evil = await env.client.options(
        "/api/v1/projects",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"},
    )
    assert "access-control-allow-origin" not in evil.headers


@pytest.mark.req("NFR-08", "TH-06")
async def test_oversized_json_body_is_rejected(env, code) -> None:
    payload = {"name": "x" * (env.settings.max_json_body_bytes + 10)}
    response = await env.client.post("/api/v1/projects", json=payload, headers=env.owner.headers)
    assert response.status_code == 413
    assert code(response) == "PAYLOAD_TOO_LARGE"


@pytest.mark.req("NFR-16", "FR-46")
async def test_metrics_require_operator_and_use_route_templates(env, code) -> None:
    anonymous = await env.client.get("/metrics")
    assert anonymous.status_code == 401
    project = await env.create_project()
    await env.client.get(f"/api/v1/projects/{project['id']}", headers=env.owner.headers)
    developer = await env.user("dev", scopes=frozenset({Scope.CASE_READ}))
    forbidden = await env.client.get("/metrics", headers=developer.headers)
    assert forbidden.status_code == 403
    response = await env.client.get("/metrics", headers=env.owner.headers)
    assert response.status_code == 200
    body = response.text
    assert 'route="/api/v1/projects/{project_id}"' in body
    assert project["id"] not in body
    assert "bugclone_outbox_pending" in body
    assert 'bugclone_runs_in_progress{status="QUEUED"}' in body
