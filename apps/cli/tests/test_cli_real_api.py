# SPDX-License-Identifier: Apache-2.0
"""The CLI against the REAL ``bugclone_api`` app served by uvicorn on an ephemeral loopback port.

The API runs in its own thread and event loop (temp home, migrated SQLite, in-memory artifact store); the CLI
talks to it over real HTTP exactly as a user would. Worker progress (run transitions, fix proposal results, the
discovery worker on the in-process warehouse replica) is simulated through the API's own services on the server's
loop. Synthetic data only; no Docker.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import shutil
import socket
import tarfile
import threading
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("bugclone_api", reason="the real-API suite needs the bugclone-api workspace package")
pytest.importorskip("uvicorn", reason="the real-API suite serves the API with uvicorn")
pytest.importorskip("PIL", reason="the visual comparison needs Pillow")

import uvicorn
from PIL import Image
from sqlalchemy import text
from typer.testing import CliRunner, Result

from bugclone_api.app import create_app
from bugclone_api.db import Database, init_db
from bugclone_api.db.models import Artifact, Source
from bugclone_api.errors import PayloadTooLargeError
from bugclone_api.ports import Ports, ScanOutcome, ValidationOutcome
from bugclone_api.services import fix_proposals as fix_service
from bugclone_api.services import runs as run_service
from bugclone_api.services import tokens as token_service
from bugclone_api.settings import Settings
from bugclone_cli.main import app as cli_app
from bugclone_domain.enums import (
    ArtifactRole,
    ArtifactStatus,
    DataClassification,
    RunStatus,
    SourceKind,
    Verdict,
)
from bugclone_domain.errors import BackendUnavailableError, NotFoundError
from bugclone_domain.ids import new_id
from bugclone_domain.models.policy import UploadLimits
from bugclone_domain.protocols import ArtifactRef, ScanReceipt

REPO = Path(__file__).resolve().parents[3]
WAREHOUSE = REPO / "examples" / "warehouse-crm"
GH_TOKEN_ENV = "BCTEST_CLI_GH_TOKEN"
DIFF = "--- a/app/totals.py\n+++ b/app/totals.py\n@@ -1 +1 @@\n-total = price\n+total = price - discount\n"


def _publish_capsule_key(settings: Any) -> None:
    """Write the public half of a fresh capsule signing key where the worker would (GET /capsules/signing-key)."""
    from bugclone_capsule import generate_signing_keypair

    path = settings.resolved_capsule_public_key_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(generate_signing_keypair()[1])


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

    async def get_stream(self, project_id: str, artifact_id: str, principal: Any) -> Any:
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


@pytest.fixture(scope="session")
def template_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("cli-template") / "template.db"

    async def migrate() -> None:
        db = Database(f"sqlite+aiosqlite:///{path.as_posix()}")
        await init_db(db.engine)
        async with db.engine.begin() as conn:
            await conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
        await db.dispose()

    asyncio.run(migrate())
    return path


@dataclass
class LiveApi:
    """The API on ``url`` plus a way to run setup coroutines on the server's own event loop."""

    url: str
    token: str
    owner_id: str
    state: Any
    settings: Settings
    ports: Ports
    loop: asyncio.AbstractEventLoop
    home: Path
    app: Any = None
    runner: CliRunner = field(default_factory=CliRunner)

    def serves(self, method: str, path: str) -> bool:
        """Feature check of the app under test (wave-4 routes land with the API builder's work)."""
        return method.lower() in self.app.openapi().get("paths", {}).get(path, {})

    def run[T](self, factory: Callable[[], Awaitable[T]], timeout: float = 60.0) -> T:
        return asyncio.run_coroutine_threadsafe(_as_coro(factory), self.loop).result(timeout)

    def cli(self, *args: str) -> Result:
        env = {"BUGCLONE_API_URL": self.url, "BUGCLONE_TOKEN": self.token, "BUGCLONE_HOME": str(self.home)}
        return self.runner.invoke(cli_app, list(args), env=env)

    def json(self, *args: str, code: int = 0) -> Any:
        result = self.cli(*args, "--json")
        assert result.exit_code == code, (args, result.exit_code, result.stdout, result.stderr)
        return json.loads(result.stdout)

    def complete_run(self, run_id: str) -> None:
        async def go() -> None:
            async with self.state.db.transaction() as session:
                await run_service.transition(session, run_id, RunStatus.INGESTING)
                await run_service.transition(session, run_id, RunStatus.PLANNING)
                await run_service.set_outcome(session, run_id, verdict=Verdict.NO_REPRODUCTION)
                await run_service.transition(session, run_id, RunStatus.COMPLETED)

        self.run(go)


