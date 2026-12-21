# SPDX-License-Identifier: Apache-2.0
"""Streamable HTTP transport on real ephemeral loopback ports: bearer auth, Origin/Host checks, body limits,
session binding, output truncation and a complete tool flow with the official SDK client (FR-41, TH-15)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.client.streamable_http import streamable_http_client
from pydantic import AnyUrl

from bugclone_mcp.backend import Backend
from bugclone_mcp.config import HttpSettings, OutputLimits, ServerConfig
from bugclone_mcp.http_transport import McpHttpApp
from mcp import ClientSession, types

from .conftest import PLAN, ApiEnv
from .servers import LiveApi, UvicornThread, bind_loopback, start_api

MAX_OUTPUT = 4096
INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
}
ACCEPT = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture(scope="module")
def live(tmp_path_factory: pytest.TempPathFactory, template_db: Path) -> Iterator[tuple[LiveApi, str]]:
    root = tmp_path_factory.mktemp("mcp-http")
    api = start_api(root / "api", template_db)
    sock = bind_loopback()
    port = sock.getsockname()[1]
    config = ServerConfig(
        api_url=api.url, home=root / "mcp-home", limits=OutputLimits(max_output_bytes=MAX_OUTPUT)
    ).with_http(port=port, max_body_bytes=64 * 1024, auth_failure_burst=1000)
    mcp_server = UvicornThread(McpHttpApp(Backend(config), config.http), sock)
    mcp_server.start()
    try:
        yield api, f"http://127.0.0.1:{port}"
    finally:
        mcp_server.stop()
        api.server.stop()


@asynccontextmanager
async def sdk_session(base: str, token: str) -> AsyncIterator[ClientSession]:
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30) as http:
        async with streamable_http_client(f"{base}/mcp", http_client=http) as (read, write, _session_id):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


@pytest.mark.req("FR-41", "TH-15", "NFR-25")
@pytest.mark.security
def test_requests_without_valid_bearer_token_are_rejected(live: tuple[LiveApi, str]) -> None:
    _api, base = live
    with httpx.Client(base_url=base, timeout=30) as client:
        missing = client.post("/mcp", json=INIT, headers=ACCEPT)
        assert missing.status_code == 401
        assert missing.headers["www-authenticate"].startswith('Bearer realm="bugclone"')
        assert missing.json()["error"]["code"] == "UNAUTHENTICATED"
        for token in ("not-a-token", "bct_" + "q" * 43, "a.b.c"):
            denied = client.post("/mcp", json=INIT, headers={**ACCEPT, "Authorization": f"Bearer {token}"})
            assert denied.status_code == 401, token
            assert token not in denied.text
        basic = client.post("/mcp", json=INIT, headers={**ACCEPT, "Authorization": "Basic dXNlcjpwYXNz"})
        assert basic.status_code == 401
        assert client.get("/healthz").json() == {"status": "ok"}
        assert client.get("/other").status_code == 404


@pytest.mark.req("FR-41", "TH-15", "NFR-25")
@pytest.mark.security
def test_foreign_origin_and_host_are_rejected_before_authentication(live: tuple[LiveApi, str]) -> None:
    api, base = live
    auth = {"Authorization": f"Bearer {api.user_token}"}
    with httpx.Client(base_url=base, timeout=30) as client:
        evil = client.post("/mcp", json=INIT, headers={**ACCEPT, **auth, "Origin": "https://evil.example"})
        assert evil.status_code == 403
        null = client.post("/mcp", json=INIT, headers={**ACCEPT, **auth, "Origin": "null"})
        assert null.status_code == 403
        rebinding = client.post("/mcp", json=INIT, headers={**ACCEPT, **auth, "Host": "attacker.example"})
        assert rebinding.status_code == 421
        own = client.post("/mcp", json=INIT, headers={**ACCEPT, **auth, "Origin": base})
        assert own.status_code == 200, own.text
        too_big = client.post("/mcp", content=b'{"x":"' + b"a" * (80 * 1024) + b'"}', headers={**ACCEPT, **auth})
        assert too_big.status_code == 413


@pytest.mark.req("FR-41", "G-06", "T-21")
async def test_complete_tool_flow_over_streamable_http_with_truncation(live: tuple[LiveApi, str]) -> None:
    api, base = live
    async with sdk_session(base, api.user_token) as session:
        tools = (await session.list_tools()).tools
        assert any(t.name == "bugclone_start_run" for t in tools)
        created = await session.call_tool(
            "bugclone_create_case",
            {
                "project_id": api.project_id,
                "title": "Long description case",
                "description": "evidence line " * 1300,
                "idempotency_key": "http-case-0001",
            },
        )
        assert created.isError is False, created.content
        case_id = created.structuredContent["case_id"]  # type: ignore[index]

        fetched = await session.call_tool("bugclone_get_case", {"case_id": case_id})
        body = fetched.structuredContent
        assert fetched.isError is False and body is not None
        assert body["truncated"] is True
        assert body["truncation"]["full_resource"] == f"bugclone://cases/{case_id}/spec"
        assert len(json.dumps(body, separators=(",", ":")).encode()) <= MAX_OUTPUT
        assert "truncated" in body["case"]["description"]

        plan = await session.call_tool(
            "bugclone_submit_plan", {"case_id": case_id, "plan": {**PLAN, "case_id": case_id}}
        )
        assert plan.isError is False and plan.structuredContent["outcome"] == "approval_required"  # type: ignore[index]
        run = await session.call_tool(
            "bugclone_start_run", {"case_id": case_id, "approved_spec_id": "plan-1", "idempotency_key": "http-run-0001"}
        )
        assert run.structuredContent["outcome"] == "approval_required"  # type: ignore[index]

        spec = await session.read_resource(AnyUrl(f"bugclone://cases/{case_id}/spec"))
        content = spec.contents[0]
        assert isinstance(content, types.TextResourceContents)
        assert json.loads(content.text)["data"]["id"] == case_id
        ui = await session.read_resource(AnyUrl("ui://bugclone/run-status.html"))
        assert ui.contents[0].mimeType == "text/html;profile=mcp-app"


@pytest.mark.req("FR-41", "T-01", "TH-15")
@pytest.mark.security
def test_sessions_are_bound_to_the_authenticated_principal(live: tuple[LiveApi, str]) -> None:
    api, base = live
    with httpx.Client(base_url=base, timeout=30) as client:
        opened = client.post("/mcp", json=INIT, headers={**ACCEPT, "Authorization": f"Bearer {api.user_token}"})
        assert opened.status_code == 200
        session_id = opened.headers["mcp-session-id"]
        hijack = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            headers={
                **ACCEPT,
                "Authorization": f"Bearer {api.owner_token}",
                "mcp-session-id": session_id,
                "mcp-protocol-version": "2025-06-18",
            },
        )
        assert hijack.status_code == 404


# ------------------------------------------------------------------------------------------ ASGI-level checks
def _asgi_app(api: ApiEnv, **http: Any) -> McpHttpApp:
    settings = HttpSettings(port=7462, json_response=True, **http)
    return McpHttpApp(api.backend(), settings)


@pytest.mark.req("FR-41", "TH-15", "NFR-25")
@pytest.mark.security
async def test_bootstrap_token_is_refused_from_non_loopback_clients(api: ApiEnv) -> None:
    user = await api.user("remote-dev")
    app = _asgi_app(api)
    async with app.lifespan():
        remote = httpx.ASGITransport(app=app, client=("10.20.30.40", 5000))
        async with httpx.AsyncClient(transport=remote, base_url="http://127.0.0.1:7462") as client:
            bootstrap = await client.post("/mcp", json=INIT, headers={**ACCEPT, **api.owner.headers})
            assert bootstrap.status_code == 403
            assert api.owner.token not in bootstrap.text
            scoped = await client.post("/mcp", json=INIT, headers={**ACCEPT, **user.headers})
            assert scoped.status_code == 200, scoped.text
            assert scoped.json()["result"]["serverInfo"]["name"] == "bugclone"
        local = httpx.ASGITransport(app=app, client=("127.0.0.1", 5000))
        async with httpx.AsyncClient(transport=local, base_url="http://127.0.0.1:7462") as client:
            allowed = await client.post("/mcp", json=INIT, headers={**ACCEPT, **api.owner.headers})
            assert allowed.status_code == 200


@pytest.mark.req("TH-15", "NFR-25")
@pytest.mark.security
async def test_repeated_authentication_failures_are_throttled(api: ApiEnv) -> None:
    app = _asgi_app(api, auth_failure_burst=3)
    async with app.lifespan():
        transport = httpx.ASGITransport(app=app, client=("10.0.0.9", 5000))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:7462") as client:
            for _ in range(3):
                bad = await client.post(
                    "/mcp", json=INIT, headers={**ACCEPT, "Authorization": "Bearer bct_" + "w" * 43}
                )
                assert bad.status_code == 401
            throttled = await client.post("/mcp", json=INIT, headers={**ACCEPT, **api.owner.headers})
            assert throttled.status_code == 429
            assert int(throttled.headers["retry-after"]) >= 1


@pytest.mark.req("FR-41", "TH-15")
async def test_protected_resource_metadata_is_served_when_oidc_is_configured(api: ApiEnv) -> None:
    app = _asgi_app(
        api, public_url="https://bugs.example.test", authorization_servers=("https://idp.example.test/realms/x",)
    )
    async with app.lifespan():
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 5000))
        async with httpx.AsyncClient(transport=transport, base_url="https://bugs.example.test") as client:
            meta = await client.get("/.well-known/oauth-protected-resource/mcp")
            assert meta.status_code == 200
            assert meta.json()["resource"] == "https://bugs.example.test/mcp"
            assert meta.json()["authorization_servers"] == ["https://idp.example.test/realms/x"]
            challenge = await client.post("/mcp", json=INIT, headers=ACCEPT)
            assert challenge.status_code == 401
            assert (
                'resource_metadata="https://bugs.example.test/.well-known/oauth-protected-resource/mcp"'
                in (challenge.headers["www-authenticate"])
            )
