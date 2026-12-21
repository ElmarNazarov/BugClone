# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the wave-2 integration contracts (no Docker engine required)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from bugclone_runner.compose_render import render_compose, runtime_labels
from bugclone_runner.constants import LABEL_EXECUTOR_ID, LABEL_MANAGED, LABEL_ROLE, LABEL_RUNTIME_ID, ROLE_BROWSER
from bugclone_runner.docker_cli import DockerCLI
from bugclone_runner.docker_runner import DockerRunner
from bugclone_runner.naming import network_name, project_name
from bugclone_runner.sandbox_state import SandboxRecord

RUNTIME_ID = "01a29021-d01a-73e3-9182-c6e625b01a3c"
EXPIRES = datetime(2026, 12, 1, 13, 0, tzinfo=UTC)


def _offline_runner(tmp_path: Path, **kwargs: Any) -> DockerRunner:
    return DockerRunner(home=tmp_path / "home", docker=DockerCLI(docker=str(tmp_path / "no-docker-here")), **kwargs)


def _record(h: Any, manifest: Any = None) -> SandboxRecord:
    manifest = manifest or h.compile_manifest(h.app_spec())
    return SandboxRecord(
        runtime_id=RUNTIME_ID,
        run_id=manifest.run_id,
        project_id=manifest.project_id,
        executor_id="exec-1",
        manifest=manifest,
        created_at=EXPIRES,
        expires_at=EXPIRES,
        project_name=project_name(RUNTIME_ID),
        network_name=network_name(RUNTIME_ID),
    )


# ------------------------------------------------------------------------------------- labels
@pytest.mark.req("TH-14", "NFR-13")
def test_every_launcher_resource_carries_the_managed_label(tmp_path: Path, h: Any) -> None:
    manifest = h.compile_manifest(h.app_spec())
    labels = runtime_labels(manifest, runtime_id=RUNTIME_ID, executor_id="exec-1", expires_at=EXPIRES, lease_id=None)
    assert labels[LABEL_MANAGED] == "true"
    assert labels[LABEL_RUNTIME_ID] == RUNTIME_ID and labels[LABEL_EXECUTOR_ID] == "exec-1"
    doc = render_compose(
        manifest,
        runtime_id=RUNTIME_ID,
        executor_id="exec-1",
        expires_at=EXPIRES,
        built_images={"api": "bc-x-api:sandbox"},
        env_files={},
        lease_id=None,
    )
    assert doc["networks"]["sandbox"]["labels"][LABEL_MANAGED] == "true"
    for svc in doc["services"].values():
        assert svc["labels"][LABEL_MANAGED] == "true"
    runner = _offline_runner(tmp_path)
    args = runner._label_args(_record(h, manifest), ROLE_BROWSER)
    pairs = {args[i + 1] for i in range(0, len(args), 2) if args[i] == "--label"}
    assert f"{LABEL_MANAGED}=true" in pairs and f"{LABEL_ROLE}={ROLE_BROWSER}" in pairs
    assert f"{LABEL_RUNTIME_ID}={RUNTIME_ID}" in pairs


# ------------------------------------------------------------------------------------- own-transaction scripts
@pytest.mark.req("FR-28", "T-07")
def test_seed_scripts_with_their_own_transaction_run_unwrapped() -> None:
    from bugclone_runner.postgres import COUNTS_MARKER, OWN_TX_PREAMBLE_LINES, own_transaction_script, row_counts_script
    from bugclone_runner.sqltext import SqlTextError, has_transaction_control

    seed = "BEGIN;\nINSERT INTO a VALUES (1);\nSELECT setval(pg_get_serial_sequence('a', 'id'), 1);\nCOMMIT"
    assert has_transaction_control(seed)
    assert not has_transaction_control("INSERT INTO a VALUES ('BEGIN;'); -- COMMIT;")
    assert not has_transaction_control("SELECT $$ COMMIT $$;")
    script = own_transaction_script(seed)
    lines = script.splitlines()
    assert lines[0] == "\\set VERBOSITY sqlstate" and OWN_TX_PREAMBLE_LINES == 1
    assert lines[OWN_TX_PREAMBLE_LINES] == "BEGIN;" and lines[-1] == "COMMIT;"
    assert "SET CONSTRAINTS" not in script and COUNTS_MARKER not in script
    for bad in ("BEGIN;\n\\! id\nCOMMIT;", "BEGIN; COPY t FROM PROGRAM 'id'; COMMIT;"):
        with pytest.raises(SqlTextError):
            own_transaction_script(bad)
    counts = row_counts_script()
    assert "BEGIN READ ONLY;" in counts and counts.rstrip().endswith("ROLLBACK;") and COUNTS_MARKER in counts


