"""The whole product on the real Docker stack: compose up healthy, the demo flow from report to verified
fix through the SDK and the CLIs, the web and MCP front doors, and a teardown that leaves nothing.

Master §16.4 (demo), FR-48, T-13, T-17, T-18, T-30, NFR-13. Skips cleanly when Docker or the stack
images are not available; it never simulates a stack.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
pytestmark = [pytest.mark.docker, pytest.mark.e2e, pytest.mark.slow]

UP_TIMEOUT_S = 300
#: When set (``just evidence``), the test writes what it measured to this JSON file.
RECORD_ENV = "BUGCLONE_E2E_RECORD"
DEMO_TIMEOUT_S = 1800
MCP_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "bctest-e2e", "version": "0"},
    },
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _request(
    url: str, *, token: str | None = None, body: dict[str, Any] | None = None, follow: bool = True
) -> tuple[int, dict[str, str], str]:
    headers = {"Accept": "application/json, text/event-stream, text/html"}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if body is not None else "GET")
    opener = urllib.request.build_opener() if follow else urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=30) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read(1 << 20).decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read(1 << 16).decode("utf-8", "replace")


def _project_resources(docker: str, project: str) -> dict[str, list[str]]:
    """Every container, network and volume that belongs to the compose project or carries its name."""
    found: dict[str, list[str]] = {}
    label = f"label=com.docker.compose.project={project}"
    for kind, base in (("containers", ["ps", "-a"]), ("networks", ["network", "ls"]), ("volumes", ["volume", "ls"])):
        names: set[str] = set()
        for filt in (label, f"name={project}"):
            proc = subprocess.run(
                [docker, *base, "--filter", filt, "--format", "{{.Name}}" if kind != "containers" else "{{.Names}}"],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            )
            names.update(proc.stdout.split())
        found[kind] = sorted(names)
    return found


@pytest.mark.req("FR-48", "FR-26", "FR-36", "FR-37", "T-13", "T-17", "T-18", "T-30", "NFR-13")
def test_stack_runs_the_demo_from_report_to_verified_fix(
    docker_bin: str, scripts: tuple[ModuleType, ModuleType], short_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    stack_mod, demo_mod = scripts
    docker = docker_bin
    project = f"bctest-stack-{uuid.uuid4().hex[:10]}"
    stack = stack_mod.Stack(docker=docker, root=REPO_ROOT, project=project, ephemeral_ports=True, worker_id=project)
    missing = stack_mod.missing_images(stack)
    if missing:
        pytest.skip(f"stack images missing ({', '.join(missing)}); run `just build-images`")

    timings: dict[str, float] = {}
    record: dict[str, Any] = {"project": project, "timings_s": timings, "completed": False}
    torn_down = False
    try:
        started = time.monotonic()
        info = stack_mod.up(stack, home=short_home, timeout_s=UP_TIMEOUT_S)
        timings["compose_up_wait"] = time.monotonic() - started
        token = Path(info["token_file"]).read_text(encoding="utf-8").strip()
        api_url, web_url, mcp_url = info["api_url"], info["web_url"], info["mcp_url"]
        for url in (api_url, web_url, mcp_url):
            assert url.startswith("http://127.0.0.1:")
            assert int(url.split(":")[2].split("/")[0]) not in (7460, 7461, 7462)

        # --- front doors ------------------------------------------------------------------------
        code, _, body = _request(f"{api_url}/readyz")
        assert code == 200 and json.loads(body)["ready"] is True
        code, headers, _ = _request(f"{web_url}/", follow=False)
        assert code in (200, 307, 308), code
        if code != 200:
            assert headers["location"].startswith("/login")
        code, headers, body = _request(f"{web_url}/login")
        assert code == 200 and "text/html" in headers["content-type"] and "<html" in body.lower()
        assert headers.get("x-frame-options") == "DENY"
        code, _, _ = _request(mcp_url, body=MCP_INITIALIZE)
        assert code == 401  # MCP requires a token
        code, headers, body = _request(mcp_url, token=token, body=MCP_INITIALIZE)
        assert code == 200
        payload = next(line[5:] for line in body.splitlines() if line.startswith("data:")) if "data:" in body else body
        assert json.loads(payload)["result"]["serverInfo"]["name"] == "bugclone"
        assert headers.get("mcp-session-id")

        # --- the demo flow (SDK + CLIs only) ----------------------------------------------------
        options = demo_mod.DemoOptions(
            api_url=api_url,
            home=short_home,
            work_dir=short_home / "demo",
            approve_all=True,
            interactive=False,
            stack_project=project,
            timeout_s=DEMO_TIMEOUT_S,
        )
        started = time.monotonic()
        summary = asyncio.run(demo_mod.run_demo(options))
        timings["demo"] = time.monotonic() - started
        print(demo_mod.format_summary(summary))
        record["demo"] = summary.as_dict()

        assert summary.run_status == "COMPLETED"
        assert summary.verdict == "VERIFIED_REPRODUCTION"
        assert summary.total_replays >= 3 and summary.matched_replays == summary.total_replays
        assert summary.negative_control == "PASS"
        assert summary.final_rows is not None and summary.baseline_rows is not None
        assert 0 < summary.final_rows < summary.baseline_rows
        approved = [a.approval_type for a in summary.approvals]
        assert approved[0] == "LAUNCH_PLAN" and "EXPORT_CAPSULE" in approved
        assert all(a.scope_hash.startswith("sha256:") for a in summary.approvals)
        capsule = Path(summary.capsule_path)
        assert capsule.is_file() and capsule.stat().st_size == summary.capsule_bytes > 0
        assert summary.capsule_manifest_hash.startswith("sha256:")
        assert summary.capsule_signature_verified is True
        assert summary.offline_replay_verdict == "VERIFIED_REPRODUCTION"
        assert summary.offline_replay_matches_capsule is True
        assert summary.offline_negative_control == "PASS"
        assert summary.fix_verdict == "VERIFIED_ON_PATCH"

        # --- teardown leaves nothing -----------------------------------------------------------
        started = time.monotonic()
        result = stack_mod.down(stack, volumes=True)
        timings["compose_down"] = time.monotonic() - started
        torn_down = True
        assert result["volumes_removed"] is True
        assert stack_mod.leftover_resources(stack) == {"containers": [], "networks": [], "volumes": []}
        assert _project_resources(docker, project) == {"containers": [], "networks": [], "volumes": []}
        record["leftovers"] = {"containers": [], "networks": [], "volumes": []}
        record["completed"] = True
        with capsys.disabled():
            print("\n[e2e timings s] " + ", ".join(f"{k} {v:.1f}" for k, v in timings.items()))
    finally:
        if not torn_down:
            try:
                stack_mod.down(stack, volumes=True)
            except stack_mod.StackError as exc:
                print(f"cleanup of {project} failed: {exc}")
        target = os.environ.get(RECORD_ENV)
        if target:
            Path(target).write_text(json.dumps(record, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
