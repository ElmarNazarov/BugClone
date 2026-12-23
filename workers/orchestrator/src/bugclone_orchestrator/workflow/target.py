# SPDX-License-Identifier: Apache-2.0
"""Provisioning an application under test and wiring the evaluator (shared by all workflows)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bugclone_datastores import get_datastore_adapter
from bugclone_domain.compile import ExecutablePlan, compile_executable_plan
from bugclone_domain.enums import ApprovalType, SandboxState
from bugclone_domain.errors import BackendUnavailableError, BugCloneError, PolicyDeniedError, ValidationFailedError
from bugclone_domain.models.app import ApprovedLaunchManifest, AppSpec, LaunchManifest, RuntimeRef
from bugclone_domain.models.dataset import DatasetSchema
from bugclone_domain.models.faults import FaultProfile
from bugclone_domain.models.oracle import OracleSpec
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_domain.protocols import ExecutionLimits
from bugclone_orchestrator.datasets import read_optional
from bugclone_orchestrator.evaluation import EvaluationTarget, Evaluator
from bugclone_orchestrator.logs import get_logger
from bugclone_orchestrator.sandbox import SandboxManager

log = get_logger("target")
POSTGRES_HINTS = ("postgres", "postgis", "timescale")


class BuildNeedsEgress(Exception):
    """The offline image build failed; dependency downloads need an ENABLE_DEPENDENCY_EGRESS approval."""

    def __init__(self, services: list[str], app_spec_hash: str | None = None) -> None:
        super().__init__("image build failed without network access")
        self.services = services
        self.app_spec_hash = app_spec_hash


def build_services(app: AppSpec) -> list[str]:
    return sorted(s.name for s in app.services if s.build_context_ref)


def compile_manifest(
    ctx: Any,
    *,
    app: AppSpec,
    project_id: str,
    run_id: str,
    policy: ProjectPolicy,
    granted: set[ApprovalType],
    fault_proxies: Sequence[FaultProfile] = (),
) -> LaunchManifest:
    """The policy-checked launch manifest. ``fault_proxies`` are the approved FP-14 profiles of the oracle
    (``OracleSpec.fault_proxies``): the runner places them at provision time and they are part of the
    manifest id, so a sandbox is never reused for an evaluation with different faults."""
    from bugclone_runner.policy import compile_launch_manifest

    manifest, decision = compile_launch_manifest(
        app, project_id=project_id, run_id=run_id, policy=policy, granted=granted, fault_proxies=fault_proxies
    )
    if not decision.allowed:
        for violation in decision.violations:
            ctx.metrics.sandbox_denied(str(violation.rule))
        raise PolicyDeniedError(
            "the launch manifest violates the sandbox policy",
            details={"violations": [{"rule": v.rule, "field": v.field} for v in decision.violations]},
        )
    return manifest


async def provision(
    ctx: Any,
    sandboxes: SandboxManager,
    *,
    manifest: LaunchManifest,
    approval_id: str | None,
    scope_hash: str,
    app_dir: Path,
) -> RuntimeRef:
    """Provision (or reuse) the sandbox. Raises ``BuildNeedsEgress`` for an offline build failure."""
    approved = ApprovedLaunchManifest(manifest=manifest, approval_id=approval_id, scope_hash=scope_hash)
    try:
        ref = await sandboxes.acquire(approved, snapshot_dir=app_dir)
    except ValidationFailedError as exc:
        if (exc.details or {}).get("build_network") == "none" and not manifest.build_egress_allowed:
            services = sorted(s.name for s in manifest.services if s.build_context_ref)
            raise BuildNeedsEgress(services, manifest.app_spec_hash) from exc
        raise
    if ref.status != SandboxState.READY:
        await sandboxes.cleanup(ref.runtime_id, reason="unhealthy")
        raise BackendUnavailableError(
            "the application did not become healthy in the sandbox",
            details={"status": ref.status.value, "remediation": "check the service health checks and logs"},
        )
    return ref


def is_postgres(app: AppSpec) -> bool:
    if app.database_service is None:
        return False
    for svc in app.services:
        if svc.name == app.database_service:
            image = (svc.image or "").lower()
            return any(h in image for h in POSTGRES_HINTS) or svc.image is None
    return False


def schema_sql_of(app: AppSpec, app_dir: Path, fallback: str | None = None) -> str | None:
    return read_optional(app_dir, app.schema_sql_path) or fallback


async def introspect_schema(runner: Any, runtime_id: str, *, db_service: str, schema_sql: str) -> DatasetSchema:
    """Live schema of a freshly reset database through the datastore adapter."""
    adapter = get_datastore_adapter("postgresql")
    await runner.reset_database(runtime_id, schema_sql=schema_sql, service=db_service)
    rows = await runner.introspect_postgres(runtime_id, service=db_service, query=adapter.introspection_query())
    schema: DatasetSchema = adapter.schema_from_introspection(rows)
    return schema


def _snapshot_declaration(app_dir: Path) -> Any | None:
    from bugclone_runner.auth import AuthDeclaration

    try:
        return AuthDeclaration.from_snapshot(app_dir)
    except BugCloneError:
        raise
    except Exception as exc:  # the adapter SDK raises its own lifecycle and validation errors
        raise ValidationFailedError(
            "the auth declaration of bugclone.app.yaml is invalid", details={"error": type(exc).__name__}
        ) from None


def declaration_from_app_spec(app_spec: Any, *, fallback_accounts: list[str] | None = None) -> Any | None:
    """The token-issuing declaration of ``AppSpec.auth`` (``None`` when it declares no bearer tokens).

    Accounts: ``AuthSpec.accounts`` (0.11); empty means every synthetic account (contract section 9),
    narrowed to ``fallback_accounts`` (the manifest's bearer-token accounts) when the caller knows them."""
    from bugclone_runner.auth import AuthDeclaration

    auth = getattr(app_spec, "auth", None)
    issue = getattr(auth, "issue_command", None)
    if auth is None or getattr(auth, "scheme", "none") != "bearer" or issue is None:
        return None
    accounts = [str(a) for a in getattr(auth, "accounts", None) or []]
    if not accounts:
        accounts = list(fallback_accounts) if fallback_accounts else [str(a) for a in app_spec.synthetic_accounts]
    return AuthDeclaration(
        scheme="bearer",
        header=str(auth.header),
        service=str(issue.service),
        argv=[str(a) for a in issue.argv],
        timeout_s=float(issue.timeout_s),
        accounts=accounts,
    )


def auth_declaration(app_dir: Path, app_spec: Any | None = None) -> Any | None:
    """The synthetic-account auth declaration that issues bearer tokens (``None`` otherwise); the
    evaluator mints tokens after every database reset and fixture load.

    The typed ``AppSpec.auth`` is the source (wave-4 contracts, section 9). Without it (an AppSpec
    from an adapter that does not fill ``auth`` yet) the snapshot's ``bugclone.app.yaml`` is read."""
    spec_auth = getattr(app_spec, "auth", None)
    if spec_auth is not None:
        if getattr(spec_auth, "scheme", "none") != "bearer":
            return None
        fallback: list[str] | None = None
        if not getattr(spec_auth, "accounts", None):
            snapshot = _snapshot_declaration(app_dir)
            fallback = list(snapshot.accounts) if snapshot is not None and snapshot.issues_tokens else None
        return declaration_from_app_spec(app_spec, fallback_accounts=fallback)
    declared = _snapshot_declaration(app_dir)
    if declared is None or not declared.issues_tokens:
        return None
    return declared


def token_table_of(app_spec: Any) -> str | None:
    """``AppSpec.auth.token_table`` (0.11): the table whose rows are seed-time secrets."""
    table = getattr(getattr(app_spec, "auth", None), "token_table", None)
    return str(table) if table else None


def token_table_names(table: str | None, engine: str = "postgresql") -> set[str]:
    if not table:
        return set()
    names = {table}
    if "." not in table and engine == "postgresql":
        names.add(f"public.{table}")
    elif table.startswith("public."):
        names.add(table.removeprefix("public."))
    return names


def without_token_table(schema: DatasetSchema, table: str | None) -> DatasetSchema:
    """``schema`` without the auth token table: datasets, reductions, fixtures and capsules never
    carry token rows (they exist only after the trusted issue command ran in the sandbox)."""
    names = token_table_names(table, schema.engine)
    if not names or not any(t.name in names for t in schema.tables):
        return schema
    tables = [
        t.model_copy(update={"foreign_keys": [fk for fk in t.foreign_keys if fk.ref_table not in names]})
        for t in schema.tables
        if t.name not in names
    ]
    return schema.model_copy(update={"tables": tables})


def without_token_columns(columns: list[str], table: str | None, engine: str = "postgresql") -> list[str]:
    """``columns`` without those of the auth token table, which ``without_token_table`` removed from
    the schema: the engine refuses sensitive columns of unknown tables, and no fixture has token rows."""
    names = token_table_names(table, engine)
    return [column for column in columns if column.rpartition(".")[0] not in names]


@dataclass(frozen=True)
class CompiledOracle:
    spec: OracleSpec
    executable: ExecutablePlan


def compile_oracle(spec: OracleSpec) -> CompiledOracle:
    compiled, executable = compile_executable_plan(spec)
    return CompiledOracle(compiled, executable)


def make_evaluator(
    ctx: Any,
    *,
    run_id: str,
    runner: Any,
    ref: RuntimeRef,
    oracle: CompiledOracle,
    schema_sql: str | None,
    dataset_schema: DatasetSchema | None,
    db_service: str | None,
    checkpoint: Callable[[], Awaitable[None]] | None,
    record: bool = True,
    auth: Any | None = None,
    event_plans: dict[str, Any] | None = None,
    restore_state: Callable[[], Awaitable[Any]] | None = None,
) -> Evaluator:
    target = EvaluationTarget(
        runtime_id=ref.runtime_id,
        spec=oracle.spec,
        executable=oracle.executable,
        schema_sql=schema_sql,
        dataset_schema=dataset_schema,
        db_service=db_service,
        limits=ExecutionLimits(timeout_ms=ctx.config.execution_timeout_ms),
        auth=auth,
        event_plans=event_plans or None,
        restore_state=restore_state,
        fault_targets=tuple(p.target_service for p in oracle.spec.fault_proxies),
    )
    return Evaluator(ctx=ctx, run_id=run_id, runner=runner, target=target, checkpoint=checkpoint, record=record)
