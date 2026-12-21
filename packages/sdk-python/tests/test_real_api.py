# SPDX-License-Identifier: Apache-2.0
"""The SDK against the REAL ``bugclone_api`` app (temp home, migrated SQLite, in-process ASGI transport).

Every wave-2 route the SDK gained is called through ``BugCloneClient`` and decoded by its typed models; worker
progress (run transitions, fix proposal results, the discovery worker on the in-process warehouse replica) is
simulated through the API's own services, exactly like the API test-suite. Synthetic data only; no Docker.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import shutil
import tarfile
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

pytest.importorskip("bugclone_api", reason="the real-API suite needs the bugclone-api workspace package")
pytest.importorskip("PIL", reason="visual comparison needs Pillow")

from PIL import Image
from sqlalchemy import text

from bugclone_api.app import create_app
from bugclone_api.db import Database, init_db
from bugclone_api.db.models import Artifact, Membership, Principal, Source
from bugclone_api.errors import PayloadTooLargeError
from bugclone_api.ports import Ports, ScanOutcome, ValidationOutcome
from bugclone_api.rbac import ALL_SCOPES
from bugclone_api.services import fix_proposals as fix_service
from bugclone_api.services import runs as run_service
from bugclone_api.services import tokens as token_service
from bugclone_api.services._common import utcnow
from bugclone_api.settings import Settings
from bugclone_domain.enums import (
    ApprovalStatus,
    ApprovalType,
    ArtifactRole,
    ArtifactStatus,
    DataClassification,
    PrincipalKind,
    Role,
    RunStatus,
    Scope,
    SourceKind,
    Verdict,
)
from bugclone_domain.errors import BackendUnavailableError, NotFoundError
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import FindingReproduceOut, FindingReview, IntegrationConfig
from bugclone_domain.models.approvals import ApprovalDecision
from bugclone_domain.models.discovery import DiscoverySpec
from bugclone_domain.models.platform import AdapterManifest
from bugclone_domain.models.policy import UploadLimits
from bugclone_domain.protocols import ArtifactRef, ScanReceipt
from bugclone_sdk import (
    AdapterValidationOut,
    ApprovalRequired,
    BugCloneClient,
    CapsuleManifestOut,
    Conflict,
    FixProposalRecord,
    Forbidden,
    IntegrationPublishRequest,
    IssueCommentTarget,
    ListPage,
    PublicationOut,
    WaitTimeout,
)

API_URL = "http://localhost"
REPO = Path(__file__).resolve().parents[3]
WAREHOUSE = REPO / "examples" / "warehouse-crm"
GH_TOKEN_ENV = "BCTEST_SDK_GH_TOKEN"
DIFF = "--- a/app/totals.py\n+++ b/app/totals.py\n@@ -1 +1 @@\n-total = price\n+total = price - discount\n"


# ------------------------------------------------------------------------------------------ ports (fakes)
class MemoryStore:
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


def _publish_capsule_key(settings: Any) -> None:
    """Write the public half of a fresh capsule signing key where the worker would (GET /capsules/signing-key)."""
    from bugclone_capsule import generate_signing_keypair

    path = settings.resolved_capsule_public_key_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(generate_signing_keypair()[1])


async def _validate(path: Path, declared: str | None, role: ArtifactRole, limits: UploadLimits) -> ValidationOutcome:
    data = await asyncio.to_thread(path.read_bytes)
    media = "image/png" if data.startswith(b"\x89PNG\r\n\x1a\n") else "text/plain"
    return ValidationOutcome(ok=True, media_type=media, metadata={})


async def _scan(path: Path, media_type: str) -> ScanOutcome:
    return ScanOutcome(scanned=True)


# ------------------------------------------------------------------------------------------ environment
@pytest.fixture(scope="session")
def template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("sdk-template") / "template.db"

    async def migrate() -> None:
        db = Database(f"sqlite+aiosqlite:///{path.as_posix()}")
        await init_db(db.engine)
        async with db.engine.begin() as conn:
            await conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
        await db.dispose()

    asyncio.run(migrate())
    return path


@dataclass
class RealApi:
    app: Any
    state: Any
    settings: Settings
    ports: Ports
    http: httpx.AsyncClient
    owner_id: str
    owner_token: str
    clients: list[BugCloneClient] = field(default_factory=list)

    def tx(self) -> Any:
        return self.state.db.transaction()

    def client(self, token: str | None = None) -> BugCloneClient:
        sdk = BugCloneClient(API_URL, token or self.owner_token, http_client=self.http)
        self.clients.append(sdk)
        return sdk

    async def principal(self, name: str, *, kind: PrincipalKind = PrincipalKind.USER) -> tuple[str, str]:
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
                scopes=ALL_SCOPES,
                project_ids=[],
                expires_at=utcnow() + timedelta(days=1),
                created_by=None,
            )
        return principal.id, issued.plaintext

    async def add_member(self, project_id: str, principal_id: str, role: Role) -> None:
        async with self.tx() as session:
            session.add(Membership(id=new_id(), project_id=project_id, principal_id=principal_id, role=role))

    async def complete_run(self, run_id: str, verdict: Verdict = Verdict.NO_REPRODUCTION) -> None:
        async with self.tx() as session:
            await run_service.transition(session, run_id, RunStatus.INGESTING)
            await run_service.transition(session, run_id, RunStatus.PLANNING)
            await run_service.set_outcome(session, run_id, verdict=verdict)
            await run_service.transition(session, run_id, RunStatus.COMPLETED)

    async def source_with_snapshot(self, project_id: str) -> str:
        """Register a source the way ``services.sources`` does (CAS snapshot of the warehouse example)."""
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            for path in sorted(WAREHOUSE.rglob("*")):
                rel = path.relative_to(WAREHOUSE)
                skip = {"__pycache__", "node_modules", ".venv", ".pytest_cache"}
                if path.is_file() and not any(part in skip for part in rel.parts):
                    tar.add(path, arcname=rel.as_posix(), recursive=False)
        data = buffer.getvalue()
        store = self.ports.store
        assert store is not None
        ref = await store.put_bytes(project_id, data, "application/x-tar", DataClassification.PROJECT_RESTRICTED)
        sha = hashlib.sha256(data).hexdigest()
        async with self.tx() as session:
            session.add(
                Artifact(
                    id=ref.artifact_id,
                    project_id=project_id,
                    sha256=sha,
                    media_type="application/x-tar",
                    bytes=len(data),
                    storage_key=ref.storage_key,
                    store_artifact_id=ref.artifact_id,
                    classification=DataClassification.PROJECT_RESTRICTED,
                    status=ArtifactStatus.PUBLISHED,
                    role=ArtifactRole.SOURCE_SNAPSHOT,
                    uploader_id=self.owner_id,
                    original_name="warehouse-crm.tar",
                )
            )
            await session.flush()
            source = Source(
                id=new_id(),
                project_id=project_id,
                kind=SourceKind.GIT_REVISION,
                repo_uri_redacted="https://git.example.test/warehouse-crm.git",
                commit_sha="d" * 40,
                snapshot_artifact_id=ref.artifact_id,
                snapshot_sha256=sha,
                created_by=self.owner_id,
            )
            session.add(source)
            await session.flush()
            return source.id


@pytest.fixture
async def real(tmp_path: Path, template_db: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[RealApi]:
    for name in ("BUGCLONE_TOKEN", "BUGCLONE_API_URL", "BUGCLONE_ALLOW_INSECURE_HTTP"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BUGCLONE_HOME", str(tmp_path / "client-home"))
    db_path = tmp_path / "api.db"
    shutil.copyfile(template_db, db_path)
    settings = Settings(
        home=tmp_path / "api-home",
        database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}",
        auto_migrate=False,
        api_url="http://testserver",
        rate_limit_per_second=1000.0,
        rate_limit_burst=10_000,
        auth_failure_burst=1000,
        sse_poll_interval_seconds=0.05,
        oidc_issuer=None,
        oidc_audience=None,
        oidc_jwks_url=None,
    )
    ports = Ports(store=MemoryStore(), validate_upload=_validate, scan_content=_scan)  # type: ignore[arg-type]
    _publish_capsule_key(settings)
    app = create_app(settings, ports=ports)
    state = app.state.bugclone
    await state.ensure_ready()
    async with state.db.transaction() as session:
        principal, issued, _ = await token_service.ensure_bootstrap_token(session, existing_plaintext=None, ttl_days=30)
        assert issued is not None
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50123))
    async with httpx.AsyncClient(transport=transport, base_url=API_URL) as http:
        env = RealApi(app, state, settings, ports, http, principal.id, issued.plaintext)
        yield env
    await state.close()


def _png(block: tuple[int, int, int, int] | None = None) -> bytes:
    image = Image.new("RGB", (40, 30), (200, 30, 30))
    if block is not None:
        image.paste((20, 20, 220), block)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


# ------------------------------------------------------------------------------------------ identity / lists
@pytest.mark.req("FR-40", "FP-23", "T-23")
async def test_me_reports_the_token_scopes_and_bootstrap_flag(real: RealApi) -> None:
    me = await real.client().me()
    assert me.id == real.owner_id
    assert me.is_bootstrap_admin is True and me.auth_method == "token"
    assert Scope.CASE_WRITE in (me.token_scopes or [])


@pytest.mark.req("FR-40", "FR-04", "T-23", "G-06")
async def test_paged_case_lists_keep_list_semantics_and_cursor(real: RealApi) -> None:
    sdk = real.client()
    project = await sdk.create_project(name="Paging")
    case = await sdk.create_case(project.id, "Paging case")
    for index in range(3):
        artifact = await sdk.upload_artifact(
            project.id, f"line {index}\n".encode(), role="log", filename=f"{index}.log"
        )
        await sdk.attach(case.id, artifact.id, "log")

    first = await sdk.list_case_artifacts(case.id, limit=2)
    assert isinstance(first, ListPage) and isinstance(first, list)
    assert len(first) == 2 and first.next_cursor
    rest = await sdk.list_case_artifacts(case.id, limit=2, cursor=first.next_cursor)
    assert len(rest) == 1 and rest.next_cursor is None
    every = [item async for item in sdk.paginate(sdk.list_case_artifacts, case.id, limit=1)]
    assert sorted(a.artifact.id for a in every) == sorted(a.artifact.id for a in [*first, *rest])

    logs = await sdk.list_project_artifacts(project.id, role="log", limit=10)
    assert len(logs.items) == 3 and all(a.role == ArtifactRole.LOG for a in logs.items)
    assert (await sdk.list_project_artifacts(project.id, role="screenshot")).items == []


@pytest.mark.req("FR-39", "FR-40", "T-23")
async def test_run_events_page_by_sequence_and_project_runs_filter(real: RealApi) -> None:
    sdk = real.client()
    project = await sdk.create_project(name="Events")
    case = await sdk.create_case(project.id, "Events case")
    run = await sdk.start_run(case.id, idempotency_key="run-events")
    await real.complete_run(run.id)

    events = await sdk.list_run_events(run.id)
    assert len(events) >= 3, "queued + transitions are recorded"
    one = await sdk.list_run_events(run.id, limit=1)
    assert len(one) == 1 and one.next_cursor == str(one[0].seq)
    following = await sdk.list_run_events(run.id, limit=1, cursor=one.next_cursor)
    assert following[0].seq > one[0].seq
    walked = [e.seq async for e in sdk.paginate(sdk.list_run_events, run.id, limit=2)]
    assert walked == [e.seq for e in events]

    completed = await sdk.list_project_runs(project.id, status="COMPLETED")
    assert [r.id for r in completed.items] == [run.id]
    assert (await sdk.list_project_runs(project.id, status=RunStatus.QUEUED)).items == []


# ------------------------------------------------------------------------------------------ approvals / capsules
@pytest.mark.req("FR-36", "FR-40", "T-21")
async def test_capsule_manifest_envelope_approvals_and_typed_wait_timeout(real: RealApi, tmp_path: Path) -> None:
    sdk = real.client()
    project = await sdk.create_project(name="Capsules")
    case = await sdk.create_case(project.id, "Capsule case")
    run = await sdk.start_run(case.id, idempotency_key="run-capsule")
    await real.complete_run(run.id)
    capsule = await sdk.request_capsule(run.id, idempotency_key="cap-1")

    with pytest.raises(Conflict):
        await sdk.get_capsule_manifest(capsule.id)
    with pytest.raises(WaitTimeout) as waited:
        await sdk.wait_for_capsule(capsule.id, timeout=0.3, poll_interval=0.05)
    assert isinstance(waited.value, TimeoutError)
    assert (waited.value.resource, waited.value.resource_id) == ("capsule", capsule.id)
    assert waited.value.last is not None and waited.value.last.id == capsule.id

    from bugclone_api.services import artifacts as artifact_service
    from bugclone_api.services import capsules as capsule_service
    from bugclone_domain.enums import CapsuleVariant, ExportGate
    from bugclone_domain.models.capsule import (
        CapsuleFile,
        CapsuleManifest,
        CapsulePrivacy,
        CapsuleRuntime,
        CapsuleSource,
        CapsuleVerification,
    )

    manifest = CapsuleManifest(
        capsule_id=capsule.id,
        case_id=case.id,
        run_id=run.id,
        created_at=utcnow(),
        tool_version="0.9.0",
        capsule_variant=CapsuleVariant.SOURCE_REFERENCE,
        verdict=Verdict.NO_REPRODUCTION,
        source=CapsuleSource(kind=SourceKind.GIT_REVISION, commit="a" * 40),
        runtime=CapsuleRuntime(),
        oracle_sha256="b" * 64,
        verification=CapsuleVerification(),
        privacy=CapsulePrivacy(gate=ExportGate.PASSED),
        files=[CapsuleFile(path="README.md", sha256=hashlib.sha256(b"readme").hexdigest(), bytes=6, role="readme")],
    )
    async with real.tx() as session:
        archive = await artifact_service.store_internal(
            session,
            ports=real.ports,
            project_id=project.id,
            data=b"capsule archive bytes",
            media_type="application/gzip",
            classification=DataClassification.PROJECT_SANITIZED,
            role=ArtifactRole.CAPSULE,
            created_by=real.owner_id,
            original_name="capsule.tar.gz",
        )
        await capsule_service.record_built(
            session,
            capsule_id=capsule.id,
            manifest=manifest,
            artifact_id=archive.id,
            export_gate=ExportGate.PASSED,
            requested_by=real.owner_id,
            approval_ttl_seconds=3600,
        )
    envelope = await sdk.get_capsule_manifest(capsule.id)
    assert isinstance(envelope, CapsuleManifestOut)
    assert envelope.manifest.capsule_id == capsule.id and envelope.manifest_hash == manifest.manifest_hash()

    settled = await sdk.wait_for_capsule(capsule.id, timeout=5, poll_interval=0.05)
    assert settled.pending_approval_id, "the built capsule waits for an EXPORT_CAPSULE approval"
    pending = await sdk.list_case_approvals(case.id, status="pending")
    assert [a.approval_type for a in pending] == [ApprovalType.EXPORT_CAPSULE]
    assert await sdk.list_case_approvals(case.id, status=ApprovalStatus.APPROVED) == []
    inbox = await sdk.list_project_approvals(project.id, status="PENDING", approval_type="EXPORT_CAPSULE")
    assert [a.id for a in inbox.items] == [settled.pending_approval_id]
    typed = await sdk.list_case_approvals(case.id, approval_type=ApprovalType.EXPORT_CAPSULE)
    assert [a.id for a in typed] == [settled.pending_approval_id]
    assert await sdk.list_case_approvals(case.id, approval_type=ApprovalType.LAUNCH_PLAN) == []

    # pending_approval_id is set only while the export is undecided (contracts 0.11)
    with pytest.raises(ApprovalRequired) as pending_error:
        await sdk.download_capsule(capsule.id, tmp_path / "pending.bin")
    assert pending_error.value.approval_id == settled.pending_approval_id
    approval = await sdk.get_approval(settled.pending_approval_id)
    decided = await sdk.decide_approval(
        approval.id, ApprovalDecision(decision="approve", reviewed_scope_hash=approval.scope_hash)
    )
    assert decided.status == ApprovalStatus.APPROVED
    assert (await sdk.get_capsule(capsule.id)).pending_approval_id is None
    path = await sdk.download_capsule(capsule.id, tmp_path / "capsule.bin")
    assert path.read_bytes() == b"capsule archive bytes"
    assert (await sdk.get_approval(approval.id)).status == ApprovalStatus.CONSUMED
    # the single-use approval is spent: the next download link requests a fresh one
    with pytest.raises(ApprovalRequired) as again:
        await sdk.download_capsule(capsule.id, tmp_path / "again.bin")
    assert again.value.approval_id and again.value.approval_id != approval.id
    assert (await sdk.get_capsule(capsule.id)).pending_approval_id == again.value.approval_id
    assert not (tmp_path / "again.bin").exists()


@pytest.mark.req("NFR-25", "FR-40", "T-25")
async def test_download_link_is_absolute_on_the_api_origin(real: RealApi) -> None:
    sdk = real.client()
    project = await sdk.create_project(name="Links")
    artifact = await sdk.upload_artifact(project.id, b"synthetic log line\n", role="log", filename="app.log")
    link = await sdk.create_download_link(artifact.id)
    assert link.url.startswith(f"{API_URL}/api/v1/artifacts/{artifact.id}/download?token=")
    response = await real.http.get(link.url)
    assert response.status_code == 200 and response.content == b"synthetic log line\n"
    assert await sdk.download_artifact(artifact.id) == b"synthetic log line\n"
    assert await sdk.download_artifact_prefix(artifact.id, 9) == (b"synthetic", True)


@pytest.mark.req("FR-39", "FR-40", "T-23")
async def test_run_resume_continues_only_a_run_waiting_for_input(real: RealApi) -> None:
    sdk = real.client()
    project = await sdk.create_project(name="Resume")
    case = await sdk.create_case(project.id, "Needs a HAR")
    run = await sdk.start_run(case.id, idempotency_key="run-resume")
    with pytest.raises(Conflict):
        await sdk.resume_run(run.id, "nothing to resume yet")
    async with real.tx() as session:
        await run_service.transition(session, run.id, RunStatus.INGESTING)
        await run_service.transition(session, run.id, RunStatus.WAITING_INPUT)
    resumed = await sdk.resume_run(run.id, "uploaded the missing HAR")
    assert resumed.id == run.id and resumed.status == RunStatus.WAITING_INPUT  # the worker moves it on
    again = await sdk.resume_run(run.id)
    assert again.id == run.id
    async with real.tx() as session:
        messages = (
            await session.execute(
                text("SELECT COUNT(*) FROM outbox WHERE event_type = 'run.resume' AND aggregate_id = :id"),
                {"id": run.id},
            )
        ).scalar_one()
    assert messages == 1, "one run.resume message per pause (idempotent)"


@pytest.mark.req("FP-32", "FR-40", "T-23")
async def test_masked_view_and_retention_dry_run(real: RealApi) -> None:
    sdk = real.client()
    project = await sdk.create_project(name="Governance")
    document = json.dumps({"orders": [{"id": 1, "status": "shipped"}]}).encode()
    artifact = await sdk.upload_artifact(project.id, document, role="log", filename="orders.json")
    view = await sdk.get_masked_artifact_view(artifact.id)
    assert view.artifact_id == artifact.id and view.project_id == project.id
    assert view.mask in ("redact", "type_only", "drop") and view.content is not None
    retention = await sdk.run_retention(project.id, dry_run=True)
    assert retention.project_id == project.id and retention.dry_run is True
    assert retention.finished_at >= retention.started_at


def _route_served(real: RealApi, method: str, path: str) -> bool:
    """Feature check of the app under test (wave-4 routes land with the API builder's work)."""
    paths = real.app.openapi().get("paths", {})
    return method.lower() in paths.get(path, {})


@pytest.mark.req("TH-12", "FR-36", "T-23")
async def test_signing_key_route_serves_the_published_key(real: RealApi) -> None:
    if not _route_served(real, "GET", "/api/v1/capsules/signing-key"):
        pytest.skip("GET /api/v1/capsules/signing-key is not served by this API build (wave-4 API work not merged)")
    from bugclone_sdk.signing import load_signing_key

    key = await real.client().get_signing_key()
    assert key.algorithm == "ed25519" and load_signing_key(key).key_id == key.key_id


@pytest.mark.req("FP-09", "FR-16", "T-23")
async def test_visual_timeline_route(real: RealApi) -> None:
    if not _route_served(real, "GET", "/api/v1/cases/{case_id}/visual-timeline"):
        pytest.skip("GET /api/v1/cases/{case_id}/visual-timeline is not served by this API build (wave-4 API work)")
    sdk = real.client()
    project = await sdk.create_project(name="Timeline")
    case = await sdk.create_case(project.id, "Banner")
    timeline = await sdk.get_visual_timeline(case.id)
    assert timeline.case_id == case.id and timeline.status in ("NOT_BUILT", "PENDING", "READY", "FAILED")


@pytest.mark.req("FT-06", "FR-40", "T-23")
async def test_conflict_resolution_route(real: RealApi) -> None:
    path = "/api/v1/cases/{case_id}/conflicts/{conflict_id}/resolution"
    if not _route_served(real, "POST", path):
        pytest.skip(f"POST {path} is not served by this API build (wave-4 API work not merged)")
    sdk = real.client()
    project = await sdk.create_project(name="Conflicts")
    case = await sdk.create_case(project.id, "No conflicts")
    assert await sdk.list_conflicts(case.id) == []
    with pytest.raises(NotFoundError):
        await sdk.resolve_conflict(case.id, "missing-conflict", trusted="machine")


# ------------------------------------------------------------------------------------------ experiments / visual
@pytest.mark.req("FP-13", "FR-33", "T-23")
async def test_experiment_lifecycle(real: RealApi) -> None:
    sdk = real.client()
    project = await sdk.create_project(name="Experiments")
    case = await sdk.create_case(project.id, "Flaky totals")
    created = await sdk.create_experiment(case.id, kind="flaky_repeat", attempts=3, seeds=[1, 2], idempotency_key="e1")
    assert created.status == RunStatus.QUEUED and created.result is None
    replay = await sdk.create_experiment(case.id, kind="flaky_repeat", attempts=3, seeds=[1, 2], idempotency_key="e1")
    assert replay.id == created.id
    listed = await sdk.list_experiments(case.id, status="QUEUED")
    assert [e.id for e in listed.items] == [created.id]
    with pytest.raises(WaitTimeout):
        await sdk.wait_for_experiment(created.id, timeout=0.2, poll_interval=0.05)
    cancelled = await sdk.cancel_experiment(created.id)
    assert cancelled.status in (RunStatus.CANCELLING, RunStatus.CANCELLED)
    if cancelled.status == RunStatus.CANCELLED:
        assert (await sdk.wait_for_experiment(created.id, timeout=5, poll_interval=0.05)).status == RunStatus.CANCELLED
    assert (await sdk.get_experiment(created.id)).id == created.id


@pytest.mark.req("FR-16", "T-23")
async def test_visual_comparison_with_masks_and_threshold(real: RealApi) -> None:
    sdk = real.client()
    project = await sdk.create_project(name="Visual")
    case = await sdk.create_case(project.id, "Banner colour")
    expected = await sdk.upload_artifact(project.id, _png(), role="reference_screenshot", filename="expected.png")
    actual = await sdk.upload_artifact(project.id, _png((30, 20, 38, 28)), role="screenshot", filename="actual.png")
    await sdk.attach(case.id, expected.id, "reference_screenshot")
    await sdk.attach(case.id, actual.id, "screenshot")

    different = await sdk.get_visual_comparison(case.id, expected=expected.id, actual=actual.id)
    assert different.conclusion == "DIFFERENT" and different.viewport == (40, 30)
    assert different.diff_artifact_id and different.regions
    masked = await sdk.get_visual_comparison(case.id, masks=[(0.5, 0.5, 1.0, 1.0)], threshold=10)
    assert masked.conclusion == "SAME", masked


# ------------------------------------------------------------------------------------------ fix proposals
@pytest.mark.req("FP-17", "FR-34", "TH-11", "T-21")
async def test_fix_proposal_flow_decodes_queue_states_and_requests_a_pr_approval(
    real: RealApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(GH_TOKEN_ENV, "ghp_SyntheticTestToken000000000000000000")
    sdk = real.client()
    project = await sdk.create_project(name="Fixes")
    case = await sdk.create_case(project.id, "Discount ignored")
    run = await sdk.start_run(case.id, idempotency_key="run-fix")
    await real.complete_run(run.id)

    proposal = await sdk.create_fix_proposal(case.id, run.id, max_context_files=3, idempotency_key="fp-1")
    assert isinstance(proposal, FixProposalRecord)
    assert proposal.status == "PENDING" and not proposal.is_final and proposal.max_context_files == 3
    with pytest.raises(WaitTimeout) as waited:
        await sdk.wait_for_fix_proposal(proposal.id, timeout=0.2, poll_interval=0.05)
    assert waited.value.last_status == "PENDING"

    async with real.tx() as session:
        await fix_service.record_result(
            session,
            ports=real.ports,
            proposal_id=proposal.id,
            result=fix_service.FixProposalResult(
                status="PROPOSED",
                diff=DIFF,
                files=[{"path": "app/totals.py", "content": "total = price - discount\n"}],
                rationale="Apply the discount before computing the total.",
            ),
            created_by=real.owner_id,
        )
    done = await sdk.wait_for_fix_proposal(proposal.id, timeout=5, poll_interval=0.05)
    assert done.status == "PROPOSED" and done.diff_artifact_id and done.files_artifact_id
    assert [p.id for p in (await sdk.list_fix_proposals(case.id, status="proposed")).items] == [proposal.id]

    await sdk.configure_integration(
        project.id,
        "github",
        IntegrationConfig(enabled=True, settings={"repositories": ["acme/shop"]}, secret_ref=f"env:{GH_TOKEN_ENV}"),
    )
    approval = await sdk.request_fix_pull_request(
        proposal.id, repo="acme/shop", base="main", head_branch="bugclone/fix-1", idempotency_key="pr-1"
    )
    assert approval.approval_type == ApprovalType.CREATE_PULL_REQUEST and approval.status == ApprovalStatus.PENDING

    rejected = await sdk.reject_fix_proposal(proposal.id)
    assert rejected.status == "REJECTED" and rejected.is_final
    with pytest.raises(Conflict):
        await sdk.reject_fix_proposal(proposal.id)


# ------------------------------------------------------------------------------------------ integrations
@pytest.mark.req("FR-40", "FP-22", "TH-11")
async def test_integration_configuration_and_report_publication_need_approval(
    real: RealApi, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(GH_TOKEN_ENV, "ghp_SyntheticTestToken000000000000000000")
    sdk = real.client()
    project = await sdk.create_project(name="Integrations")
    case = await sdk.create_case(project.id, "Publish me")
    run = await sdk.start_run(case.id, idempotency_key="run-pub")
    await real.complete_run(run.id)
    config = IntegrationConfig(enabled=True, settings={"repositories": ["acme/shop"]}, secret_ref=f"env:{GH_TOKEN_ENV}")
    await sdk.configure_integration(project.id, "github", config)
    assert [i.provider for i in await sdk.list_integrations(project.id)] == ["github"]
    shown = await sdk.get_integration(project.id, "github")
    assert shown.has_secret is True and "ghp_" not in shown.model_dump_json()

    request = IntegrationPublishRequest(
        run_id=run.id,
        target=IssueCommentTarget(provider="github", container="acme/shop", item="7"),
        idempotency_key="pub-1",
    )
    approval = await sdk.publish_report(project.id, "github", request)
    assert approval.status == ApprovalStatus.PENDING
    publications = await sdk.list_publications(project.id, status="awaiting_approval")
    assert len(publications.items) == 1
    publication = publications.items[0]
    assert isinstance(publication, PublicationOut)
    assert publication.approval_id == approval.id and publication.run_id == run.id
    assert (await sdk.get_publication(publication.id)).destination == publication.destination
    assert (await sdk.list_publications(project.id, status="PUBLISHED")).items == []

    await sdk.delete_integration(project.id, "github")
    assert await sdk.list_integrations(project.id) == []


@pytest.mark.req("FP-24", "TH-07")
async def test_adapter_validation_returns_trust_evidence_and_install_approval(real: RealApi) -> None:
    from types import SimpleNamespace

    real.state.adapter_entry_points = lambda: [
        SimpleNamespace(
            name="acme-widget-pro",
            value="never.imported:factory",
            dist=SimpleNamespace(metadata={"Name": "acme-bugclone-adapter"}, version="1.2.0"),
        )
    ]
    policy = real.settings.home / "adapters"
    policy.mkdir(parents=True, exist_ok=True)
    (policy / "trust-policy.json").write_text(json.dumps({"allowlist": ["acme-bugclone-adapter"]}), encoding="utf-8")
    sdk = real.client()
    project = await sdk.create_project(name="Adapters")

    plain = await sdk.validate_adapter(
        AdapterManifest(kind="app", name="acme-widget", version="1.2.0"), project_id=project.id
    )
    assert isinstance(plain, AdapterValidationOut) and plain.approval_id is None
    pending = await sdk.validate_adapter(
        AdapterManifest(kind="app", name="acme-widget-pro", version="1.2.0"), project_id=project.id
    )
    assert pending.trust_verdict == "approval_required" and pending.approval_id
    assert (await sdk.get_approval(pending.approval_id)).approval_type == ApprovalType.INSTALL_ADAPTER


# ------------------------------------------------------------------------------------------ discovery
@dataclass
class _WorkerCtx:
    settings: Any
    database: Any
    home: Path
    artifacts: Any
    executor_id: str = "bctest-sdk-discovery"
    journal: dict[str, Any] = field(default_factory=dict)

    def runner_factory(self) -> Any:
        raise BackendUnavailableError("Docker engine is not reachable", details={"remediation": "start Docker"})

    async def activity(self, run_id: str | None, logical_key: str, fn: Any, *, scope: str | None = None) -> Any:
        if logical_key not in self.journal:
            self.journal[logical_key] = await fn()
        return self.journal[logical_key]


@pytest.mark.req("BD-01", "BD-15", "BD-17", "FR-40")
async def test_discovery_campaign_findings_review_and_reproduction(real: RealApi, tmp_path: Path) -> None:
    from bugclone_discovery.replicas import WarehouseReplica
    from bugclone_discovery.testing import InProcessSandbox
    from bugclone_discovery.worker import DiscoveryWorker

    sdk = real.client()
    project = await sdk.create_project(name="Discovery")
    source_id = await real.source_with_snapshot(project.id)
    spec = DiscoverySpec.model_validate(
        {
            "project_id": project.id,
            "source_ref": source_id,
            "profile": "compose-pg-chromium",
            "actor_profiles": ["buyer", "warehouse_operator"],
            "allowed_capabilities": ["rest_contract", "store_observation"],
            "strategies": ["model_based", "multi_actor", "async_fault", "boundary_values"],
            "budget": {"max_episodes": 8, "max_actions": 400, "max_wall_seconds": 600},
            "seed": 7,
        }
    )
    campaign = await sdk.create_campaign(project.id, spec, idempotency_key="cmp-1")
    assert campaign.status.value == "QUEUED"
    assert [c.id for c in (await sdk.list_campaigns(project.id, status="QUEUED")).items] == [campaign.id]

    ctx = _WorkerCtx(
        settings=real.settings, database=real.state.db, home=tmp_path / "worker", artifacts=real.ports.store
    )
    worker = DiscoveryWorker(ctx, sandbox_factory=lambda app, info: InProcessSandbox(WarehouseReplica(app)))
    await worker.start({"campaign_id": campaign.id})
    finished = await sdk.wait_for_campaign(campaign.id, timeout=10, poll_interval=0.05)
    assert finished.status.value == "COMPLETED"
    coverage = await sdk.get_campaign_coverage(campaign.id)
    assert coverage.campaign_id == campaign.id and coverage.metrics

    candidates = await sdk.list_campaign_findings(campaign.id, status="CANDIDATE", limit=100)
    assert candidates.items and all(f.status.value == "CANDIDATE" for f in candidates.items)
    review = await sdk.list_campaign_findings(campaign.id, status="NEEDS_ORACLE_REVIEW", limit=100)
    assert review.items
    confirmed = await sdk.review_finding(review.items[0].id, FindingReview(decision="confirm_rule"))
    assert confirmed.status.value == "CANDIDATE"

    handed = await sdk.reproduce_finding(confirmed.id, idempotency_key="repro-1")
    assert isinstance(handed, FindingReproduceOut) and handed.finding_id == confirmed.id and handed.case_id
    again = await sdk.reproduce_finding(confirmed.id, idempotency_key="repro-1")
    assert again.case_id == handed.case_id
    launch = await sdk.list_case_approvals(handed.case_id, status="PENDING")
    assert [a.approval_type for a in launch] == [ApprovalType.LAUNCH_PLAN]
    assert handed.approval_id in (None, launch[0].id)

    bot_id, bot_token = await real.principal("triage-bot", kind=PrincipalKind.SERVICE)
    await real.add_member(project.id, bot_id, Role.DEVELOPER)
    with pytest.raises(Forbidden):
        await real.client(bot_token).review_finding(review.items[0].id, FindingReview(decision="dismiss"))
