# SPDX-License-Identifier: Apache-2.0
"""Runner wiring of the worker: synthetic tokens after every reset, screenshots as stored artifacts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from bugclone_api.settings import Settings
from bugclone_domain.enums import OracleOutcome, SandboxState
from bugclone_domain.errors import BackendUnavailableError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import AuthSpec, RuntimeRef
from bugclone_domain.models.oracle import ExecutionReceipt, InfraStatus, OracleSpec
from bugclone_orchestrator.config import OrchestratorConfig
from bugclone_orchestrator.context import build_context
from bugclone_orchestrator.replay import StandaloneContext
from bugclone_orchestrator.workflow.target import auth_declaration, compile_oracle, make_evaluator

REPO = Path(__file__).resolve().parents[3]
WAREHOUSE = REPO / "examples" / "warehouse-crm"
DEMO = REPO / "examples" / "demo-order-system"
RUNTIME = "rt-wiring"


class RecordingRunner:
    """Records the order of sandbox calls; token issuance can be made to fail."""

    def __init__(self, *, fail_tokens: bool = False, refuse_tokens: bool = False) -> None:
        self.calls: list[str] = []
        self.fail_tokens = fail_tokens
        self.refuse_tokens = refuse_tokens

    async def reset_database(self, runtime_id: str, *, schema_sql: str, service: str) -> None:
        self.calls.append("reset")

    async def load_fixture_sql(self, runtime_id: str, sql: str, *, service: str, **_: Any) -> dict[str, Any]:
        self.calls.append("load")
        return {"loaded": True, "row_counts": {"public.sales_orders": 1}}

    async def issue_actor_tokens(self, runtime_id: str, auth: Any) -> list[str]:
        self.calls.append("tokens")
        if self.fail_tokens:
            raise BackendUnavailableError("token issue command timed out")
        if self.refuse_tokens:
            raise ValidationFailedError("token issue command failed", details={"exit_code": 1})
        return sorted(auth.accounts)

    async def execute_plan(self, runtime_id: str, plan: Any, *, run_id: str, **_: Any) -> ExecutionReceipt:
        self.calls.append("execute")
        return ExecutionReceipt(
            receipt_id=new_id(),
            run_id=run_id,
            runtime_id=runtime_id,
            started_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
            infra=InfraStatus(target_healthy=True, runner_ok=True),
        )


def _evaluator(runner: RecordingRunner, home: Path, *, auth: Any) -> Any:
    ctx = StandaloneContext(home, OrchestratorConfig(infra_retries=0))
    spec = OracleSpec.model_validate(yaml.safe_load((WAREHOUSE / "oracle.yaml").read_text(encoding="utf-8")))
    ref = RuntimeRef(
        runtime_id=RUNTIME,
        run_id="run-wiring",
        status=SandboxState.READY,
        network_name="bctest-wiring",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    return make_evaluator(
        ctx,
        run_id="run-wiring",
        runner=runner,
        ref=ref,
        oracle=compile_oracle(spec),
        schema_sql="CREATE TABLE t (id int);",
        dataset_schema=None,
        db_service="db",
        checkpoint=None,
        record=False,
        auth=auth,
    )


@pytest.mark.req("FR-28", "TH-13")
def test_auth_declaration_only_for_token_issuing_manifests() -> None:
    declared = auth_declaration(WAREHOUSE)
    assert declared is not None and declared.issues_tokens
    assert declared.service == "api"
    assert {"operator-01", "buyer-01"} <= set(declared.accounts)
    assert auth_declaration(DEMO) is None


def _warehouse_spec(**auth: Any) -> Any:
    from bugclone_adapter_sdk.app_manifest import app_spec_from_manifest, load_app_manifest
    from bugclone_domain.models.app import AppSourceLock

    spec = app_spec_from_manifest(load_app_manifest(WAREHOUSE / "bugclone.app.yaml"), source=AppSourceLock())
    declared = {
        "scheme": "bearer",
        "header": "Authorization",
        "issue_command": {
            "service": "api",
            "argv": ["python", "-m", "app.issue_tokens", "buyer-01", "operator-01"],
            "output": "json_account_token_map",
            "timeout_s": 30,
        },
        **auth,
    }
    return spec.model_copy(update={"auth": AuthSpec.model_validate(declared)})


@pytest.mark.req("FR-28", "TH-13")
def test_the_typed_app_spec_auth_is_the_token_declaration(tmp_path: Path) -> None:
    """Wave-4 contracts section 9: tokens are minted from AppSpec.auth (no manifest note is parsed)."""
    spec = _warehouse_spec(accounts=["buyer-01", "operator-01"], token_table="api_tokens")
    declared = auth_declaration(tmp_path, spec)  # no manifest in the directory: AppSpec alone decides
    assert declared is not None and declared.issues_tokens
    assert (declared.service, declared.accounts, declared.timeout_s) == ("api", ["buyer-01", "operator-01"], 30.0)
    assert declared.argv[-2:] == ["buyer-01", "operator-01"]
    # empty accounts: every synthetic account, narrowed to the manifest's bearer accounts when it is there
    every = auth_declaration(tmp_path, _warehouse_spec())
    assert every is not None and every.accounts == spec.synthetic_accounts
    narrowed = auth_declaration(WAREHOUSE, _warehouse_spec())
    assert narrowed is not None and narrowed.accounts == auth_declaration(WAREHOUSE).accounts
    # an explicit "none" scheme turns tokens off even when the manifest declares a command
    assert auth_declaration(WAREHOUSE, spec.model_copy(update={"auth": AuthSpec()})) is None
    # an AppSpec without auth (older adapters): the snapshot's bugclone.app.yaml is the fallback
    legacy = auth_declaration(WAREHOUSE, spec.model_copy(update={"auth": None}))
    assert legacy is not None and legacy.argv == auth_declaration(WAREHOUSE).argv


@pytest.mark.req("FR-28", "FR-24", "TH-13")
def test_the_token_table_is_excluded_from_the_dataset_schema() -> None:
    from bugclone_domain.models.dataset import DatasetSchema
    from bugclone_orchestrator.workflow.target import token_table_of, without_token_table

    schema = DatasetSchema.model_validate_json(
        (WAREHOUSE / "reference" / "dataset-schema.json").read_text(encoding="utf-8")
    )
    spec = _warehouse_spec(token_table="api_tokens")
    assert token_table_of(spec) == "api_tokens"
    trimmed = without_token_table(schema, token_table_of(spec))
    names = {t.name for t in trimmed.tables}
    assert "public.api_tokens" not in names and names == {t.name for t in schema.tables} - {"public.api_tokens"}
    assert all(fk.ref_table != "public.api_tokens" for t in trimmed.tables for fk in t.foreign_keys)
    assert without_token_table(schema, None) is schema
    assert token_table_of(_warehouse_spec()) is None


@pytest.mark.req("FR-28", "TH-13")
def test_columns_of_the_token_table_are_not_sent_as_sensitive_columns() -> None:
    from bugclone_orchestrator.workflow.target import without_token_columns

    columns = ["public.users.email", "public.api_tokens.token_sha256", "api_tokens.account"]
    assert without_token_columns(columns, "api_tokens") == ["public.users.email"]
    assert without_token_columns(columns, None) == columns


@pytest.mark.req("FR-28", "FR-25", "TH-13")
@pytest.mark.parametrize("source", ["app_spec", "manifest"])
async def test_tokens_are_issued_after_every_reset_and_load(short_tmp: Path, source: str) -> None:
    runner = RecordingRunner()
    spec = _warehouse_spec(accounts=["buyer-01", "operator-01"]) if source == "app_spec" else None
    evaluator = _evaluator(runner, short_tmp, auth=auth_declaration(WAREHOUSE, spec))
    for index in (1, 2):
        rec = await evaluator.evaluate(
            key=f"k{index}", fixture=None, fixture_sql="INSERT INTO t VALUES (1);", candidate_hash="c", reference=None
        )
        assert rec.loaded and rec.result is not None
    assert runner.calls == ["reset", "load", "tokens", "execute"] * 2


@pytest.mark.req("FR-28", "T-11")
async def test_token_failure_is_an_infrastructure_outcome_never_a_verdict(short_tmp: Path) -> None:
    runner = RecordingRunner(fail_tokens=True)
    evaluator = _evaluator(runner, short_tmp, auth=auth_declaration(WAREHOUSE))
    rec = await evaluator.evaluate(
        key="k", fixture=None, fixture_sql="INSERT INTO t VALUES (1);", candidate_hash="c", reference=None
    )
    assert rec.classification == "infra"
    assert rec.result is None and rec.load_error == "auth:BACKEND_UNAVAILABLE"
    assert "execute" not in runner.calls


@pytest.mark.req("FR-24", "FR-28", "T-11")
async def test_a_dataset_the_token_issue_refuses_is_an_unloadable_candidate(short_tmp: Path) -> None:
    """The command ran and refused (e.g. a reduction removed the synthetic accounts): the candidate is
    not a valid test state; it is neither infrastructure (retried forever) nor a verdict."""
    runner = RecordingRunner(refuse_tokens=True)
    evaluator = _evaluator(runner, short_tmp, auth=auth_declaration(WAREHOUSE))
    rec = await evaluator.evaluate(
        key="k", fixture=None, fixture_sql="INSERT INTO t VALUES (1);", candidate_hash="c", reference=None
    )
    assert rec.classification == "invalid"
    assert rec.result is None and rec.load_error == "auth:refused:VALIDATION_FAILED"
    assert "execute" not in runner.calls


@pytest.mark.req("FR-28")
async def test_apps_without_token_issuance_skip_the_step(short_tmp: Path) -> None:
    runner = RecordingRunner()
    evaluator = _evaluator(runner, short_tmp, auth=None)
    rec = await evaluator.evaluate(
        key="k", fixture=None, fixture_sql="INSERT INTO t VALUES (1);", candidate_hash="c", reference=None
    )
    assert rec.result is not None and rec.result.outcome != OracleOutcome.MATCHED_FAILURE
    assert runner.calls == ["reset", "load", "execute"]


@pytest.mark.req("FR-12", "FR-28")
async def test_worker_runner_stores_screenshots_as_project_artifacts(short_tmp: Path) -> None:
    settings = Settings(home=short_tmp / "home")
    ctx = build_context(settings, executor_id="worker-wiring")
    try:
        runner = ctx.runner()
        assert runner.artifact_sink is not None
        ref = await runner.artifact_sink("proj-wiring", "shot.png", b"\x89PNG\r\n\x1a\nsynthetic", "image/png")
        assert ref.startswith("artifact:")
        artifact_id = ref.removeprefix("artifact:")
        assert artifact_id
        assert ctx.runner() is runner, "the runner is memoized per worker"
    finally:
        await ctx.database.dispose()


@pytest.mark.req("FP-26", "FR-12")
async def test_kubernetes_mode_routes_cluster_and_hardened_sandboxes_to_the_cluster(
    short_tmp: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Helm worker in Kubernetes mode (worker.runner.mode=kubernetes): cluster and hardened sandboxes
    run through KubernetesRunner; local_trusted keeps the remote Docker runner host when one is set."""
    from bugclone_domain.enums import RunProfile
    from bugclone_runner.docker_runner import DockerRunner
    from bugclone_runner.kubernetes import KubernetesRunner
    from bugclone_runner.routing import ProfileRouter

    monkeypatch.setenv("BUGCLONE_RUNNER_MODE", "kubernetes")
    monkeypatch.setenv("BUGCLONE_K8S_EXECUTOR_ID", "bc-wiring-worker")
    monkeypatch.setenv("BUGCLONE_K8S_HARDENED_RUNTIME_CLASS", "gvisor")
    monkeypatch.setenv("BUGCLONE_K8S_SANDBOX_ROLE", "bc-sandbox")
    monkeypatch.setenv("BUGCLONE_K8S_SERVICE_ACCOUNT", "bugclone:bc-worker")
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    settings = Settings(home=short_tmp / "home")
    ctx = build_context(settings, executor_id="worker-wiring")
    try:
        runner = ctx.runner()
        assert isinstance(runner, ProfileRouter) and runner.docker is None
        assert isinstance(runner.kubernetes, KubernetesRunner)
        assert runner.kubernetes.executor_id == "bc-wiring-worker"
        assert runner.kubernetes.hardened_runtime_class == "gvisor"
        assert runner.backend_for(RunProfile.HARDENED) is runner.kubernetes
        assert ctx.runner() is runner, "the runner is memoized per worker"
    finally:
        await ctx.database.dispose()
    monkeypatch.setenv("DOCKER_HOST", "tcp://runner.test.internal:2376")
    ctx = build_context(settings, executor_id="worker-wiring")
    try:
        runner = ctx.runner()
        assert isinstance(runner.docker, DockerRunner) and runner.docker.executor_id == "worker-wiring"
        assert runner.backend_for(RunProfile.LOCAL_TRUSTED) is runner.docker
        assert runner.backend_for(RunProfile.CLUSTER) is runner.kubernetes
    finally:
        await ctx.database.dispose()
