# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures: migrated template SQLite DB, in-memory sibling ports and an API test environment."""

from __future__ import annotations

import asyncio
import hashlib
import shutil
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.app import create_app
from bugclone_api.db import Database, init_db
from bugclone_api.db.models import Membership, Principal
from bugclone_api.errors import PayloadTooLargeError
from bugclone_api.ports import Ports, ScanOutcome, ValidationOutcome, load_default_ports
from bugclone_api.rbac import ALL_SCOPES
from bugclone_api.services import cases as case_service
from bugclone_api.services import runs as run_service
from bugclone_api.services import tokens as token_service
from bugclone_api.services._common import utcnow
from bugclone_api.settings import Settings
from bugclone_api.state import AppState
from bugclone_domain.enums import (
    ArtifactRole,
    DataClassification,
    DataMode,
    PrincipalKind,
    Role,
    RunKind,
    RunProfile,
    Scope,
)
from bugclone_domain.errors import NotFoundError
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import CaseCreate
from bugclone_domain.models.common import Budgets
from bugclone_domain.models.policy import UploadLimits
from bugclone_domain.protocols import ArtifactRef, ScanReceipt

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


# ------------------------------------------------------------------------------------------ fakes
class InMemoryArtifactStore:
    """Test double for ``bugclone_artifacts.FilesystemCAS`` (same port surface)."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[ArtifactRef, bytes]] = {}
        self.deleted: list[str] = []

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
        published = ref.model_copy(
            update={
                "status": "PUBLISHED",
                "classification": review.classification,
                "storage_key": f"projects/{ref.project_id}/{review.classification.value}/{ref.sha256}",
            }
        )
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
        self.deleted.append(ref.artifact_id)
        return self.objects.pop(ref.artifact_id, None) is not None


async def fake_validate(
    path: Path, declared: str | None, role: ArtifactRole, limits: UploadLimits
) -> ValidationOutcome:
    data = await asyncio.to_thread(path.read_bytes)
    head = data[:16]
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        media = "image/png"
    elif role in (ArtifactRole.SCREENSHOT, ArtifactRole.REFERENCE_SCREENSHOT):
        return ValidationOutcome(
            ok=False, media_type="application/octet-stream", reason="not a supported image", code="unsupported_media"
        )
    else:
        try:
            data.decode("utf-8")
            media = "text/plain"
        except UnicodeDecodeError:
            media = "application/octet-stream"
    return ValidationOutcome(ok=True, media_type=media, metadata={"sniffed": media})


async def fake_scan(path: Path, media_type: str) -> ScanOutcome:
    data = await asyncio.to_thread(path.read_bytes)
    if b"AKIA" in data:
        return ScanOutcome(scanned=True, findings_count=1, finding_kinds=["api_key"], blocked=True)
    return ScanOutcome(scanned=True)


def make_ports(*, store: bool = True, validator: bool = True) -> Ports:
    return Ports(
        store=InMemoryArtifactStore() if store else None,  # type: ignore[arg-type]
        validate_upload=fake_validate if validator else None,
        scan_content=fake_scan,
    )


# ------------------------------------------------------------------------------------------ template DB
@pytest.fixture(scope="session")
def template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("template") / "template.db"

    async def _migrate() -> None:
        db = Database(f"sqlite+aiosqlite:///{path.as_posix()}")
        await init_db(db.engine)
        async with db.engine.begin() as conn:
            await conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
        await db.dispose()

    asyncio.run(_migrate())
    return path


# ------------------------------------------------------------------------------------------ environment
@dataclass
class User:
    id: str
    token: str
    kind: PrincipalKind = PrincipalKind.USER

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


@dataclass
class Env:
    app: Any
    settings: Settings
    state: AppState
    client: httpx.AsyncClient
    owner: User
    ports: Ports
    users: dict[str, User] = field(default_factory=dict)

    @property
    def store(self) -> InMemoryArtifactStore:
        return self.ports.store  # type: ignore[return-value]

    def session(self) -> Any:
        return self.state.db.session()

    def tx(self) -> Any:
        return self.state.db.transaction()

    async def user(
        self,
        name: str,
        *,
        kind: PrincipalKind = PrincipalKind.USER,
        scopes: frozenset[Scope] | None = None,
        project_ids: list[str] | None = None,
        system_roles: list[str] | None = None,
        expires_in: timedelta = timedelta(days=1),
    ) -> User:
        async with self.tx() as session:
            principal = Principal(
                id=new_id(),
                kind=kind,
                subject=f"test:{name}:{new_id()}",
                display_name=name,
                system_roles=system_roles or [],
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
        user = User(principal.id, issued.plaintext, kind)
        self.users[name] = user
        return user

    async def add_member(self, project_id: str, principal_id: str, role: Role) -> None:
        async with self.tx() as session:
            session.add(Membership(id=new_id(), project_id=project_id, principal_id=principal_id, role=role))

    async def create_project(self, name: str = "Demo", user: User | None = None, **extra: Any) -> dict[str, Any]:
        response = await self.client.post(
            "/api/v1/projects", json={"name": name, **extra}, headers=(user or self.owner).headers
        )
        assert response.status_code == 201, response.text
        return response.json()

    async def create_case(self, project_id: str, user: User | None = None, **extra: Any) -> dict[str, Any]:
        body = {"title": "Order total is wrong", "description": "Totals differ", **extra}
        response = await self.client.post(
            f"/api/v1/projects/{project_id}/cases", json=body, headers=(user or self.owner).headers
        )
        assert response.status_code in (200, 201), response.text
        return response.json()

    async def create_run(self, case_id: str, key: str = "run-1", user: User | None = None) -> dict[str, Any]:
        response = await self.client.post(
            f"/api/v1/cases/{case_id}/runs", json={"idempotency_key": key}, headers=(user or self.owner).headers
        )
        assert response.status_code == 202, response.text
        return response.json()

    async def direct_case(self, session: AsyncSession, project_id: str, created_by: str) -> str:
        from bugclone_api.db.models import Project

        project = await session.get(Project, project_id)
        assert project is not None
        case, _ = await case_service.create(
            session,
            project=project,
            created_by=created_by,
            request=CaseCreate(title="direct"),
            redactor=self.ports.redact_text,
        )
        return case.id

    async def direct_run(self, session: AsyncSession, project_id: str, case_id: str, key: str) -> str:
        result = await run_service.enqueue(
            session,
            project_id=project_id,
            case_id=case_id,
            created_by=self.owner.id,
            kind=RunKind.REPRODUCE,
            idempotency_key=key,
            params={},
            profile=RunProfile.LOCAL_TRUSTED,
            data_mode=DataMode.SYNTHETIC_ONLY,
            budgets=Budgets(),
        )
        return result.run.id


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


async def build_env(
    tmp_path: Path, template_db: Path, *, ports: Ports | None = None, real_ports: bool = False, **overrides: Any
) -> AsyncIterator[Env]:
    """``real_ports=True`` wires the real sibling packages (filesystem CAS, bugclone_media, bugclone_privacy)."""
    db_path = tmp_path / "bugclone.db"
    shutil.copyfile(template_db, db_path)
    home = overrides.pop("home", tmp_path / "home")
    settings = make_settings(home, db_path, **overrides)
    if real_ports:
        ports = load_default_ports(settings)
    ports = ports or make_ports()
    app = create_app(settings, ports=ports)
    state: AppState = app.state.bugclone
    await state.ensure_ready()
    async with state.db.transaction() as session:
        principal, issued, _token = await token_service.ensure_bootstrap_token(
            session, existing_plaintext=None, ttl_days=30
        )
        assert issued is not None
    owner = User(principal.id, issued.plaintext)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50123))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield Env(app=app, settings=settings, state=state, client=client, owner=owner, ports=ports)
    await state.close()


@pytest.fixture
async def env(tmp_path: Path, template_db: Path) -> AsyncIterator[Env]:
    async for value in build_env(tmp_path, template_db):
        yield value


def error_code(response: httpx.Response) -> str:
    body = response.json()
    assert set(body) == {"error"}, body
    return str(body["error"]["code"])


@pytest.fixture
def make_env(tmp_path: Path, template_db: Path) -> Any:
    """Factory for environments with custom ports/settings: ``async with make_env(ports=...) as env``."""
    from contextlib import asynccontextmanager

    counter = {"n": 0}

    @asynccontextmanager
    async def factory(*, ports: Ports | None = None, real_ports: bool = False, **overrides: Any) -> AsyncIterator[Env]:
        counter["n"] += 1
        root = tmp_path / f"env{counter['n']}"
        root.mkdir()
        async for value in build_env(root, template_db, ports=ports, real_ports=real_ports, **overrides):
            yield value

    return factory


@pytest.fixture
def code() -> Any:
    """``code(response)`` -> the error envelope's ``error.code`` (asserts the envelope shape)."""
    return error_code