async def _as_coro[T](factory: Callable[[], Awaitable[T]]) -> T:
    return await factory()


@pytest.fixture
def live(tmp_path: Path, template_db: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LiveApi]:
    for name in ("BUGCLONE_TOKEN", "BUGCLONE_API_URL", "BUGCLONE_ALLOW_INSECURE_HTTP", "CI"):
        monkeypatch.delenv(name, raising=False)
    db_path = tmp_path / "api.db"
    shutil.copyfile(template_db, db_path)
    settings = Settings(
        home=tmp_path / "api-home",
        database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}",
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
    ports = Ports(store=MemoryStore(), validate_upload=_validate, scan_content=_scan)  # type: ignore[arg-type]
    _publish_capsule_key(settings)
    app = create_app(settings, ports=ports)
    state = app.state.bugclone
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False, lifespan="on"))
    ready = threading.Event()
    box: dict[str, Any] = {}

    async def main() -> None:
        box["loop"] = asyncio.get_running_loop()
        await state.ensure_ready()
        async with state.db.transaction() as session:
            principal, issued, _ = await token_service.ensure_bootstrap_token(
                session, existing_plaintext=None, ttl_days=30
            )
        box["owner"] = (principal.id, issued.plaintext)
        serving = asyncio.create_task(server.serve(sockets=[sock]))
        # uvicorn exposes only a ``started`` flag (no event to await).
        while not server.started and not serving.done():  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        ready.set()
        await serving

    def target() -> None:
        try:
            asyncio.run(main())
        except BaseException as exc:  # surfaced to the test thread below
            box["error"] = exc
            ready.set()

    thread = threading.Thread(target=target, name="bctest-cli-api", daemon=True)
    thread.start()
    assert ready.wait(30), "API server did not start"
    if "error" in box:
        raise box["error"]
    owner_id, token = box["owner"]
    try:
        yield LiveApi(
            url=f"http://127.0.0.1:{port}",
            token=token,
            owner_id=owner_id,
            state=state,
            settings=settings,
            ports=ports,
            loop=box["loop"],
            home=tmp_path / "cli-home",
            app=app,
        )
    finally:
        server.should_exit = True
        thread.join(30)
        sock.close()


def _png(block: tuple[int, int, int, int] | None = None) -> bytes:
    image = Image.new("RGB", (40, 30), (200, 30, 30))
    if block is not None:
        image.paste((20, 20, 220), block)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _project_and_case(live: LiveApi, name: str) -> tuple[str, str]:
    project = live.json("project", "create", "--name", name)
    case = live.json("case", "create", "--project", project["id"], "--title", f"{name} case")
    return project["id"], case["id"]


def _completed_run(live: LiveApi, case_id: str) -> str:
    run = live.json("run", "start", case_id)
    live.complete_run(run["id"])
    return str(run["id"])


