# SPDX-License-Identifier: Apache-2.0
"""Fixtures: the REAL ``bugclone_api`` app (temp home, migrated SQLite template) and MCP sessions bound to it.

In-memory MCP sessions use the official SDK's memory transport; the server's REST bridge talks to the API
through ``httpx.ASGITransport`` from a loopback client address. Worker progress (run transitions, capsule
builds, analysis results) is simulated through the API's own services, exactly like the API test-suite.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from mcp.shared.exceptions import McpError
from mcp.shared.memory import create_connected_server_and_client_session
from sqlalchemy import select, text

from bugclone_api.app import create_app
from bugclone_api.db import Database, init_db
from bugclone_api.db.models import Membership, OutboxMessage, Principal
from bugclone_api.errors import PayloadTooLargeError
from bugclone_api.ports import Ports, ScanOutcome, ValidationOutcome
from bugclone_api.rbac import ALL_SCOPES
from bugclone_api.services import analysis as analysis_service
from bugclone_api.services import artifacts as artifact_service
from bugclone_api.services import capsules as capsule_service
from bugclone_api.services import runs as run_service
from bugclone_api.services import tokens as token_service
from bugclone_api.services._common import utcnow
from bugclone_api.settings import Settings
from bugclone_api.state import AppState
from bugclone_domain.enums import (
    ArtifactRole,
    CapsuleVariant,
    DataClassification,
    ExportGate,
    PrincipalKind,
    Role,
    RunStatus,
    Scope,
    SourceKind,
    Verdict,
)
from bugclone_domain.errors import NotFoundError
from bugclone_domain.ids import new_id
from bugclone_domain.models.capsule import (
    CapsuleFile,
    CapsuleManifest,
    CapsulePrivacy,
    CapsuleRuntime,
    CapsuleSource,
    CapsuleVerification,
)
from bugclone_domain.models.policy import UploadLimits
from bugclone_domain.protocols import ArtifactRef, ScanReceipt
from bugclone_mcp.backend import Backend, Caller
from bugclone_mcp.config import OutputLimits, ServerConfig
from bugclone_mcp.server import build_server, fixed_caller
from mcp import ClientSession, types

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
API_TEST_URL = "http://localhost"

PLAN: dict[str, Any] = {
    "plan_id": "plan-1",
    "case_id": None,
    "oracle": {
        "oracle_id": "order-total",
        "requests": {"get-order": {"method": "GET", "path": "/orders/1"}},
        "actions": [{"kind": "http", "request": "get-order"}],
        "expected": [{"kind": "http_status", "request": "get-order", "equals": 200}],
        "reference_failure": {"category": "http_error", "predicate": "GET /orders/1 returns 500", "http_status": 500},
    },
}


def _publish_capsule_key(settings: Any) -> None:
    """Write the public half of a fresh capsule signing key where the worker would (GET /capsules/signing-key)."""
    from bugclone_capsule import generate_signing_keypair

    path = settings.resolved_capsule_public_key_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(generate_signing_keypair()[1])


@pytest.fixture(autouse=True)
def _isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Never touch the developer's ~/.bugclone or inherit their BugClone/MCP configuration."""
    import os

    for key in list(os.environ):
        if key.startswith("BUGCLONE_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BUGCLONE_HOME", str(tmp_path / "client-home"))


