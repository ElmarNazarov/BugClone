# SPDX-License-Identifier: Apache-2.0
"""Real-socket test servers: the BugClone API and the MCP HTTP app under uvicorn on ephemeral loopback ports."""

from __future__ import annotations

import asyncio
import shutil
import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from bugclone_api.app import create_app
from bugclone_api.db import Database
from bugclone_api.db.models import Principal
from bugclone_api.rbac import ALL_SCOPES
from bugclone_api.services import tokens as token_service
from bugclone_api.services._common import utcnow
from bugclone_domain.enums import PrincipalKind
from bugclone_domain.ids import new_id

from .conftest import make_ports, make_settings


def _publish_capsule_key(settings: Any) -> None:
    """Write the public half of a fresh capsule signing key where the worker would (GET /capsules/signing-key)."""
    from bugclone_capsule import generate_signing_keypair

    path = settings.resolved_capsule_public_key_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(generate_signing_keypair()[1])


def bind_loopback() -> socket.socket:
    """Pre-bind an ephemeral loopback port (never the product ports 7460-7462)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]
    assert port not in (7460, 7461, 7462)
    return sock


class UvicornThread:
    def __init__(self, app: Any, sock: socket.socket) -> None:
        self.sock = sock
        self.port: int = sock.getsockname()[1]
        config = uvicorn.Config(app, lifespan="on", log_level="warning", log_config=None, timeout_graceful_shutdown=2)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [sock]}, daemon=True)

    def start(self) -> None:
        self.thread.start()
        deadline = time.monotonic() + 30
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() > deadline:
                raise RuntimeError("test server failed to start")
            time.sleep(0.02)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=15)
        self.sock.close()


@dataclass
class LiveApi:
    url: str
    owner_token: str
    user_token: str
    project_id: str
    server: UvicornThread

    def headers(self, token: str | None = None) -> dict[str, str]:
        return {"Authorization": f"Bearer {token or self.owner_token}"}


async def _seed_tokens(db_url: str) -> tuple[str, str]:
    db = Database(db_url)
    try:
        async with db.transaction() as session:
            _principal, issued, _ = await token_service.ensure_bootstrap_token(
                session, existing_plaintext=None, ttl_days=30
            )
            assert issued is not None
            user = Principal(id=new_id(), kind=PrincipalKind.USER, subject=f"test:dev:{new_id()}", display_name="dev")
            session.add(user)
            await session.flush()
            dev = await token_service.issue(
                session,
                principal_id=user.id,
                name="dev",
                scopes=ALL_SCOPES,
                project_ids=[],
                expires_at=utcnow().replace(year=utcnow().year + 1),
                created_by=None,
            )
        return issued.plaintext, dev.plaintext
    finally:
        await db.dispose()


def start_api(root: Path, template_db: Path) -> LiveApi:
    root.mkdir(parents=True, exist_ok=True)
    db_path = root / "bugclone.db"
    shutil.copyfile(template_db, db_path)
    sock = bind_loopback()
    port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    settings = make_settings(root / "home", db_path, api_url=url)
    owner, dev = asyncio.run(_seed_tokens(settings.database_url))
    _publish_capsule_key(settings)
    server = UvicornThread(create_app(settings, ports=make_ports()), sock)
    server.start()
    with httpx.Client(base_url=url, timeout=30) as client:
        response = client.post("/api/v1/projects", json={"name": "Live"}, headers={"Authorization": f"Bearer {owner}"})
        assert response.status_code == 201, response.text
        project_id = response.json()["id"]
        member = client.post(
            f"/api/v1/projects/{project_id}/members",
            json={"principal_id": _principal_of(client, dev), "role": "developer"},
            headers={"Authorization": f"Bearer {owner}"},
        )
        assert member.status_code in (200, 201), member.text
    return LiveApi(url=url, owner_token=owner, user_token=dev, project_id=project_id, server=server)


def _principal_of(client: httpx.Client, token: str) -> str:
    response = client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200, response.text
    return str(response.json()["id"])