# ------------------------------------------------------------------------------------------ lists / links
@pytest.mark.req("FR-40", "FR-04", "NFR-25", "T-25", "G-06")
def test_paged_lists_project_artifacts_and_absolute_links(live: LiveApi, tmp_path: Path) -> None:
    project_id, case_id = _project_and_case(live, "Paging")
    for index in range(3):
        log = tmp_path / f"app-{index}.log"
        log.write_text(f"synthetic line {index}\n", encoding="utf-8")
        live.json("case", "attach", case_id, str(log), "--role", "log")

    first = live.json("case", "artifacts", case_id, "--limit", "2")
    assert len(first["items"]) == 2 and first["next_cursor"]
    rest = live.json("case", "artifacts", case_id, "--limit", "2", "--cursor", first["next_cursor"])
    assert len(rest["items"]) == 1 and rest.get("next_cursor") is None
    every = live.json("case", "artifacts", case_id, "--all")
    assert len(every["items"]) == 3

    logs = live.json("artifact", "list", "--project", project_id, "--role", "log")
    assert len(logs["items"]) == 3
    assert live.json("artifact", "list", "--project", project_id, "--role", "screenshot")["items"] == []
    link = live.json("artifact", "link", logs["items"][0]["id"])
    assert link["url"].startswith(f"{live.url}/api/v1/artifacts/{logs['items'][0]['id']}/download?token=")

    members = live.json("project", "member", "list", project_id)
    assert [m["principal_id"] for m in members["items"]] == [live.owner_id]
    tokens = live.json("token", "list", "--limit", "5")
    assert all(t.get("token") is None for t in tokens["items"])


@pytest.mark.req("FR-39", "FR-40", "T-23")
def test_run_events_paging_and_project_run_filters(live: LiveApi) -> None:
    project_id, case_id = _project_and_case(live, "Events")
    run_id = _completed_run(live, case_id)
    one = live.json("run", "events", run_id, "--limit", "1")
    assert len(one["items"]) == 1 and one["next_cursor"] == str(one["items"][0]["seq"])
    following = live.json("events", run_id, "--limit", "1", "--cursor", one["next_cursor"])
    assert following["items"][0]["seq"] > one["items"][0]["seq"]
    every = live.json("events", run_id, "--all")
    assert [e["seq"] for e in every["items"]] == sorted(e["seq"] for e in every["items"])
    assert len(every["items"]) >= 3

    completed = live.json("run", "list", "--project", project_id, "--status", "completed")
    assert [r["id"] for r in completed["items"]] == [run_id]
    assert live.json("run", "list", "--project", project_id, "--status", "queued")["items"] == []
    both = live.cli("run", "list", "--project", project_id, "--case", case_id)
    assert both.exit_code == 13


@pytest.mark.req("FR-40", "T-21")
def test_project_approval_inbox(live: LiveApi) -> None:
    project_id, case_id = _project_and_case(live, "Inbox")
    run_id = _completed_run(live, case_id)
    capsule = live.cli("capsule", "request", run_id, "--json")
    assert capsule.exit_code in (0, 14), capsule.stderr
    plan = {
        "plan_id": "plan-inbox",
        "case_id": case_id,
        "oracle": {
            "oracle_id": "order-total",
            "requests": {"get-order": {"method": "GET", "path": "/orders/1"}},
            "actions": [{"kind": "http", "request": "get-order"}],
            "expected": [{"kind": "http_status", "request": "get-order", "equals": 200}],
            "reference_failure": {"category": "http_error", "predicate": "GET /orders/1 returns 500"},
        },
    }
    plan_file = live.home.parent / "plan.json"
    plan_file.write_text(json.dumps(plan), encoding="utf-8")
    live.json("plan", "submit", case_id, "--file", str(plan_file))
    inbox = live.json("approval", "list", "--project", project_id, "--status", "pending", "--type", "launch-plan")
    assert [a["approval_type"] for a in inbox["items"]] == ["LAUNCH_PLAN"]
    by_case = live.json("approval", "list", "--case", case_id, "--status", "pending")
    assert "LAUNCH_PLAN" in {a["approval_type"] for a in by_case["items"]}
    typed = live.json("approval", "list", "--case", case_id, "--type", "launch-plan", "--all")
    assert typed["items"] and {a["approval_type"] for a in typed["items"]} == {"LAUNCH_PLAN"}
    assert live.cli("approval", "list").exit_code == 13


