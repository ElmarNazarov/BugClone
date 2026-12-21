# SPDX-License-Identifier: Apache-2.0
"""Builds the http-virtualizer image and runs the stub server and the TCP fault proxy from it."""

from __future__ import annotations

import json
import socket
import subprocess
import time
import uuid
from pathlib import Path

import httpx
import pytest

from .conftest import DockerLab, require_image, wait_until

REPO_ROOT = Path(__file__).resolve().parents[3]
DOCKERFILE = REPO_ROOT / "adapters" / "dependencies" / "images" / "http-virtualizer" / "Dockerfile"


@pytest.fixture(scope="module")
def virtualizer_image(docker_lab: DockerLab) -> str:
    require_image("python:3.12-slim-bookworm")
    tag = f"bctest-http-virtualizer:{docker_lab.run_id}"
    docker_lab.track_image(tag)
    res = subprocess.run(
        ["docker", "build", "-f", str(DOCKERFILE), "-t", tag, str(REPO_ROOT)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=900,
        check=False,
    )
    if res.returncode != 0:
        tail = (res.stdout + res.stderr)[-2000:]
        if (
            "failed to resolve source metadata" in tail
            or "Could not find a version" in tail
            or "Temporary failure" in tail
        ):
            pytest.skip("image build needs network access to PyPI, which is unavailable")
        raise AssertionError(f"image build failed:\n{tail}")
    return tag


@pytest.mark.docker
@pytest.mark.req("FP-14", "FT-04")
def test_image_serves_stub_rules_from_env(docker_lab: DockerLab, virtualizer_image: str) -> None:
    rules = {
        "schema_version": "bugclone.http-stubs.v1",
        "dependency_id": "payments",
        "rules": [
            {
                "rule_id": "charge",
                "method": "POST",
                "path": "/v1/charges",
                "body_matcher": {"$.amount": {"gt": 0}},
                "response_status": 201,
                "template": True,
                "response_body": {"id": "ch_{{ seq }}", "amount": "{{ request.body.amount }}"},
            },
            {"rule_id": "down", "method": "GET", "path": "/v1/health", "fault": "error", "response_status": 503},
        ],
    }
    token = uuid.uuid4().hex
    stub = docker_lab.run(
        virtualizer_image,
        what="stub",
        publish=[8080],
        env={"BUGCLONE_STUB_RULES": json.dumps(rules), "BUGCLONE_STUB_ADMIN_TOKEN": token},
    )
    base = f"http://127.0.0.1:{stub.host_port(8080)}"
    with httpx.Client(base_url=base, timeout=5, trust_env=False) as client:
        wait_until(lambda: client.get("/__bugclone/health").status_code == 200, timeout_s=60, what="stub container")
        r = client.post("/v1/charges", json={"amount": 1250})
        assert r.status_code == 201 and r.json() == {"id": "ch_1", "amount": 1250}
        assert r.headers["x-bugclone-stub-rule"] == "charge"
        assert client.get("/v1/health").status_code == 503
        miss = client.post("/v1/charges", json={"amount": 0})
        assert miss.status_code == 404 and miss.json()["error"]["code"] == "STUB_NO_MATCH"
        journal = client.get("/__bugclone/journal", headers={"x-bugclone-admin-token": token}).json()
        assert [e["rule_id"] for e in journal["entries"]] == ["charge", "down", None]
        assert client.get("/__bugclone/journal").status_code == 403
    inspect = subprocess.run(
        ["docker", "inspect", "--format", "{{.Config.User}}", stub.name],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    assert inspect.stdout.strip() == "10001"


@pytest.mark.docker
@pytest.mark.req("FP-14", "FT-04")
def test_image_runs_tcp_fault_proxy_in_front_of_redis(docker_lab: DockerLab, virtualizer_image: str) -> None:
    require_image("redis:7.4-alpine")
    net = docker_lab.network("deps")
    docker_lab.run("redis:7.4-alpine", what="redis-net", network=net, alias="cache")
    profile = {"faults": [{"fault_id": "slow", "kind": "latency", "latency_ms": 300, "direction": "downstream"}]}
    proxy = docker_lab.run(
        virtualizer_image,
        what="fault-proxy",
        publish=[6380],
        network=net,
        env={"BUGCLONE_FAULT_PROFILE": json.dumps(profile)},
        entrypoint="python",
        args=[
            "-m",
            "bugclone_dependencies.fault_proxy",
            "--mode",
            "tcp",
            "--listen",
            "0.0.0.0:6380",
            "--upstream",
            "cache:6379",
        ],
    )
    port = proxy.host_port(6380)

    def ping() -> float:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            s.settimeout(5)
            t0 = time.monotonic()
            s.sendall(b"PING\r\n")
            data = s.recv(16)
            if not data.startswith(b"+PONG"):
                raise ConnectionError("no PONG")
            return time.monotonic() - t0

    wait_until(lambda: ping() > 0, timeout_s=60, what="fault proxy -> redis")
    assert ping() >= 0.28