@pytest.mark.req("FR-28", "T-07")
def test_rendered_datastore_fixture_is_an_own_transaction_script() -> None:
    import json

    from bugclone_datastores import dependency_groups, get_datastore_adapter
    from bugclone_domain.models.dataset import DatasetSchema, Fixture
    from bugclone_runner.postgres import own_transaction_script
    from bugclone_runner.sqltext import has_transaction_control

    root = Path(__file__).resolve().parents[3] / "examples" / "demo-order-system" / "reference"
    schema = DatasetSchema.model_validate(json.loads((root / "dataset-schema.json").read_text(encoding="utf-8")))
    fixture = Fixture.model_validate(json.loads((root / "fixture.json").read_text(encoding="utf-8")))
    adapter = get_datastore_adapter("postgresql")
    rendered = adapter.render_fixture(schema, fixture, dependency_groups(schema, fixture.tables))
    assert has_transaction_control(rendered)
    own_transaction_script(rendered)  # passes the static checks unchanged
    seed = (root / "seed.sql").read_text(encoding="utf-8")
    assert has_transaction_control(seed)
    own_transaction_script(seed)


# ------------------------------------------------------------------------------------- seed plans
EXAMPLES = Path(__file__).resolve().parents[3] / "examples"


class ScriptedRunner(DockerRunner):
    """DockerRunner whose in-container execs are answered by a script (no Docker engine)."""

    def __init__(self, home: Path, answer: Any) -> None:
        super().__init__(home=home, docker=DockerCLI(docker=str(home / "no-docker-here")))
        self.calls: list[tuple[str, list[str], bytes | None]] = []
        self.answer = answer

    async def _exec_service(  # type: ignore[override]
        self,
        record: Any,
        service: str,
        argv: list[str],
        *,
        timeout_s: float,
        input_bytes: bytes | None = None,
        workdir: str | None = None,
        max_output: int = 1024 * 1024,
    ) -> Any:
        from bugclone_runner.proc import ProcResult

        self.calls.append((service, list(argv), input_bytes))
        code, out, err = self.answer(service, argv, input_bytes or b"")
        return ProcResult(argv=argv, returncode=code, stdout=out, stderr=err, duration_ms=1)


def _ready_runner(tmp_path: Path, h: Any, answer: Any, services: list[dict[str, Any]] | None = None) -> Any:
    from bugclone_domain.enums import SandboxState
    from bugclone_runner.sandbox_state import write_record

    runner = ScriptedRunner(tmp_path / "home", answer)
    app = (
        h.app_spec(services=services, database_service=services[0]["name"], api_service=None)
        if services
        else h.app_spec()
    )
    manifest = h.compile_manifest(app)
    record = _record(h, manifest)
    record.status = SandboxState.READY
    record.expires_at = datetime(2099, 1, 1, tzinfo=UTC)
    write_record(runner.home, record)
    return runner


def _seed_plan(fmt: str, store: str = "db", schema: bool = True) -> Any:
    from bugclone_domain.protocols import SeedPlan

    phases = [["schema_sql:schema.sql"]] if schema else []
    return SeedPlan(store=store, format=fmt, statements_ref="art-1", load_order=[*phases, ["fixture:art-1"]])