# ------------------------------------------------------------------------------------------ experiments / visual
@pytest.mark.req("FP-13", "FR-33", "T-22")
def test_experiment_commands(live: LiveApi) -> None:
    _, case_id = _project_and_case(live, "Experiments")
    created = live.json("experiment", "run", case_id, "--kind", "flaky-repeat", "--attempts", "3", "--seed", "1")
    assert created["status"] == "QUEUED"
    listed = live.json("experiment", "list", case_id, "--status", "queued")
    assert [e["id"] for e in listed["items"]] == [created["id"]]
    waited = live.cli("experiment", "wait", created["id"], "--timeout", "1", "--poll", "0.2", "--json")
    assert waited.exit_code == 15, waited.stderr
    assert f"bugclone experiment wait {created['id']}" in waited.stderr
    cancelled = live.json("experiment", "cancel", created["id"])
    assert cancelled["status"] in ("CANCELLING", "CANCELLED")
    assert live.json("experiment", "status", created["id"])["id"] == created["id"]


@pytest.mark.req("FR-16")
def test_case_compare_with_masks_and_threshold(live: LiveApi, tmp_path: Path) -> None:
    _, case_id = _project_and_case(live, "Visual")
    expected = tmp_path / "expected.png"
    expected.write_bytes(_png())
    actual = tmp_path / "actual.png"
    actual.write_bytes(_png((30, 20, 38, 28)))
    live.json("case", "attach", case_id, str(expected), "--role", "reference_screenshot")
    live.json("case", "attach", case_id, str(actual), "--role", "screenshot")
    different = live.json("case", "compare", case_id)
    assert different["conclusion"] == "DIFFERENT" and different["diff_artifact_id"]
    masked = live.json("case", "compare", case_id, "--mask", "0.5,0.5,1,1", "--threshold", "10")
    assert masked["conclusion"] == "SAME"
    assert live.cli("case", "compare", case_id, "--mask", "1,1,0,0").exit_code == 13


