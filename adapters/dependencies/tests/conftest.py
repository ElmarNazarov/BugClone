# SPDX-License-Identifier: Apache-2.0
"""Docker helpers for the dependency adapter tests.

Every container / network / image created here is named ``bctest-...`` and removed in a finalizer.
Containers publish only on 127.0.0.1 with ephemeral ports (never 7460-7462). When the Docker engine is
unavailable the docker-marked tests skip cleanly.
"""

from __future__ import annotations

import json
import socket
import subprocess
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

import pytest

RESERVED_PORTS = {7460, 7461, 7462}


def _docker(*args: str, timeout: float = 120.0, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=check,
    )


def docker_available() -> bool:
    try:
        return _docker("info", "--format", "{{.ServerVersion}}", timeout=20, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def image_present(image: str) -> bool:
    return _docker("image", "inspect", image, check=False, timeout=30).returncode == 0


def free_port() -> int:
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = int(s.getsockname()[1])
        if port not in RESERVED_PORTS:
            return port


@dataclass
class Container:
    name: str
    image: str
    ports: dict[int, int] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)

    def host_port(self, container_port: int) -> int:
        if container_port not in self.ports:
            out = _docker("port", self.name, f"{container_port}/tcp").stdout.strip().splitlines()
            self.ports[container_port] = int(out[0].rsplit(":", 1)[1])
        return self.ports[container_port]

    def logs(self, tail: int = 200) -> str:
        res = _docker("logs", "--tail", str(tail), self.name, check=False)
        return res.stdout + res.stderr

    def exec(self, *argv: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
        return _docker("exec", self.name, *argv, timeout=timeout, check=False)


class DockerLab:
    """Starts containers / networks for one test session and always cleans them up."""

    def __init__(self) -> None:
        self.run_id = uuid.uuid4().hex[:8]
        self._containers: list[str] = []
        self._networks: list[str] = []
        self._images: list[str] = []

    def name(self, what: str) -> str:
        return f"bctest-{what}-{self.run_id}-{uuid.uuid4().hex[:4]}"

    def network(self, what: str) -> str:
        net = self.name(what)
        _docker("network", "create", net)
        self._networks.append(net)
        return net

    def track_image(self, tag: str) -> None:
        self._images.append(tag)

    def run(
        self,
        image: str,
        *,
        what: str,
        publish: list[int] | None = None,
        fixed_ports: dict[int, int] | None = None,
        env: dict[str, str] | None = None,
        network: str | None = None,
        alias: str | None = None,
        args: list[str] | None = None,
        entrypoint: str | None = None,
        create_only: bool = False,
    ) -> Container:
        name = self.name(what)
        argv = ["create" if create_only else "run"]
        if not create_only:
            argv.append("-d")
        argv += ["--name", name, "--label", "org.bugclone.test=1"]
        for p in publish or []:
            argv += ["-p", f"127.0.0.1::{p}"]
        for cport, hport in (fixed_ports or {}).items():
            argv += ["-p", f"127.0.0.1:{hport}:{cport}"]
        for k, v in (env or {}).items():
            argv += ["-e", f"{k}={v}"]
        if network:
            argv += ["--network", network]
            if alias:
                argv += ["--network-alias", alias]
        if entrypoint:
            argv += ["--entrypoint", entrypoint]
        argv.append(image)
        argv += args or []
        self._containers.append(name)
        _docker(*argv, timeout=300)
        ports = {c: h for c, h in (fixed_ports or {}).items()}
        return Container(name=name, image=image, ports=ports, env=dict(env or {}))

    def start(self, container: Container) -> None:
        _docker("start", container.name)

    def cleanup(self) -> None:
        for name in reversed(self._containers):
            _docker("rm", "-f", "-v", name, check=False, timeout=60)
        for net in self._networks:
            _docker("network", "rm", net, check=False, timeout=60)
        for tag in self._images:
            _docker("image", "rm", "-f", tag, check=False, timeout=120)


def wait_until(probe: Callable[[], bool], *, timeout_s: float, interval_s: float = 0.5, what: str = "service") -> None:
    deadline = time.monotonic() + timeout_s
    last: Exception | None = None
    while time.monotonic() < deadline:
        try:
            if probe():
                return
        except Exception as exc:
            last = exc
        time.sleep(interval_s)
    raise TimeoutError(f"{what} did not become ready in {timeout_s}s ({type(last).__name__ if last else 'no error'})")


@pytest.fixture(scope="session")
def docker_lab() -> Iterator[DockerLab]:
    if not docker_available():
        pytest.skip("Docker engine not available; docker-marked dependency tests skipped")
    lab = DockerLab()
    try:
        yield lab
    finally:
        lab.cleanup()


def require_image(image: str) -> None:
    if image_present(image):
        return
    res = _docker("pull", image, check=False, timeout=600)
    if res.returncode != 0:
        pytest.skip(f"pinned image {image} is not available and could not be pulled")


@pytest.fixture(scope="session")
def redis_container(docker_lab: DockerLab) -> Container:
    require_image("redis:7.4-alpine")
    c = docker_lab.run("redis:7.4-alpine", what="redis", publish=[6379])
    port = c.host_port(6379)

    def ping() -> bool:
        with socket.create_connection(("127.0.0.1", port), timeout=1) as s:
            s.sendall(b"PING\r\n")
            return s.recv(16).startswith(b"+PONG")

    wait_until(ping, timeout_s=60, what="redis")
    return c


@pytest.fixture(scope="session")
def rabbitmq_container(docker_lab: DockerLab) -> Container:
    require_image("rabbitmq:4.0-alpine")
    # The built-in guest user only works over loopback inside the container; use a synthetic test user.
    env = {"RABBITMQ_DEFAULT_USER": "bctest", "RABBITMQ_DEFAULT_PASS": uuid.uuid4().hex}
    c = docker_lab.run("rabbitmq:4.0-alpine", what="rabbitmq", publish=[5672], env=env)
    # Do not exec rabbitmq CLI tools before the node has booted: they would create the Erlang cookie
    # first and the broker then refuses to start. Watch the log and the published port instead.
    port = c.host_port(5672)

    def booted() -> bool:
        if "Server startup complete" not in c.logs():
            return False
        with socket.create_connection(("127.0.0.1", port), timeout=2) as s:
            s.sendall(b"AMQP\x00\x00\x09\x01")
            return len(s.recv(8)) > 0

    wait_until(booted, timeout_s=120, interval_s=1, what="rabbitmq")
    return c


@pytest.fixture(scope="session")
def kafka_container(docker_lab: DockerLab) -> Container:
    require_image("apache/kafka:3.9.0")
    port = free_port()
    env = {
        "KAFKA_NODE_ID": "1",
        "KAFKA_PROCESS_ROLES": "broker,controller",
        "KAFKA_LISTENERS": f"PLAINTEXT://:{port},CONTROLLER://:9093",
        "KAFKA_ADVERTISED_LISTENERS": f"PLAINTEXT://127.0.0.1:{port}",
        "KAFKA_CONTROLLER_LISTENER_NAMES": "CONTROLLER",
        "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP": "CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT",
        "KAFKA_CONTROLLER_QUORUM_VOTERS": "1@localhost:9093",
        "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR": "1",
        "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR": "1",
        "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR": "1",
        "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS": "0",
        "KAFKA_NUM_PARTITIONS": "1",
        "KAFKA_AUTO_CREATE_TOPICS_ENABLE": "false",
    }
    c = docker_lab.run("apache/kafka:3.9.0", what="kafka", fixed_ports={port: port}, env=env)
    wait_until(
        lambda: (
            c.exec(
                "/opt/kafka/bin/kafka-topics.sh", "--bootstrap-server", f"127.0.0.1:{port}", "--list", timeout=60
            ).returncode
            == 0
        ),
        timeout_s=180,
        interval_s=2,
        what="kafka",
    )
    return c


def docker_json(*args: str) -> object:
    return json.loads(_docker(*args).stdout)


@pytest.fixture(scope="session")
def amqp_url(rabbitmq_container: Container) -> str:
    env = rabbitmq_container.env
    user, password = env["RABBITMQ_DEFAULT_USER"], env["RABBITMQ_DEFAULT_PASS"]
    return f"amqp://{user}:{password}@127.0.0.1:{rabbitmq_container.host_port(5672)}/"


@pytest.fixture(scope="session")
def kafka_bootstrap(kafka_container: Container) -> str:
    port = next(iter(kafka_container.ports.values()))
    return f"127.0.0.1:{port}"