@pytest.mark.req("FR-28", "T-07", "DT-01")
async def test_fixture_json_seed_plan_is_rendered_by_the_datastore_adapter(tmp_path: Path, h: Any) -> None:
    import json

    ref = EXAMPLES / "demo-order-system" / "reference"

    def answer(service: str, argv: list[str], data: bytes) -> tuple[int, bytes, bytes]:
        if b"BCROWCOUNTS" in data and b"BEGIN READ ONLY" in data:
            return 0, b'BCROWCOUNTS:{"public.customers": 40, "public.orders": 360}', b""
        return 0, b"", b""

    runner = _ready_runner(tmp_path, h, answer)
    result = await runner.load_seed_plan(
        RUNTIME_ID,
        _seed_plan("fixture_json"),
        fixture=(ref / "fixture.json").read_bytes(),
        schema_sql=(EXAMPLES / "demo-order-system" / "schema.sql").read_text(encoding="utf-8"),
        dataset_schema=json.loads((ref / "dataset-schema.json").read_text(encoding="utf-8")),
    )
    assert result["loaded"] and result["own_transaction"] and result["reset"] and result["engine"] == "postgresql"
    assert result["row_counts"] == {"public.customers": 40, "public.orders": 360} and result["total_rows"] == 400
    reset, load, counts = runner.calls
    assert "--single-transaction" in reset[1] and b"DROP SCHEMA" in (reset[2] or b"")
    assert "--single-transaction" not in load[1]
    body = (load[2] or b"").decode()
    assert body.startswith("\\set VERBOSITY sqlstate\n-- BugClone fixture load script (engine: postgresql)")
    assert "\nBEGIN;\n" in body and "\nCOMMIT;\n" in body and "setval" in body
    assert body.index('"public"."customers"') < body.index('"public"."orders"')
    assert b"BCROWCOUNTS" in (counts[2] or b"")


@pytest.mark.req("FR-28", "T-07", "DT-01")
async def test_seed_plan_rejections_are_results_without_values(tmp_path: Path, h: Any) -> None:
    from bugclone_domain.errors import ValidationFailedError

    runner = _ready_runner(tmp_path, h, lambda *_: (0, b"", b""))
    schema = (EXAMPLES / "demo-order-system" / "reference" / "dataset-schema.json").read_text(encoding="utf-8")
    bogus = {"schema_version": "bugclone.fixture.v1", "tables": {"public.nope": [{"secret": "s3cr3t-value"}]}}
    result = await runner.load_seed_plan(
        RUNTIME_ID, _seed_plan("fixture_json", schema=False), fixture=bogus, dataset_schema=schema
    )
    assert not result["loaded"] and result["error_class"] == "fixture_rejected"
    assert result["detail"]["kind"] == "unknown_table" and "s3cr3t" not in repr(result)
    assert runner.calls == []
    with pytest.raises(ValidationFailedError):  # the plan names a schema phase but none was given
        await runner.load_seed_plan(RUNTIME_ID, _seed_plan("sql"), fixture="INSERT INTO t VALUES (1);")
    with pytest.raises(ValidationFailedError):
        await runner.load_seed_plan(RUNTIME_ID, _seed_plan("json_documents", schema=False), fixture="{}")


