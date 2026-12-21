# SPDX-License-Identifier: Apache-2.0
"""FP-14 fault proxy wiring in a real Docker sandbox (marked ``docker``/``slow``; skipped without an engine).

A one-service sandbox runs ``python -m http.server``; the proxy takes the service's name and a client
container on the sandbox network observes the faults. Every resource carries the test's unique
``bctest-`` executor id and is force-removed afterwards.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.enums import RunProfile
from bugclone_domain.errors import ConflictError
from bugclone_domain.ids import new_id
from bugclone_domain.models.faults import FaultEventLog
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_runner.constants import (
    LABEL_EXECUTOR_ID,
    LABEL_ROLE,
    LABEL_RUNTIME_ID,
    LABEL_SERVICE,
    ROLE_FAULT_PROXY,
)
from bugclone_runner.docker_runner import DockerRunner

pytestmark = [pytest.mark.docker, pytest.mark.integration, pytest.mark.slow]

DOCKER = shutil.which("docker") or "docker"
PYTHON_IMAGE = "python:3.12.12-slim-bookworm"
FAULT_PROXY_IMAGE = "bugclone/fault-proxy:dev"
CLIENT = r"""
import json, socket, sys, time, urllib.error, urllib.request
out = []
for path in sys.argv[1:]:
    started = time.monotonic()
    try:
        with urllib.request.urlopen("http://web:8080" + path, timeout=10) as reply:
            status = reply.status
    except urllib.error.HTTPError as err:
        status = err.code
    except (urllib.error.URLError, ConnectionError, socket.timeout, OSError) as err:
        status = "error:" + type(getattr(err, "reason", err)).__name__
    out.append({"path": path, "status": status, "ms": int((time.monotonic() - started) * 1000)})
