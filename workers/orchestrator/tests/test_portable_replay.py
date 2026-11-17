"""Portable capsules (FP-28) and offline replay on a clean home (FT-24): exact prerequisites, no model calls."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from orch_testkit import FakeRunner
from sqlalchemy import select

from bugclone_api.db.models import Artifact, Capsule
from bugclone_api.services.artifacts import to_ref
from bugclone_capsule import (
    AdapterRef,
    DevicePrerequisite,
    EventScript,
    FileDigest,
    FixtureSet,
    PortabilityDocument,
    SourcePin,
    dependency_graph,
    read_portability,
    support_profile_id,
)
from bugclone_domain.enums import OracleOutcome, RunProfile, SupportLevel, Verdict
from bugclone_domain.models.app import AppSpec, ServiceSpec
from bugclone_domain.models.platform import CapabilityReport
from bugclone_orchestrator import portability as portability_module
from bugclone_orchestrator import replay_capsule
from bugclone_orchestrator.portability import check_prerequisites
from bugclone_orchestrator.replay import open_capsule


class ModelCallCounter:
    """Counts (and refuses) every model call path: provider factories, providers and the guarded caller."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import bugclone_llm
        import bugclone_llm.factory
        from bugclone_llm.providers.base import BaseProvider
        from bugclone_llm.providers.mock import MockProvider

        self.calls = 0

        def refuse(*_args: Any, **_kwargs: Any) -> Any:
            self.calls += 1
            raise AssertionError("replay must not call a model")

        async def refuse_async(*_args: Any, **_kwargs: Any) -> Any:
            return refuse()

        for target, name in (
            (bugclone_llm.factory, "get_provider"),
            (bugclone_llm.factory, "provider_from_env"),
            (bugclone_llm, "get_provider"),
            (bugclone_llm, "provider_from_env"),
        ):
            monkeypatch.setattr(target, name, refuse)
        monkeypatch.setattr(MockProvider, "generate", refuse_async)
        monkeypatch.setattr(BaseProvider, "generate", refuse_async)
        monkeypatch.setattr(bugclone_llm.StructuredCaller, "call", refuse_async)