@pytest.mark.req("FR-28", "TH-13")
async def test_mysql_and_mongo_seed_paths_keep_secrets_in_the_container(tmp_path: Path, h: Any) -> None:
    from bugclone_domain.errors import BackendUnavailableError
    from bugclone_runner.seeding import MONGO_AUTH_SCRIPT, MYSQL_ROOT_PWD_SCRIPT

    services = [
        {
            "name": "mysql",
            "role": "target_database",
            "image": "mysql:8.4",
            "internal_port": 3306,
            "env": {"MYSQL_DATABASE": "shop"},
            "env_keys": ["MYSQL_ROOT_PASSWORD"],
            "healthcheck": {"kind": "mysql_ready"},
        },
        {
            "name": "mongo",
            "role": "target_database",
            "image": "mongo:7.0",
            "internal_port": 27017,
            "env": {"MONGO_INITDB_ROOT_USERNAME": "root"},
            "env_keys": ["MONGO_INITDB_ROOT_PASSWORD"],
            "healthcheck": {"kind": "mongo_ready"},
        },
    ]
    runner = _ready_runner(tmp_path, h, lambda *_: (0, b"{}\n", b""), services=services)
    result = await runner.load_seed_plan(
        RUNTIME_ID,
        _seed_plan("sql", store="mysql"),
        fixture="INSERT INTO t VALUES (1);",
        schema_sql="CREATE TABLE t (id INT PRIMARY KEY);",
    )
    assert result["loaded"] and result["engine"] == "mysql" and result["reset"]
    reset, load = runner.calls
    assert reset[1][:4] == ["sh", "-c", MYSQL_ROOT_PWD_SCRIPT, "sh"] and "--database=shop" in reset[1]
    assert b"DROP DATABASE IF EXISTS `shop`" in (reset[2] or b"") and load[2] == b"INSERT INTO t VALUES (1);"
    fixture = {"schema_version": "bugclone.fixture.v1", "tables": {"app.items": [{"_id": "a1", "n": 1}]}}
    runner.calls.clear()
    with pytest.raises(BackendUnavailableError):  # the scripted introspection document is empty
        await runner.load_seed_plan(
            RUNTIME_ID, _seed_plan("json_documents", store="mongo", schema=False), fixture=fixture
        )
    write, run_reset = runner.calls[0], runner.calls[1]
    assert write[1][:3] == ["sh", "-c", 'umask 077 && cat > "$1"'] and b"dropDatabase" in (write[2] or b"")
    assert run_reset[1][:3] == ["sh", "-c", MONGO_AUTH_SCRIPT] and "mongodb://127.0.0.1:27017/app" in run_reset[1]
    secret = runner.env.synthetic(RUNTIME_ID, "MYSQL_ROOT_PASSWORD")
    mongo_secret = runner.env.synthetic(RUNTIME_ID, "MONGO_INITDB_ROOT_PASSWORD")
    assert all(secret not in " ".join(c[1]) and mongo_secret not in " ".join(c[1]) for c in runner.calls)


@pytest.mark.req("FR-28")
def test_seed_helpers_classify_without_echoing_messages() -> None:
    from bugclone_runner.seeding import parse_load_order, parse_mongo_error, parse_mysql_error

    phases = parse_load_order([["schema_sql:schema.sql"], ["fixture:art-9"]])
    assert phases.schema_paths == ["schema.sql"] and phases.fixture_refs == ["art-9"]
    err = parse_mysql_error("ERROR 1062 (23000) at line 7: Duplicate entry 'alice@example.invalid' for key 'u'")
    assert err == {"sqlstate": "23000", "error_class": "unique_violation", "line": 7, "code": "1062"}
    assert parse_mongo_error("MongoBulkWriteError: E11000 duplicate key { email: 'x' }")["error_class"] == (
        "unique_violation"
    )
    assert "alice" not in repr(err)


# ------------------------------------------------------------------------------------- synthetic auth
WAREHOUSE = EXAMPLES / "warehouse-crm"
TOKENS = {
    "buyer-01": "wct_buyer01-token-aaaaaaaa",
    "buyer-02": "wct_buyer02-token-bbbbbbbb",
    "operator-01": "wct_operator01-token-cccc",
    "operator-02": "wct_operator02-token-dddd",
    "test-admin-01": "wct_admin01-token-eeeeeeee",
}


@pytest.mark.req("FR-28", "TH-13")
def test_auth_declaration_is_read_from_the_app_manifest() -> None:
    from bugclone_runner.auth import AuthDeclaration

    decl = AuthDeclaration.from_manifest_file(WAREHOUSE / "bugclone.app.yaml")
    assert decl.issues_tokens and decl.scheme == "bearer" and decl.header == "Authorization"
    assert decl.service == "api" and decl.argv[:3] == ["python", "-m", "app.issue_tokens"]
    assert decl.accounts == sorted(TOKENS) and decl.timeout_s == 60
    assert AuthDeclaration.from_snapshot(WAREHOUSE) == decl
    assert AuthDeclaration.from_snapshot(EXAMPLES / "demo-api") is not None
    assert not AuthDeclaration.from_snapshot(EXAMPLES / "demo-api").issues_tokens  # type: ignore[union-attr]