print(json.dumps(out))
"""


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def docker(*args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run([DOCKER, *args], capture_output=True, text=True, timeout=timeout, check=False)


@pytest.fixture(scope="session")
def fault_proxy_image(docker_available: bool) -> str:
    """Build ``bugclone/fault-proxy:dev`` from the current sources once per session."""
    if not docker_available:
        pytest.skip("Docker engine (linux) not available")
    from bugclone_runner.images import build_fault_proxy_image, find_repo_root

    result = run(build_fault_proxy_image(find_repo_root(Path(__file__).resolve()), tag=FAULT_PROXY_IMAGE))
    if not result.ok:
        pytest.fail(f"fault proxy image build failed: {result.err_text(4000)}")
    return FAULT_PROXY_IMAGE


@pytest.fixture(scope="session")
def python_image(docker_available: bool) -> str:
    if not docker_available:
        pytest.skip("Docker engine (linux) not available")
    if (
        docker("image", "inspect", PYTHON_IMAGE).returncode != 0
        and docker("pull", PYTHON_IMAGE, timeout=600).returncode
    ):
        pytest.skip(f"{PYTHON_IMAGE} not available and could not be pulled")
    return PYTHON_IMAGE


def web_app(h: Any, image: str) -> Any:
    return h.app_spec(
        services=[
            {
                "name": "web",
                "role": "backend",
                "image": image,
                "command": ["python", "-m", "http.server", "8080", "--directory", "/usr/share"],
                "internal_port": 8080,
                "healthcheck": {"kind": "http_ready", "path": "/", "interval_s": 0.5, "timeout_s": 60},
            }
        ],
        database_service=None,
        api_service="web",
        runtime={"cpu_cores": 1, "memory_mib": 512, "pids": 256, "ttl_seconds": 900},
    )


def client(record_network: str, executor_id: str, *paths: str) -> list[dict[str, Any]]:
    """Requests from a throwaway container on the sandbox network (labelled for the test cleanup)."""
    proc = docker(
        "run",
        "--rm",
        "--name",
        f"bctest-fp-client-{new_id()[-8:]}",
        "--label",
        f"{LABEL_EXECUTOR_ID}={executor_id}",
        "--network",
        record_network,
        "--cap-drop",
        "ALL",
        "--user",
        "10001:10001",
        "--entrypoint",
        "python",
        FAULT_PROXY_IMAGE,
        "-I",
        "-c",
        CLIENT,
        *paths,
        timeout=180,
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    return list(json.loads(proc.stdout.strip().splitlines()[-1]))


@pytest.mark.req("FP-14", "FT-09", "NFR-06", "TH-14")
def test_attached_proxy_faults_callers_and_detaches_cleanly(
    tmp_path: Path, h: Any, executor_id: str, runner_image: str, python_image: str, fault_proxy_image: str
) -> None:
    runner = DockerRunner(
        home=tmp_path / "home",
        executor_id=executor_id,
        runner_image=runner_image,
        fault_proxy_image=fault_proxy_image,
        browser_image="bctest/browser-runner:absent",
    )
    manifest = h.compile_manifest(web_app(h, python_image))
    ref = run(runner.provision(h.approved(manifest), h.lease()))
    try:
        assert ref.status.value == "READY", ref.resource_usage
        profile = {
            "target_service": "web",
            "direction": "inbound",
            "seed": 4,
            "scenarios": [
                {"kind": "failure", "mode": "http_503", "rate": 1.0, "path_prefix": "/blocked"},
                {"kind": "delay", "delay_ms": 400, "methods": ["GET"], "path_prefix": "/slow"},
            ],
        }
        handle = run(runner.attach_fault_proxy(ref.runtime_id, profile))
        with pytest.raises(ConflictError):
            run(runner.attach_fault_proxy(ref.runtime_id, profile))
        run(handle.begin_attempt(1))
        replies = client(ref.network_name, executor_id, "/blocked/x", "/slow/y?secret=abc", "/")
        assert [r["status"] for r in replies] == [503, 404, 200]
        assert replies[1]["ms"] >= 400
        events = run(handle.events())
        assert [(e.attempt, e.seq, e.scenario, e.action, e.status) for e in events] == [
            (1, 0, "failure", "failed", 503),
            (1, 1, "delay", "delayed", 404),
        ]
        assert events[1].path == "/slow/y" and events[1].delay_ms == 400

        inspected = json.loads(docker("container", "inspect", handle.container).stdout)[0]
        host = inspected["HostConfig"]
        assert inspected["Config"]["User"] == "10001:10001" and host["ReadonlyRootfs"] is True
        assert host["CapDrop"] == ["ALL"] and "no-new-privileges:true" in host["SecurityOpt"]
        assert host["Memory"] > 0 and host["PidsLimit"] == 64 and not host.get("PortBindings")
        labels = inspected["Config"]["Labels"]
        assert labels[LABEL_RUNTIME_ID] == ref.runtime_id and labels[LABEL_EXECUTOR_ID] == executor_id
        assert labels[LABEL_ROLE] == ROLE_FAULT_PROXY and labels[LABEL_SERVICE] == "web"
        assert list(inspected["NetworkSettings"]["Networks"]) == [ref.network_name]
        assert runner.fault_proxy(ref.runtime_id, "web") is not None

        final = run(handle.detach())
        assert isinstance(final, FaultEventLog) and len(final.events) == 2
        assert docker("container", "inspect", handle.container).returncode != 0
        assert [r["status"] for r in client(ref.network_name, executor_id, "/blocked/x")] == [404]
        assert runner.fault_proxy(ref.runtime_id, "web") is None
    finally:
        receipt = run(runner.cleanup(ref.runtime_id, "test"))
    assert receipt.cleaned, receipt.errors
    for kind in ("container", "network", "volume"):
        assert h.docker_ids(kind, f"{LABEL_RUNTIME_ID}={ref.runtime_id}") == []


@pytest.mark.req("FP-14", "FT-09", "TH-14")
def test_manifest_fault_proxies_are_placed_at_provision_and_removed_with_the_sandbox(
    tmp_path: Path, h: Any, executor_id: str, runner_image: str, python_image: str, fault_proxy_image: str
) -> None:
    from bugclone_domain.models.faults import FaultProfile
    from bugclone_runner.policy import compile_launch_manifest

    runner = DockerRunner(
        home=tmp_path / "home",
        executor_id=executor_id,
        runner_image=runner_image,
        fault_proxy_image=fault_proxy_image,
        browser_image="bctest/browser-runner:absent",
    )
    tcp = FaultProfile.model_validate(
        {
            "target_service": "web",
            "protocol": "tcp",
            "direction": "inbound",
            "scenarios": [{"kind": "failure", "mode": "reset", "rate": 1.0}],
        }
    )
    manifest, decision = compile_launch_manifest(
        web_app(h, python_image),
        project_id="prj-test",
        run_id=new_id(),
        policy=ProjectPolicy(allowed_profiles=[RunProfile.LOCAL_TRUSTED, RunProfile.HARDENED]),
        granted=set(),
        fault_proxies=[tcp],
    )
    assert decision.allowed, decision.violations
    ref = run(runner.provision(h.approved(manifest), h.lease()))
    try:
        assert ref.status.value == "READY", ref.resource_usage
        handle = runner.fault_proxy(ref.runtime_id, "web")
        assert handle is not None and handle.fingerprint == tcp.fingerprint()
        replies = client(ref.network_name, executor_id, "/", "/")
        assert all(str(r["status"]).startswith("error:") for r in replies), replies
        log = run(handle.event_log())
        assert [e.action for e in log.events] == ["reset", "reset"]
        assert all(e.method is None and e.bytes == 0 for e in log.events)
        proxy = handle.container
    finally:
        receipt = run(runner.cleanup(ref.runtime_id, "test"))
    assert receipt.cleaned, receipt.errors
    assert docker("container", "inspect", proxy).returncode != 0
    assert h.docker_ids("container", f"{LABEL_RUNTIME_ID}={ref.runtime_id}") == []


BROWSER_IMAGE = "bugclone/browser-runner:dev"


@pytest.mark.req("FP-07", "FT-05")
def test_browser_engine_probe_reports_exact_versions_from_the_real_image(
    tmp_path: Path, executor_id: str, docker_available: bool
) -> None:
    if not docker_available:
        pytest.skip("Docker engine (linux) not available")
    if docker("image", "inspect", BROWSER_IMAGE).returncode != 0:
        pytest.skip(f"browser image {BROWSER_IMAGE} is not present (build infrastructure/runner-images/browser-runner)")
    runner = DockerRunner(home=tmp_path / "home", executor_id=executor_id, browser_image=BROWSER_IMAGE)
    report = run(runner.browser_engines())
    assert report.playwright_version and report.image == BROWSER_IMAGE
    for name in ("chromium", "firefox", "webkit"):
        engine = report.engine(name)
        if engine.available:
            assert engine.version and engine.profile()["browser_version"] == engine.version
        else:
            assert BROWSER_IMAGE in engine.blocked_reason() and engine.error
    assert docker("ps", "--all", "--quiet", "--filter", f"label={LABEL_EXECUTOR_ID}={executor_id}").stdout.strip() == ""
