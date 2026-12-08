"""Wave 4 launcher units without a Docker engine: manifest copies (auth, shared env, fault proxies),
the typed actor-auth declaration, lease renewal that extends the sandbox expiry, and image lookups."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.enums import ApprovalType, RunProfile, SandboxState
from bugclone_domain.errors import BackendUnavailableError, ConflictError
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import LeaseToken
from bugclone_domain.models.faults import FaultProfile
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_runner.constants import (
    LABEL_EXECUTOR_ID,
    LABEL_EXPIRES_AT,
    LABEL_ROLE,
    LABEL_RUNTIME_ID,
    MAX_SANDBOX_LIFETIME_SECONDS,
    ROLE_LEASE,
)
from bugclone_runner.docker_cli import DockerCLI
from bugclone_runner.docker_runner import DockerRunner
from bugclone_runner.naming import epoch_seconds, network_name, project_name
from bugclone_runner.proc import ProcResult
from bugclone_runner.sandbox_state import SandboxRecord, read_record, write_record

RUNTIME_ID = "01a29021-d01a-73e3-9182-c6e625b01a3c"
EXAMPLES = Path(__file__).resolve().parents[3] / "examples"
WAREHOUSE = EXAMPLES / "warehouse-crm"
Responder = Callable[[list[str]], tuple[int, str]]


class FakeDocker(DockerCLI):
    """``docker`` CLI double: records every argv and answers from a responder (no engine)."""

    def __init__(self, respond: Responder | None = None) -> None:
        super().__init__(docker="docker-test-double", env={})
        self.calls: list[list[str]] = []
        self.respond = respond or (lambda args: (0, ""))

    async def run(
        self,
        args: Sequence[str],
        *,
        input_bytes: bytes | None = None,
        timeout_s: float = 60.0,
        max_output: int = 1 << 20,
    ) -> ProcResult:
        argv = [str(a) for a in args]
        self.calls.append(argv)
        code, out = self.respond(argv)
        return ProcResult(argv=argv, returncode=code, stdout=out.encode(), stderr=b"", duration_ms=1)


def _policy() -> ProjectPolicy:
    return ProjectPolicy(allowed_profiles=[RunProfile.LOCAL_TRUSTED, RunProfile.HARDENED, RunProfile.CLUSTER])


def _proxy(service: str = "api", **extra: Any) -> FaultProfile:
    return FaultProfile.model_validate(
        {"target_service": service, "seed": 7, "scenarios": [{"kind": "delay", "delay_ms": 50}], **extra}
    )


def _ready(tmp_path: Path, h: Any, docker: FakeDocker, *, manifest: Any = None, created: datetime | None = None) -> Any:
    runner = DockerRunner(home=tmp_path / "home", docker=docker, executor_id="exec-1")
    manifest = manifest or h.compile_manifest(h.app_spec())
    now = datetime.now(UTC)
    record = SandboxRecord(
        runtime_id=RUNTIME_ID,
        run_id=manifest.run_id,
        project_id=manifest.project_id,
        executor_id="exec-1",
        manifest=manifest,
        status=SandboxState.READY,
        created_at=created or now,
        expires_at=(created or now) + timedelta(seconds=manifest.runtime.ttl_seconds),
        project_name=project_name(RUNTIME_ID),
        network_name=network_name(RUNTIME_ID),
    )
    write_record(runner.home, record)
    return runner


# ------------------------------------------------------------------------- launch manifest copies
@pytest.mark.req("FR-11", "FP-14", "TH-13")
def test_compiled_manifest_copies_auth_shared_env_and_fault_proxies(h: Any) -> None:
    from bugclone_runner.policy import compile_launch_manifest

    services = [
        {**h.app_spec().services[0].model_dump(mode="json")},
        {**h.app_spec().services[1].model_dump(mode="json"), "env_keys": ["DATABASE_URL", "POSTGRES_PASSWORD"]},
    ]
    services[0]["env_keys"] = ["POSTGRES_PASSWORD", "POSTGRES_USER", "POSTGRES_DB"]
    app = h.app_spec(
        services=services,
        synthetic_accounts=["buyer-01", "buyer-02"],
        auth={
            "scheme": "bearer",
            "issue_command": {"service": "api", "argv": ["python", "-m", "app.issue_tokens"], "env": {"X_TEST": "1"}},
            "accounts": ["buyer-01"],
            "token_table": "api_tokens",
        },
        shared_env=[{"name": "POSTGRES_PASSWORD", "services": ["db", "api"]}],
    )
    plain, decision = compile_launch_manifest(app, project_id="prj", run_id="run-1", policy=_policy(), granted=set())
    assert decision.allowed
    assert plain.auth == app.auth and plain.shared_env == app.shared_env and plain.fault_proxies == []
    faulted, decision = compile_launch_manifest(
        app, project_id="prj", run_id="run-1", policy=_policy(), granted=set(), fault_proxies=[_proxy()]
    )
    assert decision.allowed and faulted.fault_proxies == [_proxy()]
    # The approved fault proxies are part of the manifest identity (and so of the approval scope).
    assert faulted.manifest_id != plain.manifest_id


@pytest.mark.req("FR-11", "FP-14", "T-05")
def test_fault_proxies_that_cannot_be_placed_are_violations(h: Any) -> None:
    from bugclone_runner.policy import PolicyRule, compile_launch_manifest, validate_launch_manifest

    no_port = h.app_spec(
        services=[
            *[s.model_dump(mode="json") for s in h.app_spec().services],
            {"name": "worker", "role": "worker", "image": "python:3.12.12-slim-bookworm"},
        ]
    )
    _, decision = compile_launch_manifest(
        no_port, project_id="p", run_id="r", policy=_policy(), granted=set(), fault_proxies=[_proxy("worker")]
    )
    assert [v.rule for v in decision.violations] == [PolicyRule.FAULT_PROXY_INVALID.value]
    manifest, decision = compile_launch_manifest(
        no_port, project_id="p", run_id="r", policy=_policy(), granted=set(), fault_proxies=[_proxy("worker", port=9)]
    )
    assert decision.allowed and manifest.fault_proxies[0].port == 9
    cluster = h.app_spec(
        services=[{"name": "api", "role": "backend", "image": "nginx:1.27.3", "internal_port": 80}],
        database_service=None,
        runtime={"profile": "cluster"},
    )
    _, decision = compile_launch_manifest(
        cluster, project_id="p", run_id="r", policy=_policy(), granted=set(), fault_proxies=[_proxy()]
    )
    assert PolicyRule.FAULT_PROXY_INVALID.value in [v.rule for v in decision.violations]
    stored = h.compile_manifest(h.app_spec())
    tampered = stored.model_copy(update={"fault_proxies": [_proxy("db", port=5432)]})
    assert validate_launch_manifest(tampered).allowed
    reloaded = tampered.model_copy(
        update={"runtime": tampered.runtime.model_copy(update={"profile": RunProfile.CLUSTER})}
    )
    assert not validate_launch_manifest(reloaded).allowed


# ------------------------------------------------------------------------- shared env keys
@pytest.mark.req("FR-12", "TH-13")
def test_shared_env_keys_give_listed_services_one_value_or_a_derived_url(tmp_path: Path, h: Any) -> None:
    from bugclone_runner.envs import SyntheticEnv, load_or_create_key

    services = [
        {
            "name": "db",
            "role": "target_database",
            "image": "postgres:17.5-alpine",
            "internal_port": 5432,
            "env": {"POSTGRES_DB": "crm", "POSTGRES_USER": "crm"},
            "env_keys": ["POSTGRES_PASSWORD"],
            "healthcheck": {"kind": "pg_ready"},
        },
        {
            "name": "api",
            "role": "backend",
            "image": "python:3.12.12-slim-bookworm",
            "internal_port": 8000,
            "env_keys": ["POSTGRES_PASSWORD", "APP_DB_DSN"],
            "healthcheck": {"kind": "http_ready", "path": "/healthz"},
        },
    ]
    app = h.app_spec(
        services=services,
        shared_env=[
            {"name": "POSTGRES_PASSWORD", "services": ["db", "api"]},
            {"name": "APP_DB_DSN", "services": ["api"], "source": "database_url", "derive_from": "db"},
        ],
    )
    manifest = h.compile_manifest(app)
    db, api = manifest.services
    env = SyntheticEnv(
        load_or_create_key(tmp_path / "k"), {"api.POSTGRES_PASSWORD": "bcx-per-service-value-is-ignored"}
    )
    db_env, api_env = env.injected_env(RUNTIME_ID, manifest, db), env.injected_env(RUNTIME_ID, manifest, api)
    assert db_env["POSTGRES_PASSWORD"] == api_env["POSTGRES_PASSWORD"] != "bcx-per-service-value-is-ignored"
    assert api_env["APP_DB_DSN"] == f"postgresql://crm:{db_env['POSTGRES_PASSWORD']}@db:5432/crm"
    supplied = SyntheticEnv(load_or_create_key(tmp_path / "k"), {"POSTGRES_PASSWORD": "bcx-shared-supplied"})
    assert {supplied.injected_env(RUNTIME_ID, manifest, s)["POSTGRES_PASSWORD"] for s in (db, api)} == {
        "bcx-shared-supplied"
    }


# ------------------------------------------------------------------------- actor auth declaration
@pytest.mark.req("FR-28", "TH-13", "FR-10")
async def test_auth_declaration_is_read_from_the_typed_app_spec(h: Any) -> None:
    from bugclone_adapters_apps import get_app_adapter
    from bugclone_domain.protocols import SourceRefInput
    from bugclone_runner.auth import AuthDeclaration

    spec = await get_app_adapter("fastapi-postgres").inspect(
        SourceRefInput(source_id="src-warehouse", snapshot_dir=str(WAREHOUSE))
    )
    typed = AuthDeclaration.from_app_spec(spec)
    legacy = AuthDeclaration.from_snapshot(WAREHOUSE)
    assert legacy is not None
    assert typed.model_dump(exclude={"token_table"}) == legacy.model_dump(exclude={"token_table"})
    assert typed.token_table == "api_tokens" and typed.issues_tokens
    assert AuthDeclaration.coerce(spec) == typed
    assert AuthDeclaration.coerce(spec.auth).accounts == spec.synthetic_accounts
    assert AuthDeclaration.coerce(None) == AuthDeclaration()
    no_accounts = spec.auth.model_copy(update={"accounts": []}) if spec.auth else None
    widened = spec.model_copy(update={"auth": no_accounts})
    assert AuthDeclaration.from_app_spec(widened).accounts == spec.synthetic_accounts


@pytest.mark.req("FR-28", "TH-13")
async def test_tokens_are_minted_from_the_manifest_auth_with_command_flags(tmp_path: Path, h: Any) -> None:
    tokens = {"buyer-01": "wct_buyer01-token-aaaaaaaa", "buyer-02": "wct_buyer02-token-bbbbbbbb"}

    def respond(args: list[str]) -> tuple[int, str]:
        if "exec" in args and "app.issue_tokens" in args:
            return 0, json.dumps(tokens) + "\n"
        return 0, ""

    docker = FakeDocker(respond)
    app = h.app_spec(
        synthetic_accounts=["buyer-01", "buyer-02"],
        auth={
            "scheme": "bearer",
            "issue_command": {
                "service": "api",
                "argv": ["python", "-m", "app.issue_tokens"],
                "env": {"APP_TEST_MODE": "1"},
            },
        },
    )
    runner = _ready(tmp_path, h, docker, manifest=h.compile_manifest(app))
    accounts = await runner.issue_actor_tokens(RUNTIME_ID)
    assert accounts == ["buyer-01", "buyer-02"]
    issue = next(c for c in docker.calls if "app.issue_tokens" in c)
    exec_at = issue.index("exec")
    assert issue[exec_at : exec_at + 4] == ["exec", "-T", "--env", "APP_TEST_MODE=1"]
    assert all("wct_" not in arg for call in docker.calls for arg in call)
    cred = runner.resolve_actor(RUNTIME_ID, "buyer-02")
    assert cred is not None and cred.headers == {"Authorization": f"Bearer {tokens['buyer-02']}"}


# ------------------------------------------------------------------------- lease renewal
@pytest.mark.req("NFR-13", "TH-14", "FR-12")
async def test_renewed_lease_extends_the_expiry_and_labels_a_marker(tmp_path: Path, h: Any) -> None:
    docker = FakeDocker(lambda args: (0, "old-marker\n") if args[:2] == ["volume", "ls"] else (0, ""))
    runner = _ready(tmp_path, h, docker, created=datetime.now(UTC) - timedelta(seconds=1700))
    before = read_record(runner.home, RUNTIME_ID).expires_at
    lease = LeaseToken(lease_id=new_id(), holder="pytest", expires_at=datetime.now(UTC) + timedelta(hours=5))
    ref = await runner.renew_lease(RUNTIME_ID, lease)
    after = read_record(runner.home, RUNTIME_ID)
    assert after.expires_at == ref.expires_at > before
    # capped at one TTL (1800 s) from now
    assert ref.expires_at <= datetime.now(UTC) + timedelta(seconds=1800)
    create = next(c for c in docker.calls if c[:2] == ["volume", "create"])
    labels = dict(arg.split("=", 1) for arg in create if "=" in arg and arg.startswith(("org.", "io.")))
    assert labels[LABEL_ROLE] == ROLE_LEASE and labels[LABEL_RUNTIME_ID] == RUNTIME_ID
    assert labels[LABEL_EXECUTOR_ID] == "exec-1"
    assert labels[LABEL_EXPIRES_AT] == str(epoch_seconds(after.expires_at))
    assert create[-1] == f"{project_name(RUNTIME_ID)}-lease-{epoch_seconds(after.expires_at)}"
    assert ["volume", "rm", "--force", "old-marker"] in docker.calls
    with pytest.raises(ConflictError):
        await runner.renew_lease(RUNTIME_ID, lease.model_copy(update={"lease_id": new_id()}))


@pytest.mark.req("NFR-13", "TH-14")
async def test_renewal_is_bounded_and_fails_closed(tmp_path: Path, h: Any) -> None:
    old = datetime.now(UTC) - timedelta(seconds=MAX_SANDBOX_LIFETIME_SECONDS - 60)
    docker = FakeDocker()
    runner = _ready(tmp_path / "a", h, docker, created=old)
    record = read_record(runner.home, RUNTIME_ID)
    record.expires_at = datetime.now(UTC) + timedelta(seconds=30)
    write_record(runner.home, record)
    lease = LeaseToken(lease_id=new_id(), holder="pytest", expires_at=datetime.now(UTC) + timedelta(hours=2))
    ref = await runner.renew_lease(RUNTIME_ID, lease)
    assert ref.expires_at <= old + timedelta(seconds=MAX_SANDBOX_LIFETIME_SECONDS)
    earlier = lease.model_copy(update={"expires_at": datetime.now(UTC) + timedelta(seconds=1)})
    assert (await runner.renew_lease(RUNTIME_ID, earlier)).expires_at == ref.expires_at  # never moves back
    failing = FakeDocker(lambda args: (1, "") if args[:2] == ["volume", "create"] else (0, ""))
    broken = _ready(tmp_path / "b", h, failing)
    expiry = read_record(broken.home, RUNTIME_ID).expires_at
    with pytest.raises(BackendUnavailableError):
        await broken.renew_lease(RUNTIME_ID, lease)
    assert read_record(broken.home, RUNTIME_ID).expires_at == expiry
    record = read_record(broken.home, RUNTIME_ID)
    record.status = SandboxState.CLEANED
    write_record(broken.home, record)
    with pytest.raises(ConflictError):
        await broken.renew_lease(RUNTIME_ID, lease)


@pytest.mark.req("NFR-13", "TH-14")
async def test_reaper_honours_the_latest_lease_marker(tmp_path: Path) -> None:
    now = datetime.now(UTC)
    past, later = epoch_seconds(now - timedelta(minutes=5)), epoch_seconds(now + timedelta(minutes=30))

    def respond(args: list[str]) -> tuple[int, str]:
        if args[:1] == ["ps"]:
            return 0, f"rt-renewed|{past}|target\nrt-stale|{past}|target\n"
        if args[:2] == ["volume", "ls"] and "--format" in args:
            return 0, f"rt-renewed|{epoch_seconds(now - timedelta(minutes=1))}|lease\nrt-renewed|{later}|lease\n"
        return 0, ""

    runner = DockerRunner(home=tmp_path / "home", docker=FakeDocker(respond), executor_id="exec-1")
    found = await runner._labelled_runtimes()
    assert found["rt-stale"] <= now < found["rt-renewed"]
    assert epoch_seconds(found["rt-renewed"]) == later


@pytest.mark.req("NFR-13", "TH-14")
async def test_kubernetes_renewal_relabels_the_namespace(tmp_path: Path, h: Any, monkeypatch: Any) -> None:
    from bugclone_runner.kubernetes import KubernetesRunner, label_value

    runner = KubernetesRunner(home=tmp_path, kubectl="kubectl-test-double")
    calls: list[list[str]] = []

    async def kubectl(args: list[str], **_: Any) -> ProcResult:
        calls.append(args)
        return ProcResult(argv=args, returncode=0, stdout=b"", stderr=b"", duration_ms=1)

    monkeypatch.setattr(runner, "_kubectl", kubectl)
    manifest = h.compile_manifest(
        h.app_spec(runtime={"profile": "cluster"}, services=[h.app_spec().services[0]], api_service=None)
    )
    now = datetime.now(UTC)
    record = SandboxRecord(
        runtime_id=RUNTIME_ID,
        run_id=manifest.run_id,
        project_id=manifest.project_id,
        executor_id="kubernetes",
        backend="kubernetes",
        manifest=manifest,
        status=SandboxState.READY,
        created_at=now,
        expires_at=now + timedelta(seconds=60),
        project_name=project_name(RUNTIME_ID),
        network_name="bc-ns-test",
    )
    write_record(tmp_path, record)
    lease = LeaseToken(lease_id=new_id(), holder="pytest", expires_at=now + timedelta(seconds=900))
    ref = await runner.renew_lease(RUNTIME_ID, lease)
    epoch = str(epoch_seconds(ref.expires_at))
    assert calls == [
        ["label", "--overwrite", "namespace", "bc-ns-test", f"{LABEL_EXPIRES_AT}={label_value(epoch)}"],
        ["annotate", "--overwrite", "namespace", "bc-ns-test", f"{LABEL_EXPIRES_AT}-full={epoch}"],
    ]


# ------------------------------------------------------------------------- image lookups
@pytest.mark.req("FR-36", "NFR-13")
async def test_image_presence_and_digest_lookups(tmp_path: Path) -> None:
    hub = "sha256:" + "a" * 64
    other = "sha256:" + "b" * 64

    def respond(args: list[str]) -> tuple[int, str]:
        ref = args[-1]
        if ref.startswith("postgres:"):
            return 0, json.dumps([f"mirror.example.test/postgres@{other}", f"postgres@{hub}"])
        if ref == "bugclone/local:dev":
            return 0, "[]" if "{{json .RepoDigests}}" in args else "sha256:" + "c" * 64
        if ref.startswith("busybox@"):
            return 0, "[]"
        return 1, ""

    runner = DockerRunner(home=tmp_path, docker=FakeDocker(respond))
    assert await runner.image_present("postgres:16.16-alpine")
    assert not await runner.image_present("missing/image:1.0")
    assert not await runner.image_present("--help")
    assert await runner.image_digest("postgres:16.16-alpine") == hub
    assert await runner.image_digest("bugclone/local:dev") is None
    assert await runner.image_digest("missing/image:1.0") is None
    assert await runner.image_digest(f"busybox@{other}") == other
    assert await runner.image_digest("-x") is None


@pytest.mark.req("FR-11")
def test_policy_grants_are_unchanged_by_the_new_manifest_fields(h: Any) -> None:
    from bugclone_runner.policy import compile_launch_manifest

    manifest, decision = compile_launch_manifest(
        h.app_spec(),
        project_id="p",
        run_id="r",
        policy=_policy(),
        granted={ApprovalType.ENABLE_DEPENDENCY_EGRESS},
    )
    assert decision.allowed and manifest.build_egress_allowed
    assert "fault_proxies" not in manifest.model_dump(mode="json")
    assert "auth" not in manifest.model_dump(mode="json")