async def _capsule(stack: Any, dest: Path) -> Path:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    case = await stack.case(project, source)
    plan_id, _ = await stack.submit_plan(case)
    run_id = await stack.start_run(case, plan_id=plan_id)
    await stack.drain()
    assert (await stack.run(run_id))["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
    async with stack.ctx.database.session() as session:
        capsule = (await session.execute(select(Capsule).where(Capsule.run_id == run_id))).scalar_one()
        artifact = await session.get(Artifact, capsule.capsule_artifact_id)
        assert artifact is not None
        ref = to_ref(artifact)
    bcz = dest / "capsule.bcz"
    await stack.ctx.artifacts.copy_to_path(ref, bcz)
    return bcz


class PreflightRunner(FakeRunner):
    def __init__(self, levels: dict[str, SupportLevel] | None = None) -> None:
        super().__init__()
        self.levels = levels or {}

    async def preflight(self) -> list[CapabilityReport]:
        names = ("docker-engine", "docker-compose", "runner-image", "browser-image", "runsc")
        return [
            CapabilityReport(
                component=name,
                level=self.levels.get(name, SupportLevel.SUPPORTED),
                remediation=None if self.levels.get(name) is None else f"provide {name}",
            )
            for name in names
        ]


@pytest.mark.req("FP-28", "FT-24", "T-17")
async def test_offline_replay_on_a_clean_home_checks_prerequisites_and_calls_no_model(
    stack_factory: Any, short_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with stack_factory() as stack:
        bcz = await _capsule(stack, short_tmp)
        source = stack.repo.checkout(stack.repo.bugged_sha, short_tmp / "src")
        clean_home = short_tmp / "clean"
        assert not clean_home.exists()
        counter = ModelCallCounter(monkeypatch)
        runner = PreflightRunner()
        result = await replay_capsule(bcz, source=source, home=clean_home, runner=runner)
        assert result.status == "COMPLETED", (result.message, result.reasons)
        assert result.verdict == Verdict.VERIFIED_REPRODUCTION and result.matches_capsule is True
        assert result.negative_control is not None and result.negative_control.outcome == OracleOutcome.PASS
        assert counter.calls == 0
        kinds = {c.kind for c in result.prerequisites}
        assert {"adapter", "support_profile", "host", "lockfile", "dependency_graph", "fixture_set"} <= kinds
        assert all(c.ok for c in result.prerequisites), [c for c in result.prerequisites if not c.ok]
        host = {c.name for c in result.prerequisites if c.kind == "host"}
        assert host == {"docker-engine", "docker-compose", "runner-image"}
        assert any("explicit directory" in note for note in result.limitations)
        assert runner.live == []


@pytest.mark.req("FP-28", "FT-24")
async def test_the_packaged_document_records_what_the_run_was_verified_on(stack_factory: Any, short_tmp: Path) -> None:
    async with stack_factory() as stack:
        bcz = await _capsule(stack, short_tmp)
        bundle = open_capsule(bcz, short_tmp / "jail")
        doc = bundle.portability
        assert doc is not None and doc == read_portability(bundle.root)
        assert doc.requires_model_provider is False
        assert doc.support_profile_ids == bundle.manifest.runtime.support_profile_ids
        assert doc.support_profile_ids == [
            f"{bundle.app_spec.adapter}@{bundle.app_spec.adapter_version}/postgresql/local_trusted"
        ]
        assert {a.kind for a in doc.adapters} == {"app", "datastore"}
        assert doc.source.snapshot_sha256 == bundle.manifest.source.snapshot_sha256
        assert [f.path for f in doc.dependency_graph.lockfiles] == ["requirements.txt"]
        assert doc.dependency_graph.start_order.index("db") < doc.dependency_graph.start_order.index("api")
        images = {i.service: i for i in doc.images}
        assert images["api"].origin == "build" and images["db"].origin in ("digest", "tag")
        (fixtures,) = doc.fixture_sets
        assert fixtures.datastore == bundle.app_spec.database_service and fixtures.engine == "postgresql"
        listed = {f.path: f.sha256 for f in bundle.manifest.files}
        assert all(f.sha256 == listed[f.path] for f in fixtures.files)


@pytest.mark.req("FT-24", "T-24")
async def test_a_different_dependency_lockfile_blocks_before_anything_runs(
    stack_factory: Any, short_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with stack_factory() as stack:
        bcz = await _capsule(stack, short_tmp)
        source = stack.repo.checkout(stack.repo.bugged_sha, short_tmp / "src")
        (source / "requirements.txt").write_bytes(b"fastapi==0.0.1\n")
        counter = ModelCallCounter(monkeypatch)
        runner = PreflightRunner()
        result = await replay_capsule(bcz, source=source, home=short_tmp / "clean", runner=runner)
        assert result.status == "FAILED" and result.blocked and result.error_code == "PREREQUISITES_MISSING"
        assert result.remediation and "lockfile" in result.remediation
        assert any("requirements.txt" in r for r in result.reasons)
        assert runner.provisioned == [] and counter.calls == 0


@pytest.mark.req("FT-24", "T-24")
async def test_a_missing_adapter_version_or_host_backend_blocks_with_remediation(
    stack_factory: Any, short_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with stack_factory() as stack:
        bcz = await _capsule(stack, short_tmp)
        source = stack.repo.checkout(stack.repo.bugged_sha, short_tmp / "src")
        real = portability_module.installed_adapters

        def older() -> dict[tuple[str, str], set[str]]:
            return {key: {"0"} if key[0] == "app" else versions for key, versions in real().items()}

        monkeypatch.setattr(portability_module, "installed_adapters", older)
        runner = PreflightRunner({"runner-image": SupportLevel.BLOCKED})
        result = await replay_capsule(bcz, source=source, home=short_tmp / "clean", runner=runner)
        assert result.status == "FAILED" and result.error_code == "PREREQUISITES_MISSING"
        missing = {(c.kind, c.name) for c in result.prerequisites if not c.ok}
        assert ("host", "runner-image") in missing
        assert any(kind == "adapter" and name.startswith("app:") for kind, name in missing)
        assert result.remediation and "provide runner-image" in result.remediation
        assert runner.provisioned == []


def _app() -> AppSpec:
    return AppSpec(
        source={"commit": "0123456789abcdef0123456789abcdef01234567"},
        adapter="fastapi-postgres",
        services=[
            ServiceSpec(name="db", role="target_database", image="postgres:17.5-alpine"),
            ServiceSpec(name="api", role="backend", build_context_ref=".", depends_on=["db"]),
        ],
        database_service="db",
    )


@pytest.mark.req("FP-28", "FT-24")
async def test_events_are_loaded_and_devices_or_foreign_fixture_sets_block(tmp_path: Path) -> None:
    from bugclone_adapters_apps import get_app_adapter

    app = _app()
    version = get_app_adapter("fastapi-postgres").manifest.version
    app = app.model_copy(update={"adapter_version": version})
    root = tmp_path / "capsule"
    (root / "tests").mkdir(parents=True)
    binding = {
        "plan": {
            "plan_id": "carrier",
            "dependency_id": "carrier-webhook",
            "steps": [{"step_id": "s1", "action": "publish", "channel": "carrier.events"}],
        },
        "protocol": "http",
    }
    (root / "tests" / "events-carrier.json").write_text(json.dumps(binding), encoding="utf-8")
    (root / "tests" / "events-bad.json").write_text("{", encoding="utf-8")
    doc = PortabilityDocument(
        support_profile_ids=[support_profile_id("fastapi-postgres", version, "postgresql", RunProfile.LOCAL_TRUSTED)],
        run_profile=RunProfile.LOCAL_TRUSTED,
        adapters=[AdapterRef(kind="app", name="fastapi-postgres", version=version)],
        source=SourcePin(kind="git_revision"),
        dependency_graph=dependency_graph(app),
        fixture_sets=[
            FixtureSet(datastore="db", engine="postgresql", files=[FileDigest(path="fixtures/schema.sql")]),
            FixtureSet(datastore="orders-mongo", engine="mongodb", files=[FileDigest(path="fixtures/mongo.json")]),
        ],
        event_scripts=[
            EventScript(id="carrier", file=FileDigest(path="tests/events-carrier.json")),
            EventScript(id="bad", file=FileDigest(path="tests/events-bad.json")),
        ],
        device_prerequisites=[
            DevicePrerequisite(
                profile_id="pixel-api-34",
                platform="android",
                os_version="14",
                automation_driver="uiautomator2",
                host_tools=["adb", "emulator"],
            )
        ],
    )
    report = await check_prerequisites(
        doc,
        root=root,
        app=app,
        app_dir=tmp_path,
        manifest_snapshot=None,
        source_verified=False,
        runner=PreflightRunner(),
        profile=RunProfile.LOCAL_TRUSTED,
        which=lambda tool: "/usr/bin/adb" if tool == "adb" else None,
    )
    by = {(c.kind, c.name): c for c in report.checks}
    assert by[("fixture_set", "db:postgresql")].ok
    assert not by[("fixture_set", "orders-mongo:mongodb")].ok
    assert by[("event", "carrier")].ok and "carrier" in report.event_plans
    assert not by[("event", "bad")].ok
    device = by[("device", "pixel-api-34")]
    assert not device.ok and device.found is not None and "missing: emulator" in device.found
    assert by[("support_profile", doc.support_profile_ids[0])].ok


@pytest.mark.req("FT-24")
async def test_event_plans_reach_the_runner_with_every_execution() -> None:
    from bugclone_domain.models.platform import EventPlanBinding
    from bugclone_orchestrator.evaluation import EvaluationTarget, Evaluator
    from bugclone_orchestrator.replay import StandaloneContext

    class Stop(Exception):
        pass

    seen: list[dict[str, Any]] = []

    class Recording:
        async def execute_plan(self, runtime_id: str, plan: Any, **kwargs: Any) -> Any:
            seen.append(kwargs)
            raise Stop

    binding = EventPlanBinding.model_validate(
        {
            "plan": {
                "plan_id": "carrier",
                "dependency_id": "carrier-webhook",
                "steps": [{"step_id": "s1", "action": "publish", "channel": "carrier.events"}],
            }
        }
    )
    target = EvaluationTarget(
        runtime_id="rt",
        spec=None,  # type: ignore[arg-type]
        executable=None,  # type: ignore[arg-type]
        schema_sql=None,
        dataset_schema=None,
        db_service=None,
        limits=None,  # type: ignore[arg-type]
        event_plans={"carrier": binding},
    )
    evaluator = Evaluator(ctx=StandaloneContext(Path(".")), run_id="r", runner=Recording(), target=target, record=False)
    with pytest.raises(Stop):
        await evaluator._execute(
            fixture=None, fixture_sql=None, candidate_hash="c", reference=None, run_index=1, negative=False
        )
    assert seen[0]["event_plans"] == {"carrier": binding}