# ------------------------------------------------------------------------------------------ fixes / integrations
@pytest.mark.req("FP-17", "TH-11", "T-21")
def test_fix_proposal_commands(live: LiveApi, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(GH_TOKEN_ENV, "ghp_SyntheticTestToken000000000000000000")
    project_id, case_id = _project_and_case(live, "Fixes")
    run_id = _completed_run(live, case_id)
    proposal = live.json("fix", "create", case_id, "--run", run_id, "--max-context-files", "3")
    assert proposal["status"] == "PENDING" and proposal["max_context_files"] == 3
    pending = live.cli("fix", "wait", proposal["id"], "--timeout", "1", "--poll", "0.2", "--json")
    assert pending.exit_code == 15 and f"bugclone fix wait {proposal['id']}" in pending.stderr

    async def generate() -> None:
        async with live.state.db.transaction() as session:
            await fix_service.record_result(
                session,
                ports=live.ports,
                proposal_id=proposal["id"],
                result=fix_service.FixProposalResult(
                    status="PROPOSED",
                    diff=DIFF,
                    files=[{"path": "app/totals.py", "content": "total = price - discount\n"}],
                    rationale="Apply the discount before computing the total.",
                ),
                created_by=live.owner_id,
            )

    live.run(generate)
    done = live.json("fix", "wait", proposal["id"], "--timeout", "10", "--poll", "0.2")
    assert done["status"] == "PROPOSED" and done["diff_artifact_id"]
    assert [p["id"] for p in live.json("fix", "list", case_id, "--status", "proposed")["items"]] == [proposal["id"]]

    live.json(
        "integrations",
        "configure",
        project_id,
        "github",
        "--secret-ref",
        f"env:{GH_TOKEN_ENV}",
        "--setting",
        'repositories=["acme/shop"]',
    )
    approval = live.json(
        "fix", "pull-request", proposal["id"], "--repo", "acme/shop", "--head", "bugclone/fix-1", "--base", "main"
    )
    assert approval["approval_type"] == "CREATE_PULL_REQUEST" and approval["status"] == "PENDING"
    assert live.json("fix", "reject", proposal["id"])["status"] == "REJECTED"
    assert live.cli("fix", "reject", proposal["id"], "--json").exit_code == 13


@pytest.mark.req("FR-40", "FP-22", "TH-11")
def test_integration_commands_and_report_publication(live: LiveApi, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(GH_TOKEN_ENV, "ghp_SyntheticTestToken000000000000000000")
    project_id, case_id = _project_and_case(live, "Integrations")
    run_id = _completed_run(live, case_id)
    configured = live.json(
        "integrations",
        "configure",
        project_id,
        "github",
        "--secret-ref",
        f"env:{GH_TOKEN_ENV}",
        "--setting",
        'repositories=["acme/shop"]',
    )
    assert configured["has_secret"] is True
    listed = live.json("integrations", "list", project_id)
    assert [i["provider"] for i in listed["items"]] == ["github"]
    assert "ghp_" not in json.dumps(live.json("integrations", "show", project_id, "github"))

    approval = live.json(
        "integrations",
        "publish",
        project_id,
        "github",
        "--run",
        run_id,
        "--kind",
        "issue-comment",
        "--repo",
        "acme/shop",
        "--item",
        "7",
    )
    assert approval["status"] == "PENDING"
    publications = live.json("integrations", "publications", project_id, "--status", "awaiting_approval")
    assert [p["approval_id"] for p in publications["items"]] == [approval["id"]]
    shown = live.json("integrations", "publication", publications["items"][0]["id"])
    assert shown["run_id"] == run_id
    bad = live.cli("integrations", "publish", project_id, "github", "--run", run_id, "--kind", "carrier-pigeon")
    assert bad.exit_code == 13
    assert live.json("integrations", "delete", project_id, "github")["deleted"] is True
    assert live.json("integrations", "list", project_id)["items"] == []


@pytest.mark.req("FP-24", "TH-07")
def test_adapters_validate_reports_install_approval(live: LiveApi, tmp_path: Path) -> None:
    from types import SimpleNamespace

    live.state.adapter_entry_points = lambda: [
        SimpleNamespace(
            name="acme-widget-pro",
            value="never.imported:factory",
            dist=SimpleNamespace(metadata={"Name": "acme-bugclone-adapter"}, version="1.2.0"),
        )
    ]
    policy = live.settings.home / "adapters"
    policy.mkdir(parents=True, exist_ok=True)
    (policy / "trust-policy.json").write_text(json.dumps({"allowlist": ["acme-bugclone-adapter"]}), encoding="utf-8")
    project = live.json("project", "create", "--name", "Adapters")
    plain = tmp_path / "plain.yaml"
    plain.write_text("kind: app\nname: acme-widget\nversion: 1.2.0\n", encoding="utf-8")
    assert live.json("adapters", "validate", str(plain), "--project", project["id"])["approval_id"] is None
    third_party = tmp_path / "third-party.yaml"
    third_party.write_text("kind: app\nname: acme-widget-pro\nversion: 1.2.0\n", encoding="utf-8")
    result = live.cli("adapters", "validate", str(third_party), "--project", project["id"], "--json")
    assert result.exit_code == 14, result.stderr
    body = json.loads(result.stdout)
    assert body["trust_verdict"] == "approval_required" and body["approval_id"]
    assert f"bugclone approval review {body['approval_id']}" in result.stderr


# ------------------------------------------------------------------------------------------ discovery
def _register_source(live: LiveApi, project_id: str) -> str:
    buffer = io.BytesIO()
    skip = {"__pycache__", "node_modules", ".venv", ".pytest_cache"}
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for path in sorted(WAREHOUSE.rglob("*")):
            rel = path.relative_to(WAREHOUSE)
            if path.is_file() and not any(part in skip for part in rel.parts):
                tar.add(path, arcname=rel.as_posix(), recursive=False)
    data = buffer.getvalue()

    async def go() -> str:
        store = live.ports.store
        assert store is not None
        ref = await store.put_bytes(project_id, data, "application/x-tar", DataClassification.PROJECT_RESTRICTED)
        sha = hashlib.sha256(data).hexdigest()
        async with live.state.db.transaction() as session:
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
                    uploader_id=live.owner_id,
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
                created_by=live.owner_id,
            )
            session.add(source)
            await session.flush()
            return str(source.id)

    return live.run(go)


@dataclass
class _WorkerCtx:
    settings: Any
    database: Any
    home: Path
    artifacts: Any
    executor_id: str = "bctest-cli-discovery"
    journal: dict[str, Any] = field(default_factory=dict)

    def runner_factory(self) -> Any:
        raise BackendUnavailableError("Docker engine is not reachable", details={"remediation": "start Docker"})

    async def activity(self, run_id: str | None, logical_key: str, fn: Any, *, scope: str | None = None) -> Any:
        if logical_key not in self.journal:
            self.journal[logical_key] = await fn()
        return self.journal[logical_key]


@pytest.mark.req("BD-01", "BD-15", "BD-17", "DT-01")
def test_discovery_commands_against_the_real_routes(live: LiveApi, tmp_path: Path) -> None:
    pytest.importorskip("bugclone_discovery", reason="the discovery worker package is not installed")
    from bugclone_discovery.replicas import WarehouseReplica
    from bugclone_discovery.testing import InProcessSandbox
    from bugclone_discovery.worker import DiscoveryWorker

    project = live.json("project", "create", "--name", "Discovery")
    source_id = _register_source(live, project["id"])
    spec = tmp_path / "discovery.yaml"
    spec.write_text(
        json.dumps(
            {
                "source_ref": source_id,
                "profile": "compose-pg-chromium",
                "actor_profiles": ["buyer", "warehouse_operator"],
                "allowed_capabilities": ["rest_contract", "store_observation"],
                "strategies": ["model_based", "multi_actor", "async_fault", "boundary_values"],
                "budget": {"max_episodes": 8, "max_actions": 400, "max_wall_seconds": 600},
                "seed": 7,
            }
        ),
        encoding="utf-8",
    )
    campaign = live.json("discover", "run", "--project", project["id"], "--spec", str(spec))
    assert campaign["status"] == "QUEUED"
    assert [
        c["id"] for c in live.json("discover", "list", "--project", project["id"], "--status", "queued")["items"]
    ] == [campaign["id"]]

    async def explore() -> None:
        ctx = _WorkerCtx(
            settings=live.settings, database=live.state.db, home=tmp_path / "worker", artifacts=live.ports.store
        )
        worker = DiscoveryWorker(ctx, sandbox_factory=lambda app, info: InProcessSandbox(WarehouseReplica(app)))
        await worker.start({"campaign_id": campaign["id"]})

    live.run(explore, timeout=120)
    gate = live.cli("discover", "wait", campaign["id"], "--timeout", "10", "--poll", "0.5", "--json")
    assert gate.exit_code == 12, gate.stderr  # candidates only: inconclusive gate
    assert json.loads(gate.stdout)["campaign"]["status"] == "COMPLETED"

    candidates = live.json("discover", "findings", campaign["id"], "--status", "candidate", "--all")
    assert candidates["items"] and {f["status"] for f in candidates["items"]} == {"CANDIDATE"}
    review = live.json("discover", "findings", campaign["id"], "--status", "needs-oracle-review", "--all")
    assert review["items"]
    target = review["items"][0]["id"]
    confirmed = live.json("discover", "review", target, "--decision", "confirm-rule")
    assert confirmed["status"] == "CANDIDATE"
    handoff = live.cli("discover", "reproduce", target, "--json")
    assert handoff.exit_code == 0, handoff.stderr
    body = json.loads(handoff.stdout)
    assert (
        body["status"] == "approval_required" and body["case_id"] and body["approval"]["approval_type"] == "LAUNCH_PLAN"
    )
    assert body["plan_id"] == f"discovery-{target}"[:64]
    assert f"bugclone approval review {body['approval']['id']}" in handoff.stderr
    assert live.cli("discover", "findings", campaign["id"], "--severity", "apocalyptic").exit_code == 13
    coverage = live.json("discover", "coverage", campaign["id"])
    assert coverage["campaign_id"] == campaign["id"]
    assert isinstance(
        live.json("invariant", "list", "--project", project["id"], "--review-status", "approved")["items"], list
    )


# ------------------------------------------------------------------------------------------ wave 4 (contracts 0.11)
@pytest.mark.req("FR-24", "FR-40", "T-23")
def test_run_resume_command(live: LiveApi) -> None:
    _, case_id = _project_and_case(live, "Resume")
    run = live.json("run", "start", case_id)
    early = live.cli("run", "resume", run["id"], "--reason", "nothing to resume yet")
    assert early.exit_code == 13 and "CONFLICT" in early.stderr

    async def pause() -> None:
        async with live.state.db.transaction() as session:
            await run_service.transition(session, run["id"], RunStatus.INGESTING)
            await run_service.transition(session, run["id"], RunStatus.WAITING_INPUT)

    live.run(pause)
    resumed = live.json("run", "resume", run["id"], "--reason", "uploaded the missing HAR")
    assert resumed["id"] == run["id"] and resumed["status"] == "WAITING_INPUT"  # the worker moves it on


@pytest.mark.req("FP-32", "FR-40", "T-23")
def test_masked_view_and_retention_commands(live: LiveApi, tmp_path: Path) -> None:
    project_id, case_id = _project_and_case(live, "Governance")
    document = tmp_path / "orders.json"
    document.write_text(json.dumps({"orders": [{"id": 1, "status": "shipped"}]}), encoding="utf-8")
    attached = live.json("case", "attach", case_id, str(document), "--role", "log")
    artifact_id = attached.get("artifact", attached).get("id")
    view = live.json("artifact", "masked-view", artifact_id)
    assert view["artifact_id"] == artifact_id and view["project_id"] == project_id
    assert view["mask"] in ("redact", "type_only", "drop")
    retention = live.json("project", "retention-run", project_id, "--dry-run")
    assert retention["project_id"] == project_id and retention["dry_run"] is True


@pytest.mark.req("TH-12", "FR-36", "T-23")
def test_signing_key_command(live: LiveApi, tmp_path: Path) -> None:
    if not live.serves("GET", "/api/v1/capsules/signing-key"):
        pytest.skip("GET /api/v1/capsules/signing-key is not served by this API build (wave-4 API work not merged)")
    pinned = tmp_path / "signing-key.json"
    key = live.json("capsule", "signing-key", "--output", str(pinned))
    assert key["algorithm"] == "ed25519" and key["key_id"].startswith("sha256:")
    assert json.loads(pinned.read_text(encoding="utf-8"))["key_id"] == key["key_id"]


@pytest.mark.req("FP-09", "FR-16", "T-23")
def test_visual_timeline_command(live: LiveApi) -> None:
    if not live.serves("GET", "/api/v1/cases/{case_id}/visual-timeline"):
        pytest.skip("GET /api/v1/cases/{case_id}/visual-timeline is not served by this API build (wave-4 API work)")
    _, case_id = _project_and_case(live, "Timeline")
    timeline = live.json("visual", "timeline", case_id)
    assert timeline["case_id"] == case_id and timeline["status"] in ("NOT_BUILT", "PENDING", "READY", "FAILED")


@pytest.mark.req("FT-06", "FR-40", "T-23")
def test_conflict_commands(live: LiveApi) -> None:
    path = "/api/v1/cases/{case_id}/conflicts/{conflict_id}/resolution"
    if not live.serves("POST", path):
        pytest.skip(f"POST {path} is not served by this API build (wave-4 API work not merged)")
    _, case_id = _project_and_case(live, "Conflicts")
    listed = live.json("conflict", "list", case_id)
    assert listed["case_id"] == case_id and isinstance(listed["items"], list)
    missing = live.cli("conflict", "resolve", case_id, "cf-none", "--trust", "machine")
    assert missing.exit_code == 13 and "NOT_FOUND" in missing.stderr
