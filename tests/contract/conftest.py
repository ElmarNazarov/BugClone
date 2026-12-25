# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures for the repository contract tests (``tests/contract``).

The tests in this directory check repository-level contracts: JSON Schemas and sample documents,
the SDD tooling in ``scripts/spec``, the developer scripts in ``scripts/dev``, and the deployment
infrastructure (Compose, Helm, Prometheus, Grafana, Caddy, OpenTelemetry Collector, GitHub
workflows). Scripts are exercised as subprocesses through their public command-line interface,
exactly as CI and developers run them.

Docker-backed checks use pinned tool images, run containers with ``--rm`` and a ``bctest-`` name
prefix, remove them on timeout, and skip cleanly when no Docker engine is reachable.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SAMPLES_DIR = Path(__file__).resolve().parent / "samples"

#: Pinned tool images used by Docker-marked tests (never ``latest``).
HELM_IMAGE = "alpine/helm:3.22.2"
PROMETHEUS_IMAGE = "prom/prometheus:v3.17.0@sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c"
CADDY_IMAGE = "caddy:2.11.9@sha256:ba5419d52b77fc3e52d78418342ed27f009d9d36dbae790d12a5dfbbde1b4ab7"
OTELCOL_IMAGE = "otel/opentelemetry-collector-contrib:0.167.0@sha256:f563e1c93442c64c14b6922c9ec92ef611b74af509987e17014e685d64f2b8d0"

ScriptRunner = Callable[..., subprocess.CompletedProcess[str]]


class TaggedLoader(yaml.SafeLoader):
    """Safe YAML loader that accepts Compose merge tags such as ``!reset`` and ``!override``."""


def _construct_tagged(loader: yaml.SafeLoader, _suffix: str, node: yaml.Node) -> object:
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node, deep=True)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node, deep=True)
    return loader.construct_scalar(node)  # type: ignore[arg-type]


TaggedLoader.add_multi_constructor("!", _construct_tagged)


def load_yaml_documents(path: Path) -> list[Any]:
    """All YAML documents of ``path`` (Compose tags tolerated, never executes tags)."""
    return list(yaml.load_all(path.read_text(encoding="utf-8"), Loader=TaggedLoader))


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture(scope="session")
def samples_dir() -> Path:
    return SAMPLES_DIR


@pytest.fixture(scope="session")
def tool_images() -> dict[str, str]:
    return {"helm": HELM_IMAGE, "prometheus": PROMETHEUS_IMAGE, "caddy": CADDY_IMAGE, "otelcol": OTELCOL_IMAGE}


@pytest.fixture(scope="session")
def load_yaml_all() -> Callable[[Path], list[Any]]:
    return load_yaml_documents


@pytest.fixture(scope="session")
def load_yaml() -> Callable[[Path], Any]:
    def _load(path: Path) -> Any:
        documents = load_yaml_documents(path)
        assert len(documents) == 1, f"{path}: expected exactly one YAML document"
        return documents[0]

    return _load


def _script_env(extra: dict[str, str] | None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    if extra:
        env.update(extra)
    return env


@pytest.fixture(scope="session")
def run_script() -> ScriptRunner:
    """Run ``scripts/...`` with the current interpreter and return the completed process."""

    def _run(
        script: str,
        *args: str,
        env: dict[str, str] | None = None,
        timeout: float = 600,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / script), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=_script_env(env),
            check=False,
        )

    return _run


@pytest.fixture(scope="session")
def run_json(run_script: ScriptRunner) -> Callable[..., tuple[int, dict[str, Any]]]:
    """Run a script with ``--json`` and return ``(exit code, parsed report)``."""

    def _run(script: str, *args: str, env: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
        proc = run_script(script, *args, "--json", env=env)
        try:
            report = json.loads(proc.stdout)
        except json.JSONDecodeError as exc:  # pragma: no cover - diagnostic path
            raise AssertionError(f"{script} did not print JSON: {proc.stdout[:500]!r} {proc.stderr[:500]!r}") from exc
        return proc.returncode, report

    return _run


# ----------------------------------------------------------------------------- docker


@dataclass
class DockerCli:
    """Minimal Docker CLI wrapper for contract checks (argv lists only, cleanup guaranteed)."""

    binary: str

    def run_container(
        self,
        image: str,
        args: Sequence[str],
        *,
        mounts: Sequence[tuple[Path, str]] = (),
        env: dict[str, str] | None = None,
        entrypoint: str | None = None,
        timeout: float = 300,
    ) -> subprocess.CompletedProcess[str]:
        name = f"bctest-{uuid.uuid4().hex[:12]}"
        argv = [self.binary, "run", "--rm", "--name", name, "--network", "none"]
        for source, target in mounts:
            argv += ["--mount", f"type=bind,source={source},target={target},readonly"]
        for key, value in (env or {}).items():
            argv += ["--env", f"{key}={value}"]
        if entrypoint is not None:
            argv += ["--entrypoint", entrypoint]
        argv += [image, *args]
        try:
            return subprocess.run(
                argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False
            )
        except subprocess.TimeoutExpired:
            self.remove(name)
            raise
        finally:
            # --rm removes exited containers; this also covers interrupted runs.
            self.remove(name)

    def remove(self, name: str) -> None:
        subprocess.run([self.binary, "rm", "--force", name], capture_output=True, text=True, timeout=60, check=False)

    def command(
        self, args: Sequence[str], *, cwd: Path, env: dict[str, str] | None = None, timeout: float = 300
    ) -> subprocess.CompletedProcess[str]:
        full_env = dict(os.environ)
        full_env.update(env or {})
        return subprocess.run(
            [self.binary, *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=full_env,
            check=False,
        )


@pytest.fixture(scope="session")
def docker() -> DockerCli:
    """A usable Docker CLI, or skip the test when no Docker engine is reachable."""
    binary = shutil.which("docker")
    if binary is None:
        pytest.skip("docker CLI not found on PATH")
    try:
        probe = subprocess.run(
            [binary, "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"docker engine not reachable ({type(exc).__name__})")
    if probe.returncode != 0 or not probe.stdout.strip():
        pytest.skip("docker engine not reachable (docker info failed)")
    return DockerCli(binary)


@pytest.fixture(scope="session")
def docker_image(docker: DockerCli) -> Callable[[str], str]:
    """Ensure a pinned image is present locally; skip when it cannot be pulled (offline host)."""
    pulled: set[str] = set()

    def _ensure(image: str) -> str:
        assert ":" in image and not image.endswith(":latest"), f"unpinned test image {image}"
        if image in pulled:
            return image
        inspect = subprocess.run(
            [docker.binary, "image", "inspect", image], capture_output=True, text=True, timeout=60, check=False
        )
        if inspect.returncode != 0:
            pull = subprocess.run(
                [docker.binary, "pull", "--quiet", image], capture_output=True, text=True, timeout=900, check=False
            )
            if pull.returncode != 0:
                pytest.skip(f"cannot pull {image} (offline or registry unavailable)")
        pulled.add(image)
        return image

    return _ensure