@pytest.mark.req("TH-13")
def test_token_map_validation_never_echoes_tokens() -> None:
    import json

    from bugclone_domain.errors import ValidationFailedError
    from bugclone_runner.auth import parse_token_map

    out = ("warming up\n" + json.dumps(TOKENS) + "\n").encode()
    assert parse_token_map(out, expected=["operator-01"]) == {"operator-01": TOKENS["operator-01"]}
    for bad in (
        b"not json",
        b"[1, 2]",
        json.dumps({"Bad Account": "wct_xxxxxxxxxxxx"}).encode(),
        json.dumps({"operator-01": "has space token!!"}).encode(),
        json.dumps({"operator-01": "short"}).encode(),
    ):
        with pytest.raises(ValidationFailedError) as err:
            parse_token_map(bad)
        assert "wct_" not in repr(err.value) and "space token" not in repr(err.value.details)
    with pytest.raises(ValidationFailedError) as missing:
        parse_token_map(json.dumps({"buyer-01": TOKENS["buyer-01"]}).encode(), expected=["operator-01"])
    assert missing.value.details == {"accounts": ["operator-01"]}


@pytest.mark.req("FR-28", "TH-13")
async def test_issued_tokens_are_injected_for_actors_and_redacted(tmp_path: Path, h: Any) -> None:
    import json

    from bugclone_domain.compile import compile_executable_plan
    from bugclone_domain.models.oracle import OracleSpec
    from bugclone_runner.auth import AuthDeclaration

    def answer(service: str, argv: list[str], data: bytes) -> tuple[int, bytes, bytes]:
        if argv == ["timeout", "5", "true"]:
            return 0, b"", b""
        assert argv[:4] == ["timeout", "-s", "KILL", "60"] and argv[4:7] == ["python", "-m", "app.issue_tokens"]
        return 0, json.dumps(TOKENS).encode() + b"\n", b""

    runner = _ready_runner(tmp_path, h, answer)
    decl = AuthDeclaration.from_manifest_file(WAREHOUSE / "bugclone.app.yaml")
    accounts = await runner.issue_actor_tokens(RUNTIME_ID, decl)
    assert accounts == sorted(TOKENS)
    cred = runner.resolve_actor(RUNTIME_ID, "operator-01")
    assert cred is not None and cred.headers == {"Authorization": f"Bearer {TOKENS['operator-01']}"}
    import yaml

    spec = OracleSpec.model_validate(yaml.safe_load((WAREHOUSE / "oracle.yaml").read_text(encoding="utf-8")))
    _, plan = compile_executable_plan(spec)
    record = runner._record(RUNTIME_ID)
    from bugclone_domain.protocols import ExecutionLimits

    ctx = runner._context(
        record,
        plan,
        run_id="r",
        candidate_hash=None,
        variables={},
        timeout_ms=5000,
        limits=ExecutionLimits(),
        bodies=None,
        event_plans=None,
    )
    assert ctx.actors["operator-01"].headers["Authorization"].endswith(TOKENS["operator-01"])
    leaked = f"stdout: Bearer {TOKENS['operator-01']} and {TOKENS['buyer-02']}"
    redacted = runner._redact(record, leaked)
    assert "wct_" not in redacted and redacted.count("[REDACTED]") == 2
    await runner.cleanup(RUNTIME_ID, "test")
    assert runner.resolve_actor(RUNTIME_ID, "operator-01") is None


@pytest.mark.req("TH-13")
async def test_token_issue_failures_are_typed(tmp_path: Path, h: Any) -> None:
    from bugclone_domain.errors import BackendUnavailableError, ValidationFailedError
    from bugclone_runner.auth import AuthDeclaration

    decl = AuthDeclaration(scheme="bearer", service="api", argv=["python", "-m", "app.issue_tokens"], timeout_s=1)
    refused = _ready_runner(tmp_path / "a", h, lambda s, argv, d: (1 if argv[0] == "timeout" else 2, b"", b"nope"))
    with pytest.raises(ValidationFailedError) as err:
        await refused.issue_actor_tokens(RUNTIME_ID, decl)
    assert err.value.details == {"service": "api", "exit_code": 2}
    with pytest.raises(ValidationFailedError):
        await refused.issue_actor_tokens(RUNTIME_ID, decl.model_copy(update={"service": "nope"}))
    unreachable = _ready_runner(tmp_path / "b", h, lambda *_: (126, b"", b"OCI runtime exec failed"))
    with pytest.raises(BackendUnavailableError):
        await unreachable.issue_actor_tokens(RUNTIME_ID, decl)
    assert await unreachable.issue_actor_tokens(RUNTIME_ID, AuthDeclaration()) == []