# ------------------------------------------------------------------------------------------ fakes
class InMemoryArtifactStore:
    """Artifact store port double (same surface as ``bugclone_artifacts.FilesystemCAS``)."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[ArtifactRef, bytes]] = {}

    async def put_quarantined(self, project_id: str, stream: Any, media_type: str, max_bytes: int) -> ArtifactRef:
        data = bytearray()
        async for chunk in stream:
            data.extend(chunk)
            if len(data) > max_bytes:
                raise PayloadTooLargeError("artifact exceeds limit")
        artifact_id = new_id()
        ref = ArtifactRef(
            artifact_id=artifact_id,
            project_id=project_id,
            sha256=hashlib.sha256(data).hexdigest(),
            bytes=len(data),
            media_type=media_type,
            classification=DataClassification.PROJECT_RESTRICTED,
            status="QUARANTINED",
            storage_key=f"quarantine/{artifact_id}",
        )
        self.objects[artifact_id] = (ref, bytes(data))
        return ref

    async def publish(self, artifact_id: str, review: ScanReceipt) -> ArtifactRef:
        ref, data = self.objects[artifact_id]
        published = ref.model_copy(update={"status": "PUBLISHED", "classification": review.classification})
        self.objects[artifact_id] = (published, data)
        return published

    async def get_stream(self, project_id: str, artifact_id: str, principal: Any) -> AsyncIterator[bytes]:
        ref, data = self.objects.get(artifact_id, (None, b""))
        if ref is None or ref.project_id != project_id:
            raise NotFoundError("artifact not found")
        for start in range(0, len(data), 4096):
            yield data[start : start + 4096]

    async def put_bytes(
        self, project_id: str, data: bytes, media_type: str, classification: DataClassification
    ) -> ArtifactRef:
        artifact_id = new_id()
        sha = hashlib.sha256(data).hexdigest()
        ref = ArtifactRef(
            artifact_id=artifact_id,
            project_id=project_id,
            sha256=sha,
            bytes=len(data),
            media_type=media_type,
            classification=classification,
            status="PUBLISHED",
            storage_key=f"projects/{project_id}/{classification.value}/{sha}",
        )
        self.objects[artifact_id] = (ref, data)
        return ref

    async def read_bytes(self, ref: ArtifactRef) -> bytes:
        return self.objects[ref.artifact_id][1]

    def local_path(self, ref: ArtifactRef) -> Path | None:
        return None

    async def delete(self, ref: ArtifactRef) -> bool:
        return self.objects.pop(ref.artifact_id, None) is not None


async def fake_validate(
    path: Path, declared: str | None, role: ArtifactRole, limits: UploadLimits
) -> ValidationOutcome:
    data = await asyncio.to_thread(path.read_bytes)
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ValidationOutcome(ok=True, media_type="image/png", metadata={})
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return ValidationOutcome(ok=True, media_type="application/octet-stream", metadata={})
    return ValidationOutcome(ok=True, media_type="text/plain", metadata={})


async def fake_scan(path: Path, media_type: str) -> ScanOutcome:
    return ScanOutcome(scanned=True)


def make_ports() -> Ports:
    return Ports(store=InMemoryArtifactStore(), validate_upload=fake_validate, scan_content=fake_scan)


# ------------------------------------------------------------------------------------------ template DB
@pytest.fixture(scope="session")
def template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("mcp-template") / "template.db"

    async def _migrate() -> None:
        db = Database(f"sqlite+aiosqlite:///{path.as_posix()}")
        await init_db(db.engine)
        async with db.engine.begin() as conn:
            await conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
        await db.dispose()

    asyncio.run(_migrate())
    return path


def make_settings(home: Path, db_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "home": home,
        "database_url": f"sqlite+aiosqlite:///{db_path.as_posix()}",
        "auto_migrate": False,
        "api_url": "http://testserver",
        "rate_limit_per_second": 1000.0,
        "rate_limit_burst": 10_000,
        "auth_failure_burst": 1000,
        "sse_poll_interval_seconds": 0.05,
        "oidc_issuer": None,
        "oidc_audience": None,
        "oidc_jwks_url": None,
    }
    values.update(overrides)
    return Settings(**values)


# ------------------------------------------------------------------------------------------ environment
@dataclass
class User:
    id: str
    token: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


@dataclass
class ApiEnv:
    app: Any
    settings: Settings
    state: AppState
    client: httpx.AsyncClient
    owner: User
    ports: Ports
    root: Path
    users: dict[str, User] = field(default_factory=dict)

    def tx(self) -> Any:
        return self.state.db.transaction()

    def session(self) -> Any:
        return self.state.db.session()

    # ------------------------------------------------------------------ principals
    async def user(
        self,
        name: str,
        *,
        kind: PrincipalKind = PrincipalKind.USER,
        scopes: frozenset[Scope] | None = None,
        project_ids: list[str] | None = None,
        expires_in: timedelta = timedelta(days=1),
    ) -> User:
        async with self.tx() as session:
            principal = Principal(
                id=new_id(), kind=kind, subject=f"test:{name}:{new_id()}", display_name=name, system_roles=[]
            )
            session.add(principal)
            await session.flush()
            issued = await token_service.issue(
                session,
                principal_id=principal.id,
                name=name,
                scopes=scopes if scopes is not None else ALL_SCOPES,
                project_ids=project_ids or [],
                expires_at=utcnow() + expires_in,
                created_by=None,
            )
        user = User(principal.id, issued.plaintext)
        self.users[name] = user
        return user

    async def add_member(self, project_id: str, principal_id: str, role: Role) -> None:
        async with self.tx() as session:
            session.add(Membership(id=new_id(), project_id=project_id, principal_id=principal_id, role=role))

    # ------------------------------------------------------------------ REST helpers (setup only)
    async def create_project(self, name: str = "Demo", user: User | None = None) -> dict[str, Any]:
        response = await self.client.post("/api/v1/projects", json={"name": name}, headers=(user or self.owner).headers)
        assert response.status_code == 201, response.text
        return dict(response.json())

    async def create_case(self, project_id: str, user: User | None = None, **extra: Any) -> dict[str, Any]:
        body = {"title": "Order total is wrong", "description": "Totals differ", **extra}
        response = await self.client.post(
            f"/api/v1/projects/{project_id}/cases", json=body, headers=(user or self.owner).headers
        )
        assert response.status_code in (200, 201), response.text
        return dict(response.json())

    async def create_run(self, case_id: str, key: str = "run-setup-1") -> dict[str, Any]:
        response = await self.client.post(
            f"/api/v1/cases/{case_id}/runs", json={"idempotency_key": key}, headers=self.owner.headers
        )
        assert response.status_code == 202, response.text
        return dict(response.json())

    async def upload(
        self, project_id: str, content: bytes, *, name: str, media: str, role: str = "log", user: User | None = None
    ) -> dict[str, Any]:
        response = await self.client.post(
            f"/api/v1/projects/{project_id}/artifacts",
            files={"file": (name, content, media)},
            data={"role": role},
            headers=(user or self.owner).headers,
        )
        assert response.status_code == 201, response.text
        return dict(response.json())

    async def sanitized_artifact(self, project_id: str, data: bytes, *, name: str = "sanitized.log") -> str:
        async with self.tx() as session:
            artifact = await artifact_service.store_internal(
                session,
                ports=self.ports,
                project_id=project_id,
                data=data,
                media_type="text/plain",
                classification=DataClassification.PROJECT_SANITIZED,
                role=ArtifactRole.LOG,
                created_by=self.owner.id,
                original_name=name,
            )
            return str(artifact.id)

    # ------------------------------------------------------------------ worker simulation
    async def complete_run(
        self, run_id: str, *, verdict: Verdict = Verdict.NO_REPRODUCTION, report: dict[str, Any] | None = None
    ) -> None:
        async with self.tx() as session:
            await run_service.transition(session, run_id, RunStatus.INGESTING)
            await run_service.transition(session, run_id, RunStatus.PLANNING)
            await run_service.set_outcome(session, run_id, verdict=verdict, report=report)
            await run_service.transition(session, run_id, RunStatus.COMPLETED)

    async def record_analysis(self, case_id: str, result: Any) -> None:
        async with self.tx() as session:
            jobs = (
                (
                    await session.execute(
                        select(OutboxMessage).where(
                            OutboxMessage.event_type == "case.analyze", OutboxMessage.aggregate_id == case_id
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert jobs, "no queued analysis"
            await analysis_service.record_result(session, analysis_id=jobs[-1].payload["analysis_id"], result=result)

    async def build_capsule(
        self, capsule_id: str, *, project_id: str, run_id: str, case_id: str, gate: ExportGate = ExportGate.PASSED
    ) -> str | None:
        manifest = CapsuleManifest(
            capsule_id=capsule_id,
            case_id=case_id,
            run_id=run_id,
            created_at=utcnow(),
            tool_version="0.9.0",
            capsule_variant=CapsuleVariant.SOURCE_REFERENCE,
            verdict=Verdict.NO_REPRODUCTION,
            source=CapsuleSource(kind=SourceKind.GIT_REVISION, commit="a" * 40),
            runtime=CapsuleRuntime(),
            oracle_sha256="b" * 64,
            verification=CapsuleVerification(),
            privacy=CapsulePrivacy(gate=gate),
            files=[CapsuleFile(path="README.md", sha256=hashlib.sha256(b"readme").hexdigest(), bytes=6, role="readme")],
        )
        async with self.tx() as session:
            archive = await artifact_service.store_internal(
                session,
                ports=self.ports,
                project_id=project_id,
                data=b"capsule archive bytes",
                media_type="application/gzip",
                classification=DataClassification.PROJECT_SANITIZED,
                role=ArtifactRole.CAPSULE,
                created_by=self.owner.id,
                original_name="capsule.tar.gz",
            )
            capsule = await capsule_service.record_built(
                session,
                capsule_id=capsule_id,
                manifest=manifest,
                artifact_id=archive.id,
                export_gate=gate,
                requested_by=self.owner.id,
                approval_ttl_seconds=3600,
            )
            assert capsule.pending_approval_id is None or isinstance(capsule.pending_approval_id, str)
            return capsule.pending_approval_id

    # ------------------------------------------------------------------ MCP
    def backend(self, limits: OutputLimits | None = None) -> Backend:
        config = ServerConfig(api_url=API_TEST_URL, home=self.root / "mcp-home", limits=limits or OutputLimits())
        return Backend(config, http_client=self.client)

    @asynccontextmanager
    async def mcp(
        self, user: User | None = None, *, limits: OutputLimits | None = None
    ) -> AsyncIterator[ClientSession]:
        token = (user or self.owner).token
        backend = self.backend(limits)
        server = build_server(backend, fixed_caller(Caller(token=token, transport="memory")))
        async with create_connected_server_and_client_session(server) as session:
            yield session


async def build_env(root: Path, template_db: Path, **overrides: Any) -> AsyncIterator[ApiEnv]:
    db_path = root / "bugclone.db"
    shutil.copyfile(template_db, db_path)
    settings = make_settings(root / "home", db_path, **overrides)
    ports = make_ports()
    _publish_capsule_key(settings)
    app = create_app(settings, ports=ports)
    state: AppState = app.state.bugclone
    await state.ensure_ready()
    async with state.db.transaction() as session:
        principal, issued, _ = await token_service.ensure_bootstrap_token(session, existing_plaintext=None, ttl_days=30)
        assert issued is not None
    owner = User(principal.id, issued.plaintext)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50123))
    async with httpx.AsyncClient(transport=transport, base_url=API_TEST_URL) as client:
        yield ApiEnv(app=app, settings=settings, state=state, client=client, owner=owner, ports=ports, root=root)
    await state.close()


@pytest.fixture
async def api(tmp_path: Path, template_db: Path) -> AsyncIterator[ApiEnv]:
    async for value in build_env(tmp_path, template_db):
        yield value


# ------------------------------------------------------------------------------------------ assertions
def structured(result: types.CallToolResult) -> dict[str, Any]:
    assert result.isError is False, result.content
    assert result.structuredContent is not None
    return dict(result.structuredContent)


def tool_error(result: types.CallToolResult) -> dict[str, Any]:
    assert result.isError is True, result.structuredContent
    assert result.structuredContent is not None
    error = result.structuredContent["error"]
    assert isinstance(error, dict)
    return error


def resource_json(result: types.ReadResourceResult) -> dict[str, Any]:
    content = result.contents[0]
    assert isinstance(content, types.TextResourceContents)
    return dict(json.loads(content.text))


def error_body(exc: McpError) -> dict[str, Any]:
    """The typed BugClone error body carried in a JSON-RPC error's ``data``."""
    data = exc.error.data
    assert isinstance(data, dict) and isinstance(data.get("error"), dict)
    return dict(data["error"])


Structured = Callable[[types.CallToolResult], dict[str, Any]]
