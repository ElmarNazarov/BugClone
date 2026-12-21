# SPDX-License-Identifier: Apache-2.0
"""Serve the REAL ``bugclone_api`` app for the TypeScript SDK's real-API suite (tests/real-api.test.ts).

Usage: ``python harness.py <work-dir>``. The API runs with a temp home and a migrated SQLite database under
``<work-dir>``, an in-memory artifact store and permissive upload validation (the same port doubles as the Python
SDK and CLI real-API suites), served by uvicorn on an ephemeral loopback port.

Protocol (one JSON object per line):

- stdout, first line: ``{"ready": true, "url", "token", "owner_id"}``; ``{"ready": false, "skip": reason}`` when a
  workspace package is missing (the suite is then reported as skipped), or ``{"ready": false, "error": ...}``.
- stdin: ``{"id", "op", ...}`` commands that simulate worker progress through the API's own services (run
  transitions, capsule builds, fix proposal results, the discovery worker on the in-process warehouse replica);
  each gets ``{"id", "ok": true, "result"}`` or ``{"id", "ok": false, "error"}`` on stdout.
- EOF on stdin or ``{"op": "shutdown"}`` stops the server.

Synthetic data only; no Docker; nothing listens beyond 127.0.0.1.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import socket
import sys
import tarfile
import threading
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[4]
WAREHOUSE = REPO / "examples" / "warehouse-crm"


def emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload) + "\n")
    sys.stdout.flush()


try:
    import uvicorn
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
        ArtifactRole,
        ArtifactStatus,
        DataClassification,
        PrincipalKind,
        Role,
        RunStatus,
        SourceKind,
        Verdict,
    )
    from bugclone_domain.errors import BackendUnavailableError, NotFoundError
    from bugclone_domain.ids import new_id
    from bugclone_domain.models.policy import UploadLimits
    from bugclone_domain.protocols import ArtifactRef, ScanReceipt
except ImportError as exc:  # reported as a skip by the TypeScript suite, never as a pass
    emit({"ready": False, "skip": f"the real-API suite needs the uv workspace ({exc.name or exc} is not importable)"})
    raise SystemExit(0) from None

DIFF = "--- a/app/totals.py\n+++ b/app/totals.py\n@@ -1 +1 @@\n-total = price\n+total = price - discount\n"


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


async def _validate(path: Path, declared: str | None, role: ArtifactRole, limits: UploadLimits) -> ValidationOutcome:
    data = await asyncio.to_thread(path.read_bytes)
    media = "image/png" if data.startswith(b"\x89PNG\r\n\x1a\n") else "text/plain"
    return ValidationOutcome(ok=True, media_type=media, metadata={})


async def _scan(path: Path, media_type: str) -> ScanOutcome:
    return ScanOutcome(scanned=True)


@dataclass
class _WorkerCtx:
    settings: Any
    database: Any
    home: Path
    artifacts: Any
    executor_id: str = "bctest-ts-discovery"
    journal: dict[str, Any] = field(default_factory=dict)

    def runner_factory(self) -> Any:
        raise BackendUnavailableError("Docker engine is not reachable", details={"remediation": "start Docker"})

    async def activity(self, run_id: str | None, logical_key: str, fn: Any, *, scope: str | None = None) -> Any:
        if logical_key not in self.journal:
            self.journal[logical_key] = await fn()
        return self.journal[logical_key]


class Harness:
    def __init__(self, work: Path) -> None:
        self.work = work
        self.settings = Settings(
            home=work / "api-home",
            database_url=f"sqlite+aiosqlite:///{(work / 'api.db').as_posix()}",
            auto_migrate=False,
            api_url="http://127.0.0.1",
            rate_limit_per_second=1000.0,
            rate_limit_burst=10_000,
            auth_failure_burst=1000,
            sse_poll_interval_seconds=0.05,
            oidc_issuer=None,
            oidc_audience=None,
            oidc_jwks_url=None,
        )
        self.store = MemoryStore()
        self.ports = Ports(store=self.store, validate_upload=_validate, scan_content=_scan)  # type: ignore[arg-type]
        self.app: Any = None
        self.state: Any = None
        self.owner_id = ""
        self.ops: dict[str, Callable[[dict[str, Any]], Awaitable[Any]]] = {
            "complete_run": self.complete_run,
            "png": self.png,
            "build_capsule": self.build_capsule,
            "fix_result": self.fix_result,
            "trust_adapter": self.trust_adapter,
            "source": self.source,
            "discover": self.discover,
            "principal": self.principal,
            "serves": self.serves,
            "wait_input": self.wait_input,
            "outbox_count": self.outbox_count,
        }

    async def start(self) -> tuple[uvicorn.Server, socket.socket, str]:
        database = Database(self.settings.database_url)
        await init_db(database.engine)
        async with database.engine.begin() as conn:
            await conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
        await database.dispose()
        # The orchestrator worker creates the capsule signing key on first use; do what it does so the
        # API can serve the public half (GET /capsules/signing-key).
        from bugclone_orchestrator.signing import signing_key

        signing_key(self.settings.home)
        self.app = create_app(self.settings, ports=self.ports)
        self.state = self.app.state.bugclone
        await self.state.ensure_ready()
        async with self.state.db.transaction() as session:
            principal, issued, _ = await token_service.ensure_bootstrap_token(
                session, existing_plaintext=None, ttl_days=1
            )
        self.owner_id = principal.id
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(self.app, log_level="warning", access_log=False, lifespan="on"))
        return server, sock, issued.plaintext

    # ------------------------------------------------------------------------------------- operations
    async def complete_run(self, args: dict[str, Any]) -> None:
        verdict = Verdict(args.get("verdict", Verdict.NO_REPRODUCTION.value))
        async with self.state.db.transaction() as session:
            await run_service.transition(session, args["run_id"], RunStatus.INGESTING)
            await run_service.transition(session, args["run_id"], RunStatus.PLANNING)
            await run_service.set_outcome(session, args["run_id"], verdict=verdict)
            await run_service.transition(session, args["run_id"], RunStatus.COMPLETED)

    async def png(self, args: dict[str, Any]) -> str:
        image = Image.new("RGB", (40, 30), (200, 30, 30))
        block = args.get("block")
        if block is not None:
            image.paste((20, 20, 220), tuple(int(v) for v in block))
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return base64.b64encode(buffer.getvalue()).decode("ascii")

    async def build_capsule(self, args: dict[str, Any]) -> dict[str, str]:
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
            capsule_id=args["capsule_id"],
            case_id=args["case_id"],
            run_id=args["run_id"],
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
        async with self.state.db.transaction() as session:
            archive = await artifact_service.store_internal(
                session,
                ports=self.ports,
                project_id=args["project_id"],
                data=b"capsule archive bytes",
                media_type="application/gzip",
                classification=DataClassification.PROJECT_SANITIZED,
                role=ArtifactRole.CAPSULE,
                created_by=self.owner_id,
                original_name="capsule.tar.gz",
            )
            await capsule_service.record_built(
                session,
                capsule_id=args["capsule_id"],
                manifest=manifest,
                artifact_id=archive.id,
                export_gate=ExportGate.PASSED,
                requested_by=self.owner_id,
                approval_ttl_seconds=3600,
            )
        return {"manifest_hash": manifest.manifest_hash()}

    async def fix_result(self, args: dict[str, Any]) -> None:
        async with self.state.db.transaction() as session:
            await fix_service.record_result(
                session,
                ports=self.ports,
                proposal_id=args["proposal_id"],
                result=fix_service.FixProposalResult(
                    status="PROPOSED",
                    diff=DIFF,
                    files=[{"path": "app/totals.py", "content": "total = price - discount\n"}],
                    rationale="Apply the discount before computing the total.",
                ),
                created_by=self.owner_id,
            )

    async def trust_adapter(self, args: dict[str, Any]) -> None:
        from types import SimpleNamespace

        name, distribution = args["entry_point"], args["distribution"]
        self.state.adapter_entry_points = lambda: [
            SimpleNamespace(
                name=name,
                value="never.imported:factory",
                dist=SimpleNamespace(metadata={"Name": distribution}, version=args["version"]),
            )
        ]
        policy = self.settings.home / "adapters"
        policy.mkdir(parents=True, exist_ok=True)
        (policy / "trust-policy.json").write_text(json.dumps({"allowlist": [distribution]}), encoding="utf-8")

    async def source(self, args: dict[str, Any]) -> str:
        project_id = args["project_id"]
        buffer = io.BytesIO()
        skip = {"__pycache__", "node_modules", ".venv", ".pytest_cache"}
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            for path in sorted(WAREHOUSE.rglob("*")):
                rel = path.relative_to(WAREHOUSE)
                if path.is_file() and not any(part in skip for part in rel.parts):
                    tar.add(path, arcname=rel.as_posix(), recursive=False)
        data = buffer.getvalue()
        ref = await self.store.put_bytes(project_id, data, "application/x-tar", DataClassification.PROJECT_RESTRICTED)
        sha = hashlib.sha256(data).hexdigest()
        async with self.state.db.transaction() as session:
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
            return str(source.id)

    async def discover(self, args: dict[str, Any]) -> None:
        from bugclone_discovery.replicas import WarehouseReplica
        from bugclone_discovery.testing import InProcessSandbox
        from bugclone_discovery.worker import DiscoveryWorker

        ctx = _WorkerCtx(
            settings=self.settings, database=self.state.db, home=self.work / "worker", artifacts=self.store
        )
        worker = DiscoveryWorker(ctx, sandbox_factory=lambda app, info: InProcessSandbox(WarehouseReplica(app)))
        await worker.start({"campaign_id": args["campaign_id"]})

    async def principal(self, args: dict[str, Any]) -> dict[str, str]:
        from datetime import timedelta

        kind = PrincipalKind(args.get("kind", "user"))
        async with self.state.db.transaction() as session:
            principal = Principal(
                id=new_id(),
                kind=kind,
                subject=f"test:{args['name']}:{new_id()}",
                display_name=args["name"],
                system_roles=[],
            )
            session.add(principal)
            await session.flush()
            issued = await token_service.issue(
                session,
                principal_id=principal.id,
                name=args["name"],
                scopes=ALL_SCOPES,
                project_ids=[],
                expires_at=utcnow() + timedelta(days=1),
                created_by=None,
            )
            if args.get("project_id"):
                session.add(
                    Membership(
                        id=new_id(),
                        project_id=args["project_id"],
                        principal_id=principal.id,
                        role=Role(args.get("role", Role.DEVELOPER.value)),
                    )
                )
        return {"id": str(principal.id), "token": issued.plaintext}

    async def serves(self, args: dict[str, Any]) -> bool:
        """Feature check of the app under test: wave-4 routes land with the API builder's work."""
        return str(args["method"]).lower() in self.app.openapi().get("paths", {}).get(args["path"], {})

    async def wait_input(self, args: dict[str, Any]) -> None:
        async with self.state.db.transaction() as session:
            await run_service.transition(session, args["run_id"], RunStatus.INGESTING)
            await run_service.transition(session, args["run_id"], RunStatus.WAITING_INPUT)

    async def outbox_count(self, args: dict[str, Any]) -> int:
        async with self.state.db.transaction() as session:
            result = await session.execute(
                text("SELECT COUNT(*) FROM outbox WHERE event_type = :event AND aggregate_id = :id"),
                {"event": args["event_type"], "id": args["aggregate_id"]},
            )
            return int(result.scalar_one())

    # ------------------------------------------------------------------------------------- control loop
    async def control(self, server: uvicorn.Server) -> None:
        loop = asyncio.get_running_loop()
        lines: asyncio.Queue[str] = asyncio.Queue()

        def reader() -> None:  # a daemon thread, so a blocked read never holds up shutdown
            for raw in sys.stdin:
                loop.call_soon_threadsafe(lines.put_nowait, raw)
            loop.call_soon_threadsafe(lines.put_nowait, "")

        threading.Thread(target=reader, name="bctest-ts-control", daemon=True).start()
        while True:
            line = await lines.get()
            if not line:
                break
            if not line.strip():
                continue
            try:
                command = json.loads(line)
            except json.JSONDecodeError:
                emit({"id": None, "ok": False, "error": "command is not JSON"})
                continue
            op = command.get("op")
            if op == "shutdown":
                emit({"id": command.get("id"), "ok": True, "result": None})
                break
            handler = self.ops.get(str(op))
            if handler is None:
                emit({"id": command.get("id"), "ok": False, "error": f"unknown op {op!r}"})
                continue
            try:
                result = await handler(command)
            except Exception as exc:  # reported to the test, which fails on it
                detail = "".join(traceback.format_exception_only(type(exc), exc)).strip()
                emit({"id": command.get("id"), "ok": False, "error": detail})
                continue
            emit({"id": command.get("id"), "ok": True, "result": result})
        server.should_exit = True


async def main(work: Path) -> None:
    harness = Harness(work)
    server, sock, token = await harness.start()
    serving = asyncio.create_task(server.serve(sockets=[sock]))
    # uvicorn exposes only a ``started`` flag (no event to await).
    while not server.started and not serving.done():  # noqa: ASYNC110
        await asyncio.sleep(0.01)
    if serving.done():
        serving.result()
        return
    port = sock.getsockname()[1]
    emit({"ready": True, "url": f"http://127.0.0.1:{port}", "token": token, "owner_id": harness.owner_id})
    control = asyncio.create_task(harness.control(server))
    try:
        await serving
    finally:
        control.cancel()
        sock.close()
        await harness.state.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        emit({"ready": False, "error": "usage: harness.py <work-dir>"})
        raise SystemExit(2)
    workdir = Path(sys.argv[1])
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        asyncio.run(main(workdir))
    except Exception as exc:
        emit({"ready": False, "error": "".join(traceback.format_exception_only(type(exc), exc)).strip()})
        raise SystemExit(1) from None
