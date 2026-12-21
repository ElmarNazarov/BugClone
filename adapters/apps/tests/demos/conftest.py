# SPDX-License-Identifier: Apache-2.0
"""Docker harness for the demo bug-reproduction tests (``bctest-`` prefixed, always cleaned up)."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

EXAMPLES = Path(__file__).resolve().parents[4] / "examples"
POSTGRES_IMAGE = "postgres:17.5-alpine"


def docker_available() -> str | None:
    """None when a Linux Docker engine answers, else the reason to skip."""
    if shutil.which("docker") is None:
        return "docker CLI not installed"
    try:
        info = subprocess.run(["docker", "info", "--format", "{{.OSType}}"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return "docker engine not reachable"
    if info.returncode != 0:
        return "docker engine not reachable"
    if info.stdout.strip() != "linux":
        return "a Linux container engine is required"
    return None


class DockerHarness:
    """Creates prefixed resources and removes every one of them in :meth:`cleanup`."""

    def __init__(self, label: str) -> None:
        self.prefix = f"bctest-apps-{label}-{secrets.token_hex(4)}"
        self.containers: list[str] = []
        self.networks: list[str] = []
        self.images: list[str] = []
        self.db_password = secrets.token_hex(16)

    # ------------------------------------------------------------------------------ plumbing
    def docker(
        self, *args: str, input: bytes | None = None, timeout: float = 120, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            ["docker", *args],
            input=input,
            capture_output=True,
            timeout=timeout,
            env={**os.environ, **(env or {})},
        )

    def ok(self, *args: str, **kw: Any) -> str:
        result = self.docker(*args, **kw)
        if result.returncode != 0:
            raise AssertionError(f"docker {args[0]} failed: {result.stderr.decode('utf-8', 'replace')[-2000:]}")
        return result.stdout.decode("utf-8", "replace")

    def name(self, suffix: str) -> str:
        return f"{self.prefix}-{suffix}"

    # ------------------------------------------------------------------------------ resources
    def build(self, context: Path, suffix: str) -> str:
        tag = f"{self.name(suffix)}:test"
        self.images.append(tag)
        self.ok("build", "-q", "-t", tag, str(context), timeout=900)
        return tag

    def network(self) -> str:
        net = self.name("net")
        self.networks.append(net)
        self.ok("network", "create", "--label", "bugclone.test=1", net)
        return net

    def postgres(self, network: str, *, db: str, user: str) -> str:
        name = self.name("db")
        self.containers.append(name)
        self.ok(
            "run", "-d", "--name", name, "--network", network, "--network-alias", "db",
            "-e", f"POSTGRES_DB={db}", "-e", f"POSTGRES_USER={user}", "-e", "POSTGRES_PASSWORD",
            POSTGRES_IMAGE,
            env={"POSTGRES_PASSWORD": self.db_password},
        )  # fmt: skip
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            ready = self.docker("exec", name, "pg_isready", "-h", "127.0.0.1", "-U", user, "-d", db, timeout=15)
            if ready.returncode == 0:
                return name
            time.sleep(0.5)
        raise AssertionError("postgres did not become ready")

    def load_sql(self, container: str, *, db: str, user: str, sql: bytes) -> None:
        self.ok("exec", "-i", container, "psql", "-q", "-v", "ON_ERROR_STOP=1", "-U", user, "-d", db, input=sql)

    def reset_database(self, container: str, *, db: str, user: str, demo: Path) -> None:
        sql = b"DROP SCHEMA public CASCADE; CREATE SCHEMA public;\n"
        sql += (demo / "schema.sql").read_bytes() + (demo / "reference" / "seed.sql").read_bytes()
        self.load_sql(container, db=db, user=user, sql=sql)

    def query(self, container: str, *, db: str, user: str, sql: str) -> str:
        return self.ok("exec", container, "psql", "-At", "-U", user, "-d", db, "-c", sql).strip()

    def run_app(
        self, image: str, network: str, *, suffix: str, env: dict[str, str], port: int | None, alias: str
    ) -> tuple[str, int | None]:
        name = self.name(suffix)
        self.containers.append(name)
        args = ["run", "-d", "--name", name, "--network", network, "--network-alias", alias, "--read-only"]
        args += ["--tmpfs", "/tmp", "--cap-drop", "ALL", "--security-opt", "no-new-privileges"]
        for key, value in env.items():
            args += ["-e", f"{key}={value}"]
        args += ["-e", "POSTGRES_PASSWORD"]
        if port is not None:
            args += ["-p", f"127.0.0.1::{port}"]
        self.ok(*args, image, env={"POSTGRES_PASSWORD": self.db_password})
        if port is None:
            return name, None
        mapping = self.ok("port", name, f"{port}/tcp").splitlines()[0].strip()
        return name, int(mapping.rsplit(":", 1)[1])

    def remove(self, container: str) -> None:
        self.docker("rm", "-f", container, timeout=60)
        if container in self.containers:
            self.containers.remove(container)

    def logs(self, container: str) -> str:
        return self.docker("logs", "--tail", "50", container).stdout.decode("utf-8", "replace")

    def cleanup(self) -> None:
        for container in reversed(self.containers):
            self.docker("rm", "-f", "-v", container, timeout=60)
        for network in self.networks:
            self.docker("network", "rm", network, timeout=60)
        for image in self.images:
            self.docker("rmi", "-f", image, timeout=120)
        self.containers.clear()
        self.networks.clear()
        self.images.clear()


class Http:
    def __init__(self, port: int) -> None:
        self.base = f"http://127.0.0.1:{port}"

    def wait(self, path: str = "/healthz", timeout: float = 90) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                status, _ = self.call("GET", path)
                if status == 200:
                    return
            except OSError:
                pass
            time.sleep(0.5)
        raise AssertionError(f"{path} did not become healthy")

    def call(
        self, method: str, path: str, body: Any = None, *, token: str | None = None, raw: bool = False
    ) -> tuple[int, Any]:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if token is not None:
            request.add_header("Authorization", "Bearer " + token)
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                payload = response.read()
                status = response.status
        except urllib.error.HTTPError as exc:
            payload = exc.read()
            status = exc.code
        if raw:
            return status, payload.decode("utf-8", "replace")
        return status, json.loads(payload) if payload else None


@pytest.fixture
def docker_harness(request: pytest.FixtureRequest) -> Iterator[DockerHarness]:
    reason = docker_available()
    if reason is not None:
        pytest.skip(reason)
    harness = DockerHarness(request.node.name.split("[")[0].replace("_", "-")[5:25].strip("-"))
    try:
        yield harness
    finally:
        harness.cleanup()


@pytest.fixture
def http_client() -> type[Http]:
    return Http


@pytest.fixture
def patched_copy(tmp_path: Path):
    """Copy of a demo with all of its known-good patches applied (``git apply``, no repository needed)."""

    def make(demo: str, patches: list[str]) -> Path:
        target = tmp_path / f"{demo}-patched"
        shutil.copytree(EXAMPLES / demo, target, ignore=shutil.ignore_patterns("__pycache__", "node_modules"))
        for patch in patches:
            result = subprocess.run(
                ["git", "apply", str(target / patch)], cwd=target, capture_output=True, text=True, timeout=60
            )
            assert result.returncode == 0, result.stderr
        return target

    return make
