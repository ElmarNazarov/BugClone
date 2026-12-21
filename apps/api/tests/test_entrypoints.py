# SPDX-License-Identifier: Apache-2.0
"""Entry points: import isolation of db/services, ``bugclone_api.main:app`` and a live ``serve`` (FR-40, FR-48)."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest


def _clean_env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("BUGCLONE_")}
    env["BUGCLONE_HOME"] = str(home)
    return env


@pytest.mark.req("FR-40")
def test_db_and_services_import_without_the_web_stack(tmp_path: Path) -> None:
    code = (
        "import sys, bugclone_api.db, bugclone_api.services; "
        "assert 'fastapi' not in sys.modules, 'fastapi imported'; "
        "assert 'starlette' not in sys.modules, 'starlette imported'; "
        "assert 'temporalio' not in sys.modules; print('ok')"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, env=_clean_env(tmp_path)
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "ok"


@pytest.mark.req("FR-48")
def test_uvicorn_module_app_is_importable_without_side_effects(tmp_path: Path) -> None:
    home = tmp_path / "lazy-home"
    code = (
        "from bugclone_api.main import app; from fastapi import FastAPI; assert isinstance(app, FastAPI); print('ok')"
    )
    completed = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, env=_clean_env(home)
    )
    assert completed.returncode == 0, completed.stderr
    assert not home.exists(), "importing the ASGI app must not touch the home directory"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    assert port not in (7460, 7461, 7462)
    return port


@pytest.mark.req("FR-48", "FR-46")
@pytest.mark.integration
def test_serve_command_starts_and_answers_health_checks(tmp_path: Path) -> None:
    home = tmp_path / "serve-home"
    port = _free_port()
    log_path = tmp_path / "serve.log"
    log = log_path.open("wb")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "bugclone_api",
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--home",
            str(home),
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
        env=_clean_env(home),
    )
    try:
        deadline = time.monotonic() + 60
        ready = None
        while time.monotonic() < deadline:
            if process.poll() is not None:
                output = log_path.read_text(encoding="utf-8", errors="replace")
                pytest.fail(f"serve exited early with {process.returncode}: {output[-500:]}")
            try:
                ready = httpx.get(f"http://127.0.0.1:{port}/readyz", timeout=2)
                if ready.status_code == 200:
                    break
            except httpx.TransportError:
                pass
            time.sleep(0.3)
        assert ready is not None and ready.status_code == 200, "server did not become ready"
        assert ready.json()["ready"] is True
        health = httpx.get(f"http://127.0.0.1:{port}/api/v1/healthz", timeout=5)
        assert health.status_code == 200
        assert "server" not in {k.lower() for k in health.headers}
        unauthenticated = httpx.get(f"http://127.0.0.1:{port}/api/v1/me", timeout=5)
        assert unauthenticated.status_code == 401
        assert (home / "bugclone.db").is_file()
    finally:
        process.terminate()
        try:
            process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
        log.close()


@pytest.mark.req("FR-48")
def test_create_app_builds_sibling_ports_only_on_first_use(tmp_path: Path) -> None:
    """Regression for bbfefc5: create_app built the default ports (creating {home}/cas) at construction time."""
    from bugclone_api.app import create_app
    from bugclone_api.settings import Settings

    home = tmp_path / "lazy-ports-home"
    settings = Settings(home=home, database_url=f"sqlite+aiosqlite:///{(tmp_path / 'lazy.db').as_posix()}")
    app = create_app(settings)
    state = app.state.bugclone
    assert not home.exists(), "building the app must not create the home directory or the artifact store"
    assert state.ports_built is False
    assert state.ports is state.ports
    assert state.ports_built is True
