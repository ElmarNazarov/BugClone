# SPDX-License-Identifier: Apache-2.0
"""Runner side of composite datasets (FP-06, FT-04): held services, store observation commands, policy."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.enums import RunProfile, SandboxState
from bugclone_domain.errors import BackendUnavailableError, UnsupportedError, ValidationFailedError
from bugclone_domain.models.faults import FaultProfile
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_runner.composite_stores import (
    mongo_observe_script,
    mongo_observed_values,
    parse_redis_values,
    pg_observe_query,
    pg_observed_values,
    redis_scan_keys,
)
from bugclone_runner.docker_cli import DockerCLI
from bugclone_runner.docker_runner import DockerRunner
from bugclone_runner.kubernetes import KubernetesRunner
from bugclone_runner.naming import network_name, project_name
from bugclone_runner.policy import PolicyRule, compile_launch_manifest
from bugclone_runner.proc import ProcResult
from bugclone_runner.sandbox_state import SandboxRecord, write_record

RUNTIME_ID = "01a29021-d01a-73e3-9182-c6e625b01a3d"
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
COMPOSITE = {
    "stores": [{"service": "db", "schema_ref": "db/schema.sql"}, {"service": "cache"}],
    "logical_entity_map_ref": "bugclone/entity-map.json",
    "fixture_set_ref": "bugclone/fixture-set.json",
}


def _services(h: Any, *, db_depends_on: list[str] | None = None) -> list[dict[str, Any]]:
    db, api = (s.model_dump(mode="json") for s in h.app_spec().services[:2])
    db["depends_on"] = db_depends_on or []
    api["healthcheck"] = {"kind": "none"}
    cache = {"name": "cache", "role": "cache", "image": "redis:7.4-alpine", "healthcheck": {"kind": "redis_ready"}}
    return [db, api, cache]


def _compile(app: Any, proxies: list[FaultProfile] | None = None) -> Any:
    return compile_launch_manifest(
        app,
        project_id="prj-1",
        run_id="run-1",
        policy=ProjectPolicy(allowed_profiles=[RunProfile.LOCAL_TRUSTED, RunProfile.CLUSTER]),
        granted=set(),
        now=NOW,
        fault_proxies=proxies or [],
    )


class FakeDocker(DockerCLI):
    """``docker`` CLI double: records argv; ``compose ps`` reports the services in ``running``."""

    def __init__(self, running: set[str], *, fail: str | None = None) -> None:
        super().__init__(docker="docker-test-double", env={})
        self.calls: list[list[str]] = []
        self.running = running
        self.fail = fail

    async def run(
        self, args: Any, *, input_bytes: bytes | None = None, timeout_s: float = 60.0, max_output: int = 1 << 20
    ) -> ProcResult:
        argv = [str(a) for a in args]
        self.calls.append(argv)
        code, out = 0, ""
        if self.fail is not None and self.fail in argv:
            code = 1
        elif "ps" in argv:
            out = "\n".join(json.dumps({"Service": s, "State": "running", "ID": s}) for s in sorted(self.running))
        elif "up" in argv:
            self.running |= {a for a in argv[argv.index("missing") + 1 :]}
        elif "stop" in argv:
            self.running -= set(argv[argv.index("10") + 1 :])
        return ProcResult(argv=argv, returncode=code, stdout=out.encode(), stderr=b"", duration_ms=1)


def _runner(tmp_path: Path, manifest: Any, docker: FakeDocker) -> DockerRunner:
    runner = DockerRunner(home=tmp_path / "home", docker=docker, executor_id="exec-1")
    write_record(
        runner.home,
        SandboxRecord(
            runtime_id=RUNTIME_ID,
            run_id=manifest.run_id,
            project_id=manifest.project_id,
            executor_id="exec-1",
            manifest=manifest,
            status=SandboxState.READY,
            created_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
            project_name=project_name(RUNTIME_ID),
            network_name=network_name(RUNTIME_ID),
        ),
    )
    return runner


# ------------------------------------------------------------------------------------------ policy
@pytest.mark.req("FP-06", "FT-04")
def test_compiler_holds_every_service_that_is_not_a_composite_store(h: Any) -> None:
    plain, decision = _compile(h.app_spec(services=_services(h)))
    assert decision.allowed and plain.held_services == []
    manifest, decision = _compile(h.app_spec(services=_services(h), composite=COMPOSITE))
    assert decision.allowed, decision.violations
    assert manifest.held_services == ["api"]
    assert manifest.manifest_id != plain.manifest_id  # the composite declaration is part of the app hash


@pytest.mark.req("FP-06", "FT-04")
def test_compiler_refuses_stores_that_need_held_services_and_proxies_on_held_services(h: Any) -> None:
    app = h.app_spec(services=_services(h, db_depends_on=["api"]), composite=COMPOSITE)
    manifest, decision = _compile(app)
    assert not decision.allowed
    assert {v.rule for v in decision.violations} == {PolicyRule.COMPOSITE_STORE_DEPENDENCY}
    assert manifest.held_services == []
    proxy = FaultProfile.model_validate(
        {"target_service": "api", "seed": 1, "scenarios": [{"kind": "delay", "delay_ms": 5}]}
    )
    _manifest, decision = _compile(h.app_spec(services=_services(h), composite=COMPOSITE), [proxy])
    assert PolicyRule.FAULT_PROXY_INVALID in {v.rule for v in decision.violations}


# ----------------------------------------------------------------------------------- held services
@pytest.mark.req("FP-06", "FT-04")
async def test_held_services_start_stop_and_report_running(tmp_path: Path, h: Any) -> None:
    manifest, _ = _compile(h.app_spec(services=_services(h), composite=COMPOSITE))
    docker = FakeDocker(running={"db", "cache"})
    runner = _runner(tmp_path, manifest, docker)
    assert await runner.services_running(RUNTIME_ID) is False
    health = await runner.start_services(RUNTIME_ID)
    assert health == {"api": {"healthy": True, "kind": "none"}}
    up = next(c for c in docker.calls if "up" in c)
    assert up[-5:] == ["--no-build", "--no-deps", "--pull", "missing", "api"]
    assert await runner.services_running(RUNTIME_ID) is True
    assert await runner.stop_services(RUNTIME_ID) == ["api"]
    assert await runner.services_running(RUNTIME_ID) is False
    with pytest.raises(ValidationFailedError):
        await runner.stop_services(RUNTIME_ID, ["db"])  # a store is never stopped this way


@pytest.mark.req("FP-06", "FT-04")
async def test_a_held_service_that_does_not_start_is_an_infrastructure_error(tmp_path: Path, h: Any) -> None:
    manifest, _ = _compile(h.app_spec(services=_services(h), composite=COMPOSITE))
    runner = _runner(tmp_path, manifest, FakeDocker(running={"db", "cache"}, fail="up"))
    with pytest.raises(BackendUnavailableError):
        await runner.start_services(RUNTIME_ID)


@pytest.mark.req("FP-06", "FT-04")
async def test_kubernetes_runner_refuses_held_services(tmp_path: Path, h: Any) -> None:
    app = h.app_spec(services=_services(h), composite=COMPOSITE, runtime={"profile": "cluster"})
    manifest, _decision = _compile(app)
    assert manifest.held_services == ["api"]
    runner = KubernetesRunner(home=tmp_path, kubectl=str(tmp_path / "no-kubectl-here"))
    with pytest.raises(UnsupportedError) as refused:
        await runner.provision(h.approved(manifest), h.lease())
    assert refused.value.details["held_services"] == ["api"]


# ----------------------------------------------------------------------------- store observation
@pytest.mark.req("FP-06", "FT-04")
def test_observation_commands_quote_validated_names_only() -> None:
    assert pg_observe_query("public.customers", "id") == 'SELECT "id"::text AS v FROM "public"."customers"'
    assert pg_observe_query("orders", "customer_id") == 'SELECT "customer_id"::text AS v FROM "orders"'
    for locator, field in [("public.customers; DROP TABLE x", "id"), ("a.b.c", "id"), ("orders", 'id"--')]:
        with pytest.raises(ValidationFailedError):
            pg_observe_query(locator, field)
    script = mongo_observe_script("orders", "customer.id")
    assert 'db.getCollection("orders")' in script and '["customer", "id"]' in script
    for collection, field in [("orders')", "id"), ("orders", "$where"), ("orders", "a..b")]:
        with pytest.raises(ValidationFailedError):
            mongo_observe_script(collection, field)
    assert pg_observed_values([{"v": "1"}, {"v": None}]) == ["1", None]
    assert mongo_observed_values(["6a00", None]) == ["6a00", None]
    with pytest.raises(ValidationFailedError):
        mongo_observed_values([1])


@pytest.mark.req("FP-06", "FT-04")
def test_redis_replies_are_parsed_without_echoing_keys() -> None:
    assert redis_scan_keys("shop:cart:k2\nshop:cart:k1\n\n") == ["shop:cart:k1", "shop:cart:k2"]
    assert redis_scan_keys('"shop:cart:k2"\n"shop:cart:k\\x31"\n') == ["shop:cart:k1", "shop:cart:k2"]  # --no-raw
    assert parse_redis_values('"1"\n(nil)\n"a\\x41\\"b"\n(integer) 3\n', expected=4) == ["1", None, 'aA"b', "3"]
    with pytest.raises(ValidationFailedError) as wrong:
        parse_redis_values("(error) WRONGTYPE Operation against a key holding the wrong kind of value\n", expected=1)
    assert wrong.value.details == {"error_class": "wrongtype"}
    with pytest.raises(ValidationFailedError):
        parse_redis_values('"1"\n', expected=2)
