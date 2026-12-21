# SPDX-License-Identifier: Apache-2.0
"""stdio transport: ``python -m bugclone_mcp serve --transport stdio`` spawned as a subprocess and driven by the
official MCP client against a live API on an ephemeral port (FR-41, §10.4 "stdout reserved for protocol")."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from mcp.client.stdio import get_default_environment, stdio_client

from mcp import ClientSession, StdioServerParameters

from .servers import LiveApi, start_api

SERVE = ["-m", "bugclone_mcp", "serve", "--transport", "stdio"]


@pytest.fixture(scope="module")
def live_api(tmp_path_factory: pytest.TempPathFactory, template_db: Path) -> Iterator[LiveApi]:
    api = start_api(tmp_path_factory.mktemp("mcp-stdio") / "api", template_db)
    try:
        yield api
    finally:
        api.server.stop()


def _env(api: LiveApi, home: Path, token: str | None) -> dict[str, str]:
    env = {k: v for k, v in get_default_environment().items() if not k.startswith("BUGCLONE_")}
    for key in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "VIRTUAL_ENV"):
        if key in os.environ:
            env[key] = os.environ[key]
    env["BUGCLONE_API_URL"] = api.url
    env["BUGCLONE_HOME"] = str(home)
    env["PYTHONUNBUFFERED"] = "1"
    if token:
        env["BUGCLONE_TOKEN"] = token
    return env


@pytest.mark.req("FR-41", "G-06")
async def test_stdio_server_runs_a_case_flow_with_the_official_client(live_api: LiveApi, tmp_path: Path) -> None:
    params = StdioServerParameters(
        command=sys.executable, args=SERVE, env=_env(live_api, tmp_path, live_api.user_token)
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        init = await session.initialize()
        assert init.serverInfo.name == "bugclone"
        assert init.instructions and "untrusted" in init.instructions
        created = await session.call_tool(
            "bugclone_create_case",
            {"project_id": live_api.project_id, "title": "stdio case", "idempotency_key": "stdio-case-0001"},
        )
        assert created.isError is False, created.content
        case_id = created.structuredContent["case_id"]  # type: ignore[index]
        started = await session.call_tool(
            "bugclone_start_run", {"case_id": case_id, "idempotency_key": "stdio-run-0001"}
        )
        assert started.isError is False, started.content
        run_id = started.structuredContent["run"]["run_id"]  # type: ignore[index]
        status = await session.call_tool("bugclone_get_run", {"run_id": run_id})
        assert status.structuredContent["run"]["status"] == "QUEUED"  # type: ignore[index]
        prompts = await session.list_prompts()
        assert len(prompts.prompts) == 3


@pytest.mark.req("FR-41")
async def test_stdio_server_reads_the_token_file_from_bugclone_home(live_api: LiveApi, tmp_path: Path) -> None:
    (tmp_path / "token").write_text(live_api.user_token + "\n", encoding="utf-8")
    params = StdioServerParameters(command=sys.executable, args=SERVE, env=_env(live_api, tmp_path, None))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        projects = await session.call_tool("bugclone_list_projects", {})
        assert projects.isError is False
        assert [p["id"] for p in projects.structuredContent["items"]] == [live_api.project_id]  # type: ignore[index]


@pytest.mark.req("FR-41", "NFR-25")
def test_stdout_carries_only_protocol_messages_and_logs_go_to_stderr(live_api: LiveApi, tmp_path: Path) -> None:
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "t", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "bugclone_list_projects", "arguments": {}},
        },
    ]
    proc = subprocess.Popen(
        [sys.executable, *SERVE, "--log-level", "debug"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=_env(live_api, tmp_path, live_api.user_token),
    )
    watchdog = threading.Timer(120, proc.kill)
    watchdog.start()
    try:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write("".join(json.dumps(r) + "\n" for r in requests))
        proc.stdin.flush()
        lines = [proc.stdout.readline(), proc.stdout.readline()]
        rest, stderr = proc.communicate(timeout=60)
    finally:
        watchdog.cancel()
        if proc.poll() is None:
            proc.kill()
    assert not rest.strip(), rest
    messages = [json.loads(line) for line in lines]
    assert all(m.get("jsonrpc") == "2.0" for m in messages)
    assert messages[0]["id"] == 1 and messages[1]["id"] == 2
    assert messages[1]["result"]["isError"] is False
    assert live_api.user_token not in "".join(lines)
    assert live_api.user_token not in stderr
