# SPDX-License-Identifier: Apache-2.0
"""The whole product on the real Docker stack: compose up healthy, the web and MCP front doors, the demo
cases from report to verified fix through the SDK and the CLIs, and a teardown that leaves nothing.

FR-48 asks for at least three end-to-end demo cases; Master §17 names them: UI + API + PostgreSQL
(``demo-order-system``), API only (``demo-api``) and data only (``demo-data-only``). The fourth case,
``warehouse-crm``, needs tokens for its synthetic role accounts, which the orchestrator mints after
every fixture load; until that is in the worker image the case is skipped with that reason.

Master §16.4 (demo), §17, FR-48, T-13, T-17, T-18, T-30, NFR-13. Skips cleanly when Docker or the
stack images are not available; it never simulates a stack.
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
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
pytestmark = [pytest.mark.docker, pytest.mark.e2e, pytest.mark.slow]

UP_TIMEOUT_S = 300
#: When set (``just evidence``), the module writes what it measured to this JSON file.
RECORD_ENV = "BUGCLONE_E2E_RECORD"
#: Per-case limits. The first ``demo-api`` build tries ``npm ci`` offline before it asks for
#: dependency egress, which takes minutes on a host without a cached layer.
DEMO_TIMEOUT_S = {"demo-order-system": 1800, "demo-api": 3600, "demo-data-only": 1800, "warehouse-crm": 1800}
#: The three cases of Master §17 first, then the role-token case.
DEMO_CASES = ("demo-order-system", "demo-api", "demo-data-only", "warehouse-crm")
#: warehouse-crm's trigger predicate cannot see the stored ``allocated_quantity`` (the predicate language
#: has no aggregate filtered by status), so the dataset negative control may keep an order whose stored
#: allocation already overflows; the run then ends CANDIDATE with the negative control MATCHED_FAILURE.
WAREHOUSE_NEGATIVE_CONTROL_XFAIL = (
    "warehouse-crm: the dataset negative control still reproduced the over-allocation (MATCHED_FAILURE), so the "
    "deterministic gate kept the run at CANDIDATE; the allocation trigger cannot express the stored "
    "allocated_quantity (no status-filtered aggregate in the predicate language), see tests/e2e/README.md"
)
NEGATIVE_CONTROL_MATCHED = "negative control did not pass (MATCHED_FAILURE)"
ACTOR_TOKEN_SKIP = (
    "warehouse-crm needs tokens for its synthetic role accounts, which the orchestrator mints after every "
    "fixture load from AppSpec.auth (wave4/orchestrator, INTERFACES 6); the worker image in this stack does "
    "not mint them yet, so every request ended actor_credentials_missing"
)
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


def project_resources(docker: str, project: str) -> dict[str, list[str]]:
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


@dataclass
class RunningStack:
    stack: Any
    stack_mod: ModuleType
    demo_mod: ModuleType
    docker: str
    project: str
    home: Path
    token: str
    api_url: str
    web_url: str
    mcp_url: str
    record: dict[str, Any] = field(default_factory=dict)


@pytest.fixture(scope="module")
def running_stack(docker_bin: str, scripts: tuple[ModuleType, ModuleType], module_home: Path) -> Iterator[RunningStack]:
    """One stack for the module under ``bctest-stack-<random>``; torn down and checked afterwards."""
    stack_mod, demo_mod = scripts
    project = f"bctest-stack-{uuid.uuid4().hex[:10]}"
    stack = stack_mod.Stack(docker=docker_bin, root=REPO_ROOT, project=project, ephemeral_ports=True, worker_id=project)
    missing = stack_mod.missing_images(stack)
    if missing:
        pytest.skip(f"stack images missing ({', '.join(missing)}); run `just build-images`")
    home = module_home
    timings: dict[str, float] = {}
    record: dict[str, Any] = {"project": project, "timings_s": timings, "cases": {}, "completed": False}
    torn_down = False
    try:
        started = time.monotonic()
        info = stack_mod.up(stack, home=home, timeout_s=UP_TIMEOUT_S)
        timings["compose_up_wait"] = round(time.monotonic() - started, 2)
        running = RunningStack(
            stack=stack,
            stack_mod=stack_mod,
            demo_mod=demo_mod,
            docker=docker_bin,
            project=project,
            home=home,
            token=Path(info["token_file"]).read_text(encoding="utf-8").strip(),
            api_url=info["api_url"],
            web_url=info["web_url"],
            mcp_url=info["mcp_url"],
            record=record,
        )
        yield running

        started = time.monotonic()
        result = stack_mod.down(stack, volumes=True)
        timings["compose_down"] = round(time.monotonic() - started, 2)
        torn_down = True
        leftovers = stack_mod.leftover_resources(stack)
        record["leftovers"] = leftovers
        record["project_resources"] = project_resources(docker_bin, project)
        assert result["volumes_removed"] is True
        assert leftovers == {"containers": [], "networks": [], "volumes": []}
        assert record["project_resources"] == {"containers": [], "networks": [], "volumes": []}
        record["completed"] = True
    finally:
        if not torn_down:
            try:
                stack_mod.down(stack, volumes=True)
            except stack_mod.StackError as exc:
                print(f"cleanup of {project} failed: {exc}")
        target = os.environ.get(RECORD_ENV)
        if target:
            Path(target).write_text(json.dumps(record, indent=2, default=str) + "\n", encoding="utf-8")


@pytest.mark.req("FR-48", "T-30", "NFR-25", "FR-47")
def test_stack_front_doors_answer_on_loopback(running_stack: RunningStack) -> None:
    s = running_stack
    for url in (s.api_url, s.web_url, s.mcp_url):
        assert url.startswith("http://127.0.0.1:")
        assert int(url.split(":")[2].split("/")[0]) not in (7460, 7461, 7462)
    code, _, body = _request(f"{s.api_url}/readyz")
    assert code == 200 and json.loads(body)["ready"] is True
    code, headers, _ = _request(f"{s.web_url}/", follow=False)
    assert code in (200, 307, 308), code
    if code != 200:
        assert headers["location"].startswith("/login")
    code, headers, body = _request(f"{s.web_url}/login")
    assert code == 200 and "text/html" in headers["content-type"] and "<html" in body.lower()
    assert headers.get("x-frame-options") == "DENY"
    code, _, _ = _request(s.mcp_url, body=MCP_INITIALIZE)
    assert code == 401  # MCP requires a token
    code, headers, body = _request(s.mcp_url, token=s.token, body=MCP_INITIALIZE)
    assert code == 200
    payload = next(line[5:] for line in body.splitlines() if line.startswith("data:")) if "data:" in body else body
    assert json.loads(payload)["result"]["serverInfo"]["name"] == "bugclone"
    assert headers.get("mcp-session-id")
    s.record["front_doors"] = "ok"


@pytest.mark.req("FR-48", "FR-26", "FR-36", "FR-37", "T-13", "T-17", "T-18", "T-30", "NFR-13")
@pytest.mark.parametrize("case", DEMO_CASES)
def test_demo_case_runs_from_report_to_verified_fix(running_stack: RunningStack, case: str) -> None:
    s = running_stack
    demo_mod = s.demo_mod
    work = s.home / f"demo-{case}"
    options = demo_mod.DemoOptions(
        api_url=s.api_url,
        home=s.home,
        work_dir=work,
        approve_all=True,
        interactive=False,
        case=case,
        stack_project=s.project,
        timeout_s=DEMO_TIMEOUT_S[case],
    )
    started = time.monotonic()
    entry: dict[str, Any] = {"status": "running"}
    s.record["cases"][case] = entry
    try:
        summary = asyncio.run(demo_mod.run_demo(options))
    except demo_mod.DemoError as exc:
        entry.update(status="error", step=exc.step, reason=exc.reason[:2000], exit_code=exc.exit_code)
        entry["seconds"] = round(time.monotonic() - started, 2)
        if demo_mod.CASES[case].needs_actor_tokens and demo_mod.actor_tokens_missing(exc.reason):
            entry["status"] = "skipped"
            pytest.skip(ACTOR_TOKEN_SKIP)
        if case == "warehouse-crm" and NEGATIVE_CONTROL_MATCHED in exc.reason:
            entry["status"] = "xfailed"
            pytest.xfail(WAREHOUSE_NEGATIVE_CONTROL_XFAIL)
        raise
    entry["seconds"] = round(time.monotonic() - started, 2)
    entry["summary"] = summary.as_dict()
    print(demo_mod.format_summary(summary))

    assert summary.case == case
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
    entry["status"] = "passed"