# ------------------------------------------------------------------------------------- shared env keys
@pytest.mark.req("FR-12", "TH-13")
def test_identical_env_keys_share_one_synthetic_value_per_sandbox(tmp_path: Path, h: Any) -> None:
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
            "env": {"DB_HOST": "db"},
            "env_keys": ["POSTGRES_PASSWORD", "DATABASE_URL", "APP_SECRET"],
            "healthcheck": {"kind": "http_ready", "path": "/healthz"},
        },
    ]
    manifest = h.compile_manifest(h.app_spec(services=services))
    db, api = manifest.services
    env = SyntheticEnv(load_or_create_key(tmp_path / "k"))
    db_env, api_env = env.injected_env(RUNTIME_ID, manifest, db), env.injected_env(RUNTIME_ID, manifest, api)
    assert db_env["POSTGRES_PASSWORD"] == api_env["POSTGRES_PASSWORD"]
    assert f":{db_env['POSTGRES_PASSWORD']}@db:5432/crm" in api_env["DATABASE_URL"]
    assert env.database_endpoint(RUNTIME_ID, manifest, db).password == api_env["POSTGRES_PASSWORD"]
    other = env.injected_env("another-runtime", manifest, api)
    assert other["POSTGRES_PASSWORD"] != api_env["POSTGRES_PASSWORD"]  # per runtime, never reused
    assert api_env["APP_SECRET"] != api_env["POSTGRES_PASSWORD"]
    supplied = SyntheticEnv(load_or_create_key(tmp_path / "k"), {"POSTGRES_PASSWORD": "bcx-supplied-value"})
    values = {supplied.injected_env(RUNTIME_ID, manifest, s)["POSTGRES_PASSWORD"] for s in (db, api)}
    assert values == {"bcx-supplied-value"}


# ------------------------------------------------------------------------------------- oracle alignment
@pytest.mark.req("FR-14", "FR-24", "T-11")
def test_runner_error_codes_classify_as_the_oracle_expects() -> None:
    from bugclone_domain.enums import OracleOutcome
    from bugclone_oracle.evaluator import classify_error
    from bugclone_runner.sandbox_exec.executor import (
        ERROR_CONNECTION_REFUSED,
        ERROR_POLICY_DENIED,
        ERROR_TIMEOUT,
        SQL_TIMEOUT_STATES,
        classify_http_error,
    )

    assert classify_error(ERROR_TIMEOUT) is OracleOutcome.TIMEOUT
    assert classify_error(ERROR_POLICY_DENIED) is OracleOutcome.POLICY_DENIED
    assert classify_error(ERROR_CONNECTION_REFUSED) is OracleOutcome.INFRA_ERROR
    for state in SQL_TIMEOUT_STATES:
        assert classify_error(f"sql_timeout:{state}") is OracleOutcome.TIMEOUT
    assert classify_error("sql_error:42P01") is OracleOutcome.INFRA_ERROR
    import errno

    import httpx

    group = ExceptionGroup("all attempts failed", [OSError(errno.ECONNREFUSED, "refused")])
    err = httpx.ConnectError("All connection attempts failed")
    err.__cause__ = group
    assert classify_http_error(err) == ERROR_CONNECTION_REFUSED
    assert classify_http_error(httpx.ReadTimeout("slow")) == ERROR_TIMEOUT


