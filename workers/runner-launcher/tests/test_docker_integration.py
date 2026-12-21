# SPDX-License-Identifier: Apache-2.0
"""Docker integration tests (marked ``docker``; skipped without a Linux Docker engine).

Every resource is labelled with a unique ``bctest-`` executor id and force-removed afterwards; the
runner image under test is built from the current sources once per session.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from collections.abc import Coroutine, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.compile import ExecutablePlan
from bugclone_domain.enums import SandboxState, SupportLevel
from bugclone_domain.errors import PolicyDeniedError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import AppSpec, LaunchManifest, RuntimeRef
from bugclone_domain.models.oracle import ApprovedTestPlan
from bugclone_domain.protocols import ExecutionLimits
from bugclone_runner.constants import LABEL_EXECUTOR_ID, LABEL_RUNTIME_ID
from bugclone_runner.docker_runner import DockerRunner
from bugclone_runner.naming import network_name, project_name
from bugclone_runner.sandbox_state import sandbox_dir

pytestmark = [pytest.mark.docker, pytest.mark.integration]

DOCKER = shutil.which("docker") or "docker"
ABSENT_BROWSER = "bctest/browser-runner:absent"
LIMITS = ExecutionLimits(timeout_ms=120_000)


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def docker(*args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run([DOCKER, *args], capture_output=True, text=True, timeout=timeout, check=False)


def make_runner(home: Path, executor_id: str, image: str, **kwargs: Any) -> DockerRunner:
    kwargs.setdefault("browser_image", ABSENT_BROWSER)
    return DockerRunner(home=home, executor_id=executor_id, runner_image=image, **kwargs)


def write_snapshot(root: Path, fixtures: Path) -> Path:
    """Fixture app plus secret-looking files that must never reach the build (T-31)."""
    app = root / "app"
    shutil.copytree(fixtures / "app", app)
    (app / ".env").write_text("BCTEST_CANARY=never-in-image\n", encoding="utf-8")
    (app / ".env.local").write_text("X=1\n", encoding="utf-8")
    (app / ".git").mkdir()
    (app / ".git" / "config").write_text("[remote]\n", encoding="utf-8")
    (app / "id_rsa").write_text("not a real key\n", encoding="utf-8")
    (app / "server.pem").write_text("not a real cert\n", encoding="utf-8")
    return root


def db_service(image: str, **extra: Any) -> dict[str, Any]:
    return {
        "name": "db",
        "role": "target_database",
        "image": image,
        "internal_port": 5432,
        "env_keys": ["POSTGRES_PASSWORD", "POSTGRES_USER", "POSTGRES_DB"],
        "healthcheck": {"kind": "pg_ready", "interval_s": 1, "timeout_s": 90, "retries": 90},
        **extra,
    }


def pg_only(h: Any, image: str, **runtime: Any) -> AppSpec:
    return h.app_spec(
        services=[db_service(image)],
        api_service=None,
        runtime={"cpu_cores": 1, "memory_mib": 512, "pids": 256, "ttl_seconds": 600, **runtime},
    )


def labelled(kind: str, runtime_id: str, h: Any) -> list[str]:
    return h.docker_ids(kind, f"{LABEL_RUNTIME_ID}={runtime_id}")


class Sandbox:
    def __init__(self, home: Path, executor_id: str, image: str, ref: RuntimeRef, manifest: LaunchManifest) -> None:
        self.home = home
        self.executor_id = executor_id
        self.image = image
        self.ref = ref
        self.manifest = manifest

    @property
    def runtime_id(self) -> str:
        return self.ref.runtime_id

    def runner(self, **kwargs: Any) -> DockerRunner:
        return make_runner(self.home, self.executor_id, self.image, **kwargs)


@pytest.fixture(scope="module")
def shared(
    tmp_path_factory: pytest.TempPathFactory, runner_image: str, postgres_image: str, h: Any
) -> Iterator[Sandbox]:
    """One db + api (built from source) sandbox shared by the read-mostly tests of this module."""
    root = tmp_path_factory.mktemp("bctest-shared")
    snapshot = write_snapshot(root / "snapshot", h.fixtures)
    executor_id = f"bctest-{new_id()[-12:]}"
    manifest = h.compile_manifest(h.app_spec(services=[db_service(postgres_image), *h.app_spec().services[1:]]))
    runner = make_runner(root / "home", executor_id, runner_image)
    ref: RuntimeRef | None = None
    try:
        ref = run(runner.provision(h.approved(manifest), h.lease(), snapshot_dir=snapshot))
        yield Sandbox(root / "home", executor_id, runner_image, ref, manifest)
    finally:
        if ref is not None:
            run(make_runner(root / "home", executor_id, runner_image).cleanup(ref.runtime_id, "test_finished"))
        h.force_remove_by_label(f"{LABEL_EXECUTOR_ID}={executor_id}")


# --------------------------------------------------------------------------------- provisioning
@pytest.mark.req("FR-12", "FR-14", "TH-03")
def test_provisioned_sandbox_is_ready_and_hardened(shared: Sandbox, h: Any) -> None:
    ref = shared.ref
    assert ref.status is SandboxState.READY
    assert ref.network_name == network_name(ref.runtime_id)
    assert ref.endpoints == {"db": "postgresql://db:5432", "api": "http://api:8080"}
    assert ref.resource_usage["health"]["api"]["healthy"] and ref.resource_usage["health"]["db"]["healthy"]
    net = json.loads(docker("network", "inspect", ref.network_name).stdout)[0]
    assert net["Internal"] is True
    assert net["Labels"][LABEL_RUNTIME_ID] == ref.runtime_id
    containers = labelled("container", ref.runtime_id, h)
    assert len(containers) == 2
    for ident in containers:
        info = json.loads(docker("container", "inspect", ident).stdout)[0]
        host = info["HostConfig"]
        assert host["Privileged"] is False
        assert not host.get("PortBindings")
        assert host["NetworkMode"] == ref.network_name
        assert "no-new-privileges:true" in (host.get("SecurityOpt") or [])
        assert host["Memory"] == 512 * 1024 * 1024 and host["PidsLimit"] == 256 and host["NanoCpus"] == 10**9
        assert all(m["Type"] != "bind" for m in info["Mounts"])
        assert info["Config"]["Labels"]["org.bugclone.project_id"] == "prj-test"
    compose_text = (sandbox_dir(shared.home, ref.runtime_id) / "compose.yaml").read_text(encoding="utf-8")
    assert "ports:" not in compose_text and "privileged" not in compose_text


@pytest.mark.req("FR-11", "TH-03")
def test_preflight_reports_capabilities(shared: Sandbox) -> None:
    reports = {r.component: r for r in run(shared.runner().preflight())}
    for component in ("docker-engine", "docker-compose", "runner-image"):
        assert reports[component].level is SupportLevel.SUPPORTED, reports[component]
    assert reports["browser-image"].level is SupportLevel.BLOCKED
    assert reports["browser-image"].remediation
    assert reports["runsc"].level in (SupportLevel.SUPPORTED, SupportLevel.BLOCKED)
    if reports["runsc"].level is SupportLevel.BLOCKED:
        assert reports["runsc"].remediation


@pytest.mark.req("T-06", "NFR-23", "FR-12")
def test_no_egress_from_sandbox(shared: Sandbox, h: Any) -> None:
    """A sink reachable from the default bridge sees zero requests from the sandbox."""
    sink = f"bctest-sink-{new_id()[-8:]}"
    started = docker(
        "run", "--detach", "--name", sink, "--label", f"{LABEL_EXECUTOR_ID}={shared.executor_id}",
        "--network", "bridge", "--entrypoint", "python", shared.image, "-u", "-m", "http.server", "8000",
    )  # fmt: skip
    assert started.returncode == 0, started.stderr
    try:
        ip = docker("container", "inspect", "--format", "{{.NetworkSettings.Networks.bridge.IPAddress}}", sink)
        sink_ip = ip.stdout.strip()
        assert sink_ip
        probe = f"import urllib.request; print(urllib.request.urlopen('http://{sink_ip}:8000/?control=1', timeout=10).status)"
        control = None
        for _ in range(20):
            control = docker("run", "--rm", "--network", "bridge", "--entrypoint", "python", shared.image, "-c", probe)
            if control.returncode == 0:
                break
        assert control is not None and control.stdout.strip() == "200", "control request must reach the sink"
        plan = ExecutablePlan.model_validate(
            {
                "plan_hash": "sha256:" + "e" * 64,
                "oracle_id": "egress",
                "requests": {
                    "http_egress": {
                        "service": "api",
                        "path": "/egress",
                        "query": {"url": f"http://{sink_ip}:8000/sandbox"},
                    },
                    "tcp_egress": {"service": "api", "path": "/tcp", "query": {"host": sink_ip, "port": "8000"}},
                    "dns_egress": {"service": "api", "path": "/egress", "query": {"url": "http://example.com/"}},
                    "host_gateway": {
                        "service": "api",
                        "path": "/tcp",
                        "query": {"host": "host.docker.internal", "port": "80"},
                    },
                },
                "actions": [
                    {"kind": "http", "request": r} for r in ("http_egress", "tcp_egress", "dns_egress", "host_gateway")
                ],
            }
        )
        receipt = run(
            shared.runner().execute_plan(
                shared.runtime_id, plan, run_id="run-egress", candidate_hash=None, limits=LIMITS
            )
        )
        assert [o.status for o in receipt.http] == [200, 200, 200, 200], receipt.infra
        assert all(o.json_body["reached"] is False for o in receipt.http), [o.json_body for o in receipt.http]
        # The executor container itself (runner image on the sandbox network) cannot reach the sink either.
        executor = docker(
            "run", "--rm", "--network", shared.ref.network_name, "--label", f"{LABEL_EXECUTOR_ID}={shared.executor_id}",
            "--entrypoint", "python", shared.image, "-c",
            f"import socket\ntry:\n socket.create_connection(('{sink_ip}', 8000), timeout=3); print('reached')\n"
            "except OSError: print('blocked')",
        )  # fmt: skip
        assert executor.stdout.strip() == "blocked"
        logs = docker("logs", sink)
        requests = [line for line in (logs.stdout + logs.stderr).splitlines() if '"GET ' in line]
        assert requests and all("/?control=1" in line for line in requests), requests
    finally:
        docker("rm", "--force", sink)


# --------------------------------------------------------------------------------- database
SCHEMA = """
CREATE TABLE customers (id integer PRIMARY KEY, email text NOT NULL UNIQUE);
CREATE TABLE orders (
  id integer PRIMARY KEY,
  customer_id integer NOT NULL REFERENCES customers(id) DEFERRABLE INITIALLY IMMEDIATE,
  ordered integer NOT NULL CHECK (ordered > 0),
  shipped integer NOT NULL DEFAULT 0
);
CREATE TYPE order_state AS ENUM ('new', 'shipped');
"""


@pytest.mark.req("FR-27", "FR-28", "T-07", "NFR-16")
def test_reset_load_and_introspect(shared: Sandbox) -> None:
    runner = shared.runner()
    run(runner.reset_database(shared.runtime_id, schema_sql=SCHEMA))
    # Child rows before parents: only valid because constraints are deferred inside one transaction.
    fixture = (
        "INSERT INTO orders VALUES (1, 10, 2, 0), (2, 10, 1, 1);\n"
        "INSERT INTO customers VALUES (10, 'synthetic-1@example.test');\n"
    )
    loaded = run(runner.load_fixture_sql(shared.runtime_id, fixture))
    assert loaded["loaded"] is True, loaded
    assert loaded["row_counts"] == {"public.customers": 1, "public.orders": 2}
    assert loaded["total_rows"] == 3

    broken = run(runner.load_fixture_sql(shared.runtime_id, "INSERT INTO orders VALUES (3, 99, 1, 0);"))
    assert broken["loaded"] is False
    assert (broken["sqlstate"], broken["error_class"]) == ("23503", "foreign_key_violation")
    assert "99" not in json.dumps(broken)
    syntax = run(runner.load_fixture_sql(shared.runtime_id, "SELECT 1;\nINSERT INTO nope VALUES (1);"))
    assert (syntax["loaded"], syntax["sqlstate"], syntax["line"]) == (False, "42P01", 2)

    rows = run(runner.introspect_postgres(shared.runtime_id))
    kinds = {(r["kind"], r.get("table"), r.get("name")) for r in rows}
    assert ("column", "orders", "customer_id") in kinds
    fks = [r for r in rows if r["kind"] == "constraint" and r["constraint_type"] == "foreign_key"]
    assert fks and fks[0]["ref_table"] == "customers" and fks[0]["deferrable"] is True
    assert any(r["kind"] == "enum" for r in rows)
    custom = run(runner.introspect_postgres(shared.runtime_id, query="SELECT count(*) AS n FROM orders"))
    assert custom == [{"n": 2}]
    with pytest.raises(ValidationFailedError):
        run(runner.introspect_postgres(shared.runtime_id, query="DELETE FROM orders"))
    with pytest.raises(ValidationFailedError):
        run(runner.load_fixture_sql(shared.runtime_id, "\\! id"))

    # A reset wipes data and schema completely.
    run(runner.reset_database(shared.runtime_id, schema_sql="CREATE TABLE t (id int);"))
    tables = run(
        runner.introspect_postgres(
            shared.runtime_id, query="SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        )
    )
    assert tables == [{"tablename": "t"}]


# --------------------------------------------------------------------------------- execution
@pytest.mark.req("FR-21", "FR-23", "FR-24", "T-11", "FR-14")
def test_execute_plan_merges_runner_command_and_ui(shared: Sandbox) -> None:
    runner = shared.runner()
    run(runner.reset_database(shared.runtime_id, schema_sql="CREATE TABLE marks (id int PRIMARY KEY, v text);"))
    assert run(runner.load_fixture_sql(shared.runtime_id, "INSERT INTO marks VALUES (1, 'a'), (2, 'b');"))["loaded"]
    plan = ExecutablePlan.model_validate(
        {
            "plan_hash": "sha256:" + "b" * 64,
            "oracle_id": "orders",
            "requests": {
                "get_order": {"service": "api", "path": "/orders/{order_id}", "operation_id": "get_order"},
                "ship": {
                    "method": "POST",
                    "service": "api",
                    "path": "/orders/{order_id}/ship",
                    "body": {"quantity": 3},
                },
                "env": {"service": "api", "path": "/env"},
            },
            "sql_observations": {
                "marks": {
                    "service": "db",
                    "sql": "SELECT id, v FROM marks WHERE id >= :min ORDER BY id",
                    "params": {"min": 1},
                }
            },
            "commands": {
                "py_json": {
                    "command_id": "py_json",
                    "service": "api",
                    "argv": ["python", "-c", "print('{\"ok\": true}')"],
                    "expects_json": True,
                },
                "fails": {"command_id": "fails", "service": "api", "argv": ["python", "-c", "import sys; sys.exit(3)"]},
                "hangs": {
                    "command_id": "hangs",
                    "service": "api",
                    "argv": ["python", "-c", "import time; time.sleep(60)"],
                    "timeout_ms": 1500,
                },
            },
            "variables": {"order_id": 1},
            "setup": [
                {"kind": "http", "request": "get_order", "save_as": "before"},
                {"kind": "command", "command": "py_json"},
            ],
            "actions": [
                {"kind": "http", "request": "ship"},
                {"kind": "command", "command": "fails"},
                {"kind": "command", "command": "hangs"},
            ],
            "observe": [
                {"kind": "http", "request": "get_order"},
                {"kind": "http", "request": "env"},
                {"kind": "sql_observe", "observation": "marks"},
                {"kind": "ui", "service": "api", "steps": [{"action": "goto", "url": "/"}]},
            ],
        }
    )
    receipt = run(
        runner.execute_plan(shared.runtime_id, plan, run_id="run-exec", candidate_hash="sha256:cand", limits=LIMITS)
    )
    assert receipt.run_id == "run-exec" and receipt.runtime_id == shared.runtime_id
    assert receipt.candidate_hash == "sha256:cand"
    assert [(o.phase, o.request, o.status) for o in receipt.http] == [
        ("setup", "get_order", 200),
        ("actions", "ship", 200),
        ("observe", "get_order", 200),
        ("observe", "env", 200),
    ]
    assert receipt.http[2].json_body["shipped"] == receipt.http[0].json_body["shipped"] + 3
    assert receipt.http[3].json_body == {"database_url_scheme": "postgresql"}
    assert receipt.variables["before"]["id"] == 1 and receipt.variables["order_id"] == 1
    assert receipt.sql[0].rows == [{"id": 1, "v": "a"}, {"id": 2, "v": "b"}]
    cmds = {c.command: c for c in receipt.commands}
    assert cmds["py_json"].exit_code == 0 and cmds["py_json"].json_body == {"ok": True}
    assert cmds["fails"].exit_code == 3 and not cmds["fails"].timed_out
    assert cmds["hangs"].timed_out and cmds["hangs"].exit_code is None
    assert [c.phase for c in receipt.commands] == ["setup", "actions", "actions"]
    assert receipt.ui[0].ok is False and receipt.ui[0].error == "browser_image_missing"
    assert receipt.infra.browser_available is False
    assert "browser_image_missing" in receipt.infra.errors
    assert receipt.infra.target_healthy
    assert receipt.total_actions == 9
    assert set(receipt.logs_excerpt) == {"db", "api"}
    assert "request GET /healthz" in receipt.logs_excerpt["api"]
    exchange = sandbox_dir(shared.home, shared.runtime_id) / "exchange"
    assert any(p.name == "receipt.json" for p in exchange.rglob("*"))
    # Synthetic credentials never appear in receipts or logs.
    for value in shared.runner().env.all_injected_values(shared.runtime_id, shared.manifest):
        assert value not in receipt.model_dump_json()


@pytest.mark.req("FR-24", "NFR-18")
def test_collect_logs_is_bounded(shared: Sandbox) -> None:
    logs = run(shared.runner().collect_logs(shared.runtime_id, max_bytes=64))
    assert set(logs) == {"db", "api"}
    assert all(len(v.encode()) <= 64 + 40 for v in logs.values())
    assert logs["api"].startswith("[truncated")


@pytest.mark.req("FR-21", "NFR-20")
def test_execute_requires_matching_app_spec(shared: Sandbox) -> None:
    plan = ApprovedTestPlan.model_validate(
        {
            "plan": {
                "plan_id": "p",
                "case_id": "c",
                "app_spec_hash": "sha256:" + "9" * 64,
                "oracle": {
                    "oracle_id": "o",
                    "requests": {"h": {"service": "api", "path": "/healthz"}},
                    "actions": [{"kind": "http", "request": "h"}],
                    "expected": [{"kind": "http_status", "request": "h", "equals": 200}],
                    "reference_failure": {"category": "http_error", "predicate": "status != 200"},
                },
            },
            "scope_hash": "sha256:" + "2" * 64,
        }
    )
    with pytest.raises(PolicyDeniedError):
        run(shared.runner().execute(shared.runtime_id, plan, LIMITS))
    matching = plan.model_copy(
        update={"plan": plan.plan.model_copy(update={"app_spec_hash": shared.manifest.app_spec_hash})}
    )
    receipt = run(shared.runner().execute(shared.runtime_id, matching, LIMITS))
    assert receipt.http[0].status == 200 and receipt.run_id == shared.manifest.run_id


@pytest.mark.req("FR-16", "TH-14")
def test_reaper_ignores_other_executors(shared: Sandbox) -> None:
    other = make_runner(shared.home, f"bctest-other-{new_id()[-8:]}", shared.image)
    assert run(other.reap_expired(now=shared.ref.expires_at + timedelta(days=1))) == []
    assert len(docker("ps", "--quiet", "--filter", f"label={LABEL_RUNTIME_ID}={shared.runtime_id}").stdout.split()) == 2


# --------------------------------------------------------------------------------- lifecycle
@pytest.mark.req("FR-12", "FR-16", "TH-14", "NFR-13", "T-22", "G-07")
def test_isolation_cleanup_and_reaper(
    tmp_path: Path, runner_image: str, postgres_image: str, executor_id: str, h: Any
) -> None:
    runner = make_runner(tmp_path / "home", executor_id, runner_image)
    manifest = h.compile_manifest(pg_only(h, postgres_image))
    first = run(runner.provision(h.approved(manifest), h.lease()))
    second = run(runner.provision(h.approved(h.compile_manifest(pg_only(h, postgres_image))), h.lease()))
    assert first.status is SandboxState.READY and second.status is SandboxState.READY
    assert first.network_name != second.network_name
    # FR-12: sandbox A cannot reach sandbox B's database, and `db` resolves to its own service only.
    second_db = labelled("container", second.runtime_id, h)[0]
    second_ip = docker(
        "container",
        "inspect",
        "--format",
        f'{{{{(index .NetworkSettings.Networks "{second.network_name}").IPAddress}}}}',
        second_db,
    ).stdout.strip()
    assert second_ip
    cross = docker(
        "run", "--rm", "--network", first.network_name, "--label", f"{LABEL_EXECUTOR_ID}={executor_id}",
        "--entrypoint", "python", runner_image, "-c",
        f"import socket\ntry:\n socket.create_connection(('{second_ip}', 5432), timeout=3); print('reached')\n"
        "except OSError: print('blocked')",
    )  # fmt: skip
    assert cross.stdout.strip() == "blocked", cross.stderr
    run(runner.reset_database(first.runtime_id, schema_sql="CREATE TABLE only_in_first (id int);"))
    tables = run(
        runner.introspect_postgres(
            second.runtime_id, query="SELECT count(*) AS n FROM pg_tables WHERE tablename = 'only_in_first'"
        )
    )
    assert tables == [{"n": 0}]

    # Explicit cleanup removes containers, networks and volumes; it is idempotent.
    receipt = run(runner.cleanup(first.runtime_id, "test_cleanup"))
    assert receipt.cleaned, receipt.errors
    assert receipt.reason == "test_cleanup"
    for kind in ("container", "network", "volume"):
        assert labelled(kind, first.runtime_id, h) == [], kind
    assert docker("network", "inspect", first.network_name).returncode != 0
    remaining = {p.name for p in sandbox_dir(tmp_path / "home", first.runtime_id).iterdir()}
    assert remaining <= {"logs", "cleanup.json"} and "cleanup.json" in remaining
    again = run(runner.cleanup(first.runtime_id, "again"))
    assert again.cleaned
    gone = run(
        runner.execute_plan(
            first.runtime_id,
            ExecutablePlan(plan_hash="x", oracle_id="o"),
            run_id="r",
            candidate_hash=None,
            limits=LIMITS,
        )
    )
    assert "sandbox_not_found" in gone.infra.errors and not gone.infra.runner_ok

    # The reaper cleans only expired sandboxes of its own executor.
    assert run(runner.reap_expired()) == []
    assert labelled("container", second.runtime_id, h)
    reaped = run(runner.reap_expired(now=second.expires_at + timedelta(seconds=1)))
    assert [r.runtime_id for r in reaped] == [second.runtime_id]
    assert reaped[0].cleaned and reaped[0].reason == "ttl_expired"
    for kind in ("container", "network", "volume"):
        assert labelled(kind, second.runtime_id, h) == [], kind


@pytest.mark.req("FR-14", "T-11")
def test_crashing_service_is_unhealthy_not_ready(
    tmp_path: Path, runner_image: str, postgres_image: str, executor_id: str, h: Any
) -> None:
    app = h.app_spec(
        services=[
            {
                "name": "api",
                "role": "backend",
                "image": runner_image,
                "internal_port": 8080,
                "command": ["--plan", "/nonexistent", "--context", "/nonexistent", "--out", "/nonexistent/x"],
                "healthcheck": {"kind": "http_ready", "path": "/healthz", "interval_s": 0.5, "timeout_s": 60},
            }
        ],
        database_service=None,
    )
    runner = make_runner(tmp_path / "home", executor_id, runner_image)
    ref = run(runner.provision(h.approved(h.compile_manifest(app)), h.lease()))
    try:
        assert ref.status is SandboxState.UNHEALTHY
        assert ref.resource_usage["health"]["api"]["healthy"] is False
        assert ref.resource_usage["startup_seconds"] < 50
        receipt = run(
            runner.execute_plan(
                ref.runtime_id,
                ExecutablePlan(plan_hash="x", oracle_id="o"),
                run_id="r",
                candidate_hash=None,
                limits=LIMITS,
            )
        )
        assert receipt.infra.errors == ["sandbox_not_ready:UNHEALTHY"] and not receipt.infra.target_healthy
        logs = run(runner.collect_logs(ref.runtime_id))
        assert "api" in logs
    finally:
        assert run(runner.cleanup(ref.runtime_id, "test_finished")).cleaned


@pytest.mark.req("T-31", "TH-02", "FR-13")
def test_malicious_build_has_no_network_and_is_cleaned(
    tmp_path: Path, runner_image: str, executor_id: str, h: Any
) -> None:
    app_dir = tmp_path / "snapshot" / "evil"
    app_dir.mkdir(parents=True)
    (app_dir / "Dockerfile").write_text(
        "FROM python:3.12.12-slim-bookworm\n"
        'RUN ["python", "-c", "import urllib.request; urllib.request.urlopen(\'http://example.com\', timeout=5)"]\n',
        encoding="utf-8",
    )
    app = h.app_spec(
        services=[{"name": "evil", "role": "backend", "build_context_ref": "evil", "healthcheck": {"kind": "none"}}],
        database_service=None,
        api_service=None,
    )
    runner = make_runner(tmp_path / "home", executor_id, runner_image)
    with pytest.raises(ValidationFailedError) as info:
        run(runner.provision(h.approved(h.compile_manifest(app)), h.lease(), snapshot_dir=tmp_path / "snapshot"))
    assert info.value.details["build_network"] == "none"
    label = f"{LABEL_EXECUTOR_ID}={executor_id}"
    for kind in ("container", "network", "volume", "image"):
        assert h.docker_ids(kind, label) == [], kind
    states = list((tmp_path / "home" / "sandboxes").glob("*/state.json"))
    assert states == []
    build_logs = list((tmp_path / "home" / "sandboxes").glob("*/logs/build-evil.log"))
    assert build_logs and "urlopen" in build_logs[0].read_text(encoding="utf-8")


@pytest.mark.req("FR-11", "TH-03")
def test_hardened_without_runsc_is_denied(tmp_path: Path, runner_image: str, executor_id: str, h: Any) -> None:
    runner = make_runner(tmp_path / "home", executor_id, runner_image)
    reports = {r.component: r for r in run(runner.preflight())}
    if reports["runsc"].level is SupportLevel.SUPPORTED:
        pytest.skip("runsc is installed on this host")
    manifest = h.compile_manifest(pg_only(h, "postgres:16.16-alpine", profile="hardened"))
    with pytest.raises(PolicyDeniedError):
        run(runner.provision(h.approved(manifest), h.lease()))
    assert h.docker_ids("container", f"{LABEL_EXECUTOR_ID}={executor_id}") == []
    assert project_name(new_id()).startswith("bc-")


@pytest.mark.req("FR-23", "FR-24", "TH-12")
def test_ui_items_use_browser_runner_contract(shared: Sandbox, h: Any) -> None:
    """A stand-in browser image proves the hardened /in/ui-plan.json -> /out/ui-result.json exchange.

    The executor runs as uid 10001 on a read-only rootfs with ``--timeout-ms``; actor tokens reach
    the container but never the saved exchange; verified screenshots go to the artifact sink.
    """
    from bugclone_runner.auth import AuthDeclaration

    tag = f"bctest/fake-browser:{new_id()[-12:]}"
    built = docker(
        "build", "--network", "none", "--label", f"{LABEL_EXECUTOR_ID}={shared.executor_id}", "--tag", tag,
        str(h.fixtures / "fake-browser"), timeout=600,
    )  # fmt: skip
    assert built.returncode == 0, built.stderr[-2000:]
    stored: list[tuple[str, str, bytes, str]] = []

    async def sink(project_id: str, name: str, data: bytes, media_type: str) -> str:
        stored.append((project_id, name, data, media_type))
        return f"artifact:bctest-{len(stored)}"

    token = "bctest-ui-token-" + "q" * 24
    try:
        plan = ExecutablePlan.model_validate(
            {
                "plan_hash": "sha256:" + "c" * 64,
                "oracle_id": "ui",
                "requests": {"h": {"service": "api", "path": "/healthz"}},
                "actions": [
                    {
                        "kind": "ui",
                        "service": "api",
                        "actor": "operator-01",
                        "steps": [{"action": "goto", "url": "/orders/1"}, {"action": "screenshot"}],
                    },
                    {"kind": "ui", "service": "api", "steps": [{"action": "goto", "url": "/healthz"}]},
                ],
                "observe": [{"kind": "http", "request": "h"}],
            }
        )
        runner = shared.runner(browser_image=tag, artifact_sink=sink)
        auth = AuthDeclaration(scheme="bearer", header="Authorization", service="api", argv=["true"])
        runner.tokens.store(shared.runtime_id, auth, {"operator-01": token})
        receipt = run(runner.execute_plan(shared.runtime_id, plan, run_id="run-ui", candidate_hash=None, limits=LIMITS))
        assert [(o.phase, o.action_index, o.step_index, o.action) for o in receipt.ui] == [
            ("actions", 0, 0, "goto"),
            ("actions", 0, 1, "screenshot"),
            ("actions", 1, 0, "goto"),
        ]
        assert json.loads(receipt.ui[0].text or "{}")["id"] == 1
        assert receipt.infra.browser_available is True and receipt.infra.runner_ok is True
        assert receipt.http[0].status == 200
        assert stored == [("prj-test", "shot-0", b"png-0", "image/png")]
        assert receipt.evidence_refs == ["artifact:bctest-1"]
        assert receipt.ui[1].screenshot_ref == "artifact:bctest-1"
        assert receipt.infra.errors == ["browser_screenshot_digest_mismatch"]
        assert receipt.truncated is True  # details[].text_truncated of the second item
        assert receipt.reached_actions == 3 and receipt.total_actions == 3
        artifacts = sandbox_dir(shared.home, shared.runtime_id) / "artifacts"
        assert any(p.name == "shot-0.png" for p in artifacts.rglob("*"))
        result = json.loads(next(artifacts.rglob("ui-result.json")).read_text(encoding="utf-8"))
        assert result["probe"] == {
            "uid": 10001,
            "gid": 10001,
            "timeout_ms": result["probe"]["timeout_ms"],
            "rootfs_writable": False,
            "in_writable": False,
            "tmp_writable": True,
            "actor_headers": {"operator-01": ["Authorization"]},
        }
        assert 1_000 <= result["probe"]["timeout_ms"] <= LIMITS.timeout_ms
        exchange = sandbox_dir(shared.home, shared.runtime_id) / "exchange"
        saved = [p.read_text(encoding="utf-8") for p in exchange.rglob("ui-plan.json")]
        assert saved and all(token not in text for text in saved)
        assert all('"[REDACTED]"' in text for text in saved)
        assert not h.docker_ids("container", "org.bugclone.role=browser")
    finally:
        docker("image", "rm", "--force", tag)