# ------------------------------------------------------------------------------------ browser contract
@pytest.mark.req("FR-23", "FR-24", "TH-12")
def test_ui_result_extensions_are_parsed() -> None:
    from bugclone_runner.receipts import parse_ui_result

    doc = {
        "observations": [
            {"phase": "observe", "action_index": 0, "step_index": 0, "action": "expect_visible", "ok": True,
             "browser": "chromium", "visible": True, "text": "Shipped 18 / Ordered 15"},
        ],
        "infra": {"browser_available": True, "errors": [], "timed_out": True, "runner_ok": False,
                  "blocked_egress_attempts": 2},
        "screenshots": [],
        "details": [{"phase": "observe", "action_index": 0, "step_index": 0, "text_truncated": True}, "junk"],
    }  # fmt: skip
    ui = parse_ui_result(json.dumps(doc))
    assert ui.timed_out is True and ui.runner_ok is False and ui.blocked_egress_attempts == 2
    assert ui.text_truncated is True and len(ui.details) == 1
    assert ui.observations[0].text == "Shipped 18 / Ordered 15"
    legacy = parse_ui_result({"observations": [], "infra": {"browser_available": True, "errors": []}})
    assert legacy.runner_ok is True and legacy.timed_out is False and legacy.blocked_egress_attempts == 0
    bad = parse_ui_result({"infra": {"browser_available": True, "blocked_egress_attempts": -3, "timed_out": "yes"}})
    assert bad.blocked_egress_attempts == 0 and bad.timed_out is False


@pytest.mark.req("FR-23", "FR-41", "T-24")
def test_artifact_store_sink_stores_screenshots_as_sanitized_project_artifacts() -> None:
    from bugclone_domain.enums import DataClassification
    from bugclone_runner.evidence import artifact_store_sink

    calls: list[tuple[str, bytes, str, DataClassification]] = []

    class Store:
        async def put_bytes(
            self, project_id: str, data: bytes, media_type: str, classification: DataClassification
        ) -> SimpleNamespace:
            calls.append((project_id, data, media_type, classification))
            return SimpleNamespace(artifact_id="art-1")

    sink = artifact_store_sink(Store())
    ref = asyncio.run(sink("prj-1", "ui-observe-a0-s1-chromium.png", b"\x89PNG", "image/png"))
    assert ref == "artifact:art-1"
    assert calls == [("prj-1", b"\x89PNG", "image/png", DataClassification.PROJECT_SANITIZED)]


@pytest.mark.req("FR-23", "FR-24", "TH-12")
def test_browser_screenshots_map_to_stored_refs_only_when_verified(tmp_path: Path, h: Any) -> None:
    import hashlib

    runner = _offline_runner(tmp_path)
    stored: list[str] = []

    async def sink(project_id: str, name: str, data: bytes, media_type: str) -> str:
        if name == "boom.png":
            raise OSError("store down")
        stored.append(name)
        return f"artifact:{name}"

    runner.artifact_sink = sink
    out = tmp_path / "out"
    (out / "artifacts").mkdir(parents=True)
    good, boom = b"png-good", b"png-boom"
    (out / "artifacts" / "good.png").write_bytes(good)
    (out / "artifacts" / "boom.png").write_bytes(boom)
    (out / "artifacts" / "bad.png").write_bytes(b"tampered")
    shots = [
        {"name": "good.png", "sha256": hashlib.sha256(good).hexdigest(), "path": "/out/artifacts/good.png"},
        {"name": "boom.png", "sha256": hashlib.sha256(boom).hexdigest(), "path": "/out/artifacts/boom.png"},
        {"name": "bad.png", "sha256": "0" * 64, "path": "/out/artifacts/bad.png"},
        {"name": "escape.png", "sha256": "0" * 64, "path": "/out/../../etc/passwd"},
    ]
    record = SimpleNamespace(project_id="prj-test", runtime_id=RUNTIME_ID)
    refs, names, errors = asyncio.run(runner._store_screenshots(record, out, shots))  # type: ignore[arg-type]
    assert refs == ["artifact:good.png", f"sha256:{hashlib.sha256(boom).hexdigest()}"]
    assert names == {"good.png": "artifact:good.png", "boom.png": f"sha256:{hashlib.sha256(boom).hexdigest()}"}
    assert sorted(errors) == ["browser_screenshot_digest_mismatch"] * 2 + ["screenshot_store_failed"]
    assert stored == ["good.png"]
