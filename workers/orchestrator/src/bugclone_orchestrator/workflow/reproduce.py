# SPDX-License-Identifier: Apache-2.0
"""ReproduceWorkflow: ingest -> plan -> approve -> provision -> baseline -> synthesize -> reduce ->
verify -> package -> cleanup (guide §5, Master §7.2-7.6).

The workflow is replayed from the start on every claim. Every side effect is an activity with a
logical key, every engine call is deterministic for its inputs, and status transitions only move
forward, so a resumed run re-derives its state from receipts without repeating work (T-19). The
LLM is never the judge: every verdict comes from ``bugclone_oracle`` (FR-21..FR-26).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select

from bugclone_api.db.models import Analysis, Artifact
from bugclone_api.services import analysis as analysis_service
from bugclone_api.services import runs
from bugclone_api.services.artifacts import to_ref
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import (
    ApprovalType,
    DataMode,
    ExportGate,
    OracleOutcome,
    RunEventType,
    RunKind,
    RunStatus,
    Stage,
    Verdict,
)
from bugclone_domain.errors import (
    BackendUnavailableError,
    BudgetExhaustedError,
    BugCloneError,
    NotFoundError,
    ValidationFailedError,
)
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import AppSpec, LaunchManifest, RuntimeRef
from bugclone_domain.models.dataset import (
    CandidateMetrics,
    DatasetReport,
    DatasetSchema,
    Fixture,
    MinimizationCoverage,
    RowRef,
    ScopedPredicate,
    TableTarget,
)
from bugclone_domain.models.engine import (
    CandidateGenerateInput,
    CandidateGenerateResult,
    ReduceLastResult,
    ReduceNextInput,
)
from bugclone_domain.models.evidence import AnalysisResult, Observation
from bugclone_domain.models.faults import FaultEventLog
from bugclone_domain.models.oracle import OracleResult, OracleSpec, ReferenceSignature, TestPlan, VerificationSummary
from bugclone_domain.models.platform import CompositeBarrierReport
from bugclone_oracle import aggregate_verification, reference_from_result
from bugclone_orchestrator.composite import COMPOSITE_LIMITATION, CompositeRestorer, barrier_summary, load_composite
from bugclone_orchestrator.datasets import (
    ManifestReference,
    child_foreign_keys,
    count_targets,
    fixture_digest,
    load_manifest_reference,
    load_openapi,
    named_key_value,
    negative_control_bases,
    pin_witness,
    reduction_roots,
    rekey_row,
    restrict_to_schema,
    sensitive_columns,
    sensitive_values,
    token_accounts,
    witness_ids,
)
from bugclone_orchestrator.evaluation import (
    DATA_NEGATIVE_NOTE,
    SEQUENCE_NEGATIVE_NOTE,
    EvaluationRecord,
    Evaluator,
    pre_action_oracle,
    sequence_negative_oracle,
    violation_without_trigger,
)
from bugclone_orchestrator.logs import get_logger
from bugclone_orchestrator.runstate import RunHandle
from bugclone_orchestrator.sandbox import SandboxManager
from bugclone_orchestrator.signals import FinishRun, RetryLater, WaitForInput
from bugclone_orchestrator.snapshots import SnapshotCheckout, materialize_source
from bugclone_orchestrator.workflow.gates import (
    GrantedApproval,
    approved_build_egress,
    egress_scope,
    ensure_plan_matches_app,
    is_approved,
    launch_plan_gate,
    reference_data_scope,
    scoped_gate,
)
from bugclone_orchestrator.workflow.inputs import USABLE_ARTIFACT_STATUSES, RunInputs, inspect_app, load_inputs
from bugclone_orchestrator.workflow.target import (
    BuildNeedsEgress,
    CompiledOracle,
    auth_declaration,
    compile_manifest,
    compile_oracle,
    introspect_schema,
    is_postgres,
    make_evaluator,
    provision,
    schema_sql_of,
    token_table_of,
    without_token_columns,
    without_token_table,
)

log = get_logger("reproduce")

STATUS_ORDER: dict[RunStatus, int] = {
    RunStatus.QUEUED: 0,
    RunStatus.RETRYING: 0,
    RunStatus.INGESTING: 1,
    RunStatus.PLANNING: 2,
    RunStatus.PROVISIONING: 3,
    RunStatus.BASELINE: 4,
    RunStatus.SEARCHING: 5,
    RunStatus.VERIFYING: 6,
    RunStatus.PACKAGING: 7,
}
MAX_REDUCE_EVALUATIONS = 400
MAX_SYNTH_ROWS = 5000
MAX_NEGATIVE_BASES = 24
PACKAGED_VERDICTS = {Verdict.VERIFIED_REPRODUCTION, Verdict.SYMPTOM_REPRODUCED}


class AnalysisOutcome(BaseModel):
    result: AnalysisResult
    plan: TestPlan | None = None


@dataclass
class PlanContext:
    checkout: SnapshotCheckout
    app: AppSpec
    app_hash: str
    plan: TestPlan
    oracle: CompiledOracle
    launch: GrantedApproval
    manifest_ref: ManifestReference
    reference_artifact: tuple[str, str] | None = None  # (artifact id, sha256) of approved real data


@dataclass
class DataState:
    schema: DatasetSchema | None
    schema_sql: str | None
    db_service: str | None
    seed: int
    predicates: list[ScopedPredicate]
    targets: list[TableTarget]
    sensitive_cols: list[str]
    forbidden: list[str]
    reference: Fixture | None = None
    reference_hash: str | None = None
    reference_origin: str = "none"  # manifest | artifact | synthetic | none
    reference_real: bool = False
    signature: ReferenceSignature | None = None
    baseline: OracleResult | None = None
    attempts: list[OracleResult] = field(default_factory=list)
    candidates: list[CandidateMetrics] = field(default_factory=list)
    report: DatasetReport = field(default_factory=DatasetReport)
    minimal: Fixture | None = None
    minimal_hash: str | None = None
    dataset_spec_id: str | None = None


def stable_seed(*parts: str) -> int:
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % (2**31 - 1)


class ReproduceWorkflow:
    def __init__(self, ctx: Any, handle: RunHandle) -> None:
        self.ctx = ctx
        self.handle = handle
        self.run_id = handle.run_id
        self.inputs: RunInputs | None = None
        self.sandboxes: SandboxManager | None = None
        self._engine: Any | None = None
        self._engine_error: str | None = None
        self.limitations: list[str] = []
        self.principal_id: str | None = None
        self.launch_manifest: LaunchManifest | None = None
        self.negative_fixture: Fixture | None = None
        self.negative_oracle: OracleSpec | None = None  # a sequence negative control (DISCOVERY_VERIFY)
        self.replays: list[OracleResult] = []
        self.report_extra: dict[str, Any] = {}
        self.export_gate: ExportGate | None = None
        self.lab_reference: ReferenceSignature | None = None
        self.fault_event_files: dict[str, bytes] = {}  # FP-14: capsule evidence name -> fault-event log

    # ------------------------------------------------------------------ helpers
    async def advance(self, target: RunStatus, reason: str) -> None:
        view = await self.handle.view()
        current = STATUS_ORDER.get(view.status)
        if current is None:
            return
        if view.status in (RunStatus.QUEUED, RunStatus.RETRYING) or current < STATUS_ORDER[target]:
            await self.handle.transition(target, reason=reason)

    async def engine(self) -> Any | None:
        if self._engine is not None:
            return self._engine
        if self._engine_error is not None:
            return None
        try:
            self._engine = self.ctx.engine()
        except BackendUnavailableError as exc:
            self._engine_error = exc.message
            self.limitations.append(f"dataset engine unavailable: {exc.message}")
            return None
        return self._engine

    async def cleanup(self, *, reason: str) -> None:
        engine, self._engine = self._engine, None
        if engine is not None:
            try:
                await engine.close()
            except Exception as exc:
                log.warning("engine close failed", extra={"run_id": self.run_id, "error": type(exc).__name__})
        if self.sandboxes is not None:
            await self.sandboxes.cleanup_all(reason=reason)

    async def record(self, fn: Any) -> Any:
        async with self.ctx.database.transaction() as session:
            return await fn(session)

    # ------------------------------------------------------------------ entry
    async def execute(self) -> None:
        self.inputs = await load_inputs(self.ctx, self.run_id)
        self.principal_id = await self.ctx.service_principal_id()
        if self.inputs.plan_record_id:
            approved = await self._load_plan_record(self.inputs.plan_record_id)
            if approved.device is not None:
                # FP-18..20: a native app on a device adapter; no sandbox, dataset or engine is involved.
                from bugclone_orchestrator.workflow.device_run import DeviceRunWorkflow

                await DeviceRunWorkflow(self, approved).execute()
                return
        self.lab_reference = self._lab_reference()
        checkout, observations = await self.ingest()
        pc = await self.plan(checkout, observations)
        ref = await self.provision(pc)
        data, evaluator = await self.baseline(pc, ref)
        if data.reference is None or (
            data.signature is not None and (data.reference_real or data.reference_origin == "manifest")
        ):
            # Synthesis builds a dataset from the schema when there is no reference, and replaces a
            # reference that reproduced (Master §7.5). A reference that did not reproduce is the
            # reporter's data not showing the failure: inventing rows in the triggering state would
            # verify a failure the report does not describe.
            await self.synthesize(pc, data, evaluator)
        if data.signature is None:
            await self.finish_without_reproduction(data)
            return
        await self.reduce(pc, data, evaluator)
        summary, negative = await self.verify(pc, data, evaluator)
        await self.record_fault_events(pc, ref, evaluator)
        capsule_id = None
        if summary.verdict in PACKAGED_VERDICTS:
            from bugclone_orchestrator.workflow.packaging import package_run

            await self.advance(RunStatus.PACKAGING, "packaging the repro capsule")
            await self.handle.stage(Stage.PACKAGE)
            capsule_id = await package_run(self, pc, data, summary, negative)
        await self.finish(summary, data, capsule_id=capsule_id)

    def _lab_reference(self) -> ReferenceSignature | None:
        """``DISCOVERY_VERIFY``: the reference signature recorded when the finding was handed off
        (its triage replay in the discovery lab, provenance ``discovery_episode``). The baseline and
        every replay are compared with it and it is never replaced by a baseline of this run, so a
        verified run confirms exactly the failure discovery found (§21 DT-13)."""
        assert self.inputs is not None
        run = self.inputs.run
        if run.kind != RunKind.DISCOVERY_VERIFY:
            return None
        raw = run.reference_signature
        if not raw:
            self.limitations.append("the finding has no recorded lab reference; the baseline signature is used")
            return None
        try:
            reference = ReferenceSignature.model_validate(raw)
        except ValueError:
            self.limitations.append("the recorded lab reference is invalid; the baseline signature is used")
            return None
        if reference.provenance != "discovery_episode":
            return None
        return reference

    # ------------------------------------------------------------------ ingest
    async def ingest(self) -> tuple[SnapshotCheckout | None, list[Observation]]:
        assert self.inputs is not None
        await self.advance(RunStatus.INGESTING, "ingesting the case evidence")
        await self.handle.stage(Stage.INGEST)
        checkout = None
        if self.inputs.source is not None:
            checkout = await materialize_source(self.ctx, self.inputs.source)
        observations: list[Observation] = await self.ctx.activity(
            self.run_id,
            f"ingest:observations:{self.inputs.evidence_key()}",
            self._extract_observations,
            result_type=list[Observation],
        )
        await self.handle.checkpoint()
        return checkout, observations

    async def _extract_observations(self) -> list[Observation]:
        """Observations of validated case artifacts not analysed before (sanitized by bugclone_media)."""
        from bugclone_media import extract_observations

        assert self.inputs is not None
        async with self.ctx.database.session() as session:
            known = {
                row.source_artifact_id
                for row in await analysis_service.observations_for(session, self.inputs.case_id)
                if row.source_artifact_id
            }
            refs = {}
            for art in self.inputs.artifacts:
                if art.status in USABLE_ARTIFACT_STATUSES and art.artifact_id not in known:
                    row = await session.get(Artifact, art.artifact_id)
                    if row is not None:
                        refs[art.artifact_id] = to_ref(row)
        out: list[Observation] = []
        tmp_root = self.ctx.home / "tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        for art in self.inputs.artifacts:
            ref = refs.get(art.artifact_id)
            if ref is None:
                continue
            path = tmp_root / f"evidence-{new_id()}"
            try:
                await self.ctx.artifacts.copy_to_path(ref, path)
                found = await asyncio.to_thread(
                    extract_observations,
                    case_id=self.inputs.case_id,
                    artifact_id=art.artifact_id,
                    role=art.role,
                    path=path,
                    media_type=art.media_type,
                    limits=self.inputs.policy.uploads,
                )
                out.extend(found)
            except Exception as exc:  # one unreadable artifact must not stop the run
                self.limitations.append(f"evidence {art.artifact_id} could not be analysed ({type(exc).__name__})")
            finally:
                path.unlink(missing_ok=True)
        return out

    # ------------------------------------------------------------------ plan + approve
    async def plan(self, checkout: SnapshotCheckout | None, observations: list[Observation]) -> PlanContext:
        assert self.inputs is not None and self.principal_id is not None
        inputs = self.inputs
        await self.advance(RunStatus.PLANNING, "planning the reproduction")
        await self.handle.stage(Stage.PLAN)
        if checkout is None or inputs.source is None:
            raise ValidationFailedError(
                "the case has no source snapshot to build the application from",
                details={"remediation": "register a source for the case and start a new run"},
            )
        app = await inspect_app(
            checkout.app_dir,
            source_id=inputs.source.id,
            commit=inputs.source.commit_sha,
            snapshot_sha256=inputs.source.snapshot_sha256,
            adapter_id=inputs.source.adapter_id,
            profile=inputs.run.profile,
        )
        app_hash = content_hash(app)
        if inputs.plan_record_id:
            plan = await self._load_plan_record(inputs.plan_record_id)
        else:

            async def analyze() -> AnalysisOutcome:
                return await self._analyze(app, checkout, observations)

            outcome: AnalysisOutcome = await self.ctx.activity(
                self.run_id, f"plan:analyze:{inputs.evidence_key()}", analyze, result_type=AnalysisOutcome
            )
            if outcome.plan is None:
                blocking = [m for m in outcome.result.missing_inputs if m.blocking]
                if outcome.result.verdict_hint == "NEEDS_INPUT" or blocking:
                    questions = "; ".join(m.question for m in blocking[:5]) or "more evidence is needed"
                    raise WaitForInput(f"input needed: {questions}")
                raise FinishRun(
                    RunStatus.COMPLETED,
                    reason="analysis produced hypotheses but no executable oracle plan",
                    verdict=Verdict.HYPOTHESIS_ONLY,
                )
            plan = outcome.plan
        plan = ensure_plan_matches_app(plan, app_hash)
        await self.handle.checkpoint()
        launch = await launch_plan_gate(self.ctx, case_id=inputs.case_id, plan=plan, requested_by=self.principal_id)
        reference_artifact = await self._reference_gate()
        manifest_ref = await asyncio.to_thread(load_manifest_reference, checkout.app_dir)
        return PlanContext(
            checkout=checkout,
            app=app,
            app_hash=app_hash,
            plan=plan,
            oracle=compile_oracle(plan.oracle),
            launch=launch,
            manifest_ref=manifest_ref,
            reference_artifact=reference_artifact,
        )

    async def _load_plan_record(self, record_id: str) -> TestPlan:
        from bugclone_api.db.models import Case

        assert self.inputs is not None
        async with self.ctx.database.session() as session:
            case = await session.get(Case, self.inputs.case_id)
            if case is None:
                raise NotFoundError("case not found")
            record = await analysis_service.get_plan(session, case, record_id)
            return TestPlan.model_validate(record.plan)

    async def _analyze(
        self, app: AppSpec, checkout: SnapshotCheckout, observations: list[Observation]
    ) -> AnalysisOutcome:
        from bugclone_orchestrator.analysis_run import run_analysis
        from bugclone_orchestrator.intake import VISUAL_ROLES, VisualEvidence, visual_observations
        from bugclone_orchestrator.llm_roles import case_material, find_canaries

        assert self.inputs is not None and self.principal_id is not None
        inputs = self.inputs
        case = inputs.case_spec()
        async with self.ctx.database.session() as session:
            rows = await analysis_service.observations_for(session, inputs.case_id)
            stored = [analysis_service.observation_out(row) for row in rows]
            visual_evidence = []
            for art in inputs.artifacts:
                if art.status in USABLE_ARTIFACT_STATUSES and art.role in VISUAL_ROLES:
                    row = await session.get(Artifact, art.artifact_id)
                    if row is not None:
                        visual_evidence.append(VisualEvidence(art.artifact_id, art.role, art.media_type, to_ref(row)))
        stored_ids = {o.id for o in stored}
        fresh = [o for o in observations if o.id not in stored_ids]
        visual, visual_warnings = await visual_observations(
            self.ctx,
            case_id=inputs.case_id,
            evidence=visual_evidence,
            stored=stored,
            limits=inputs.policy.uploads,
            texts=[p.text for p in (case.observed, case.expected) if p is not None],
            canaries=find_canaries(case_material(case, [*stored, *fresh])),
        )
        openapi = await asyncio.to_thread(load_openapi, checkout.app_dir, app.openapi_path)
        result, plan = await run_analysis(
            self.ctx,
            case=case,
            policy=inputs.policy,
            stored=stored,
            fresh=fresh,
            visual=visual,
            visual_warnings=visual_warnings,
            app_spec=app,
            openapi=openapi,
            source_dir=checkout.app_dir,
            commit=inputs.source.commit_sha if inputs.source else None,
            lease_id=f"analysis-{self.run_id}",
            run_id=self.run_id,
        )
        async with self.ctx.database.transaction() as session:
            existing = (await session.execute(select(Analysis).where(Analysis.run_id == self.run_id))).scalars().first()
            if existing is None:
                existing = Analysis(
                    id=new_id(),
                    case_id=inputs.case_id,
                    run_id=self.run_id,
                    status=analysis_service.RUNNING,
                    requested_by=self.principal_id,
                    missing_inputs=[],
                    code_refs=[],
                    warnings=[],
                )
                session.add(existing)
                await session.flush()
            await analysis_service.record_result(session, analysis_id=existing.id, result=result, run_id=self.run_id)
        return AnalysisOutcome(result=result, plan=plan)

    async def _reference_gate(self) -> tuple[str, str] | None:
        """``approved_reference_reduction`` needs USE_REFERENCE_DATA for the exact artifact (FR-28)."""
        assert self.inputs is not None and self.principal_id is not None
        artifact_id = self.inputs.reference_dataset_artifact_id
        if self.inputs.run.data_mode != DataMode.APPROVED_REFERENCE_REDUCTION or not artifact_id:
            return None
        async with self.ctx.database.session() as session:
            artifact = await session.get(Artifact, artifact_id)
            if artifact is None or artifact.project_id != self.inputs.project_id:
                raise NotFoundError("reference dataset artifact not found")
            if artifact.status not in USABLE_ARTIFACT_STATUSES:
                raise ValidationFailedError(
                    "the reference dataset has not passed validation yet", details={"artifact_id": artifact_id}
                )
            sha = artifact.sha256
        scope = reference_data_scope(
            project_id=self.inputs.project_id, case_id=self.inputs.case_id, artifact_id=artifact_id, artifact_sha256=sha
        )
        await scoped_gate(
            self.ctx, scope=scope, requested_by=self.principal_id, reason="use the reference dataset in the sandbox"
        )
        return artifact_id, sha

    # ------------------------------------------------------------------ provision
    async def provision(self, pc: PlanContext) -> RuntimeRef:
        assert self.inputs is not None and self.principal_id is not None
        inputs = self.inputs
        await self.advance(RunStatus.PROVISIONING, "provisioning the sandbox")
        await self.handle.stage(Stage.PROVISION)
        scope = egress_scope(
            project_id=inputs.project_id,
            case_id=inputs.case_id,
            app_spec_hash=pc.app_hash,
            services=[s.name for s in pc.app.services if s.build_context_ref],
        )
        granted: set[ApprovalType] = set()
        if scope.materials and (
            await is_approved(self.ctx, scope) is not None
            or await approved_build_egress(
                self.ctx, project_id=inputs.project_id, app_spec_hash=pc.app_hash, services=list(scope.materials)
            )
            is not None
        ):
            granted.add(ApprovalType.ENABLE_DEPENDENCY_EGRESS)
        manifest = compile_manifest(
            self.ctx,
            app=pc.app,
            project_id=inputs.project_id,
            run_id=self.run_id,
            policy=inputs.policy,
            granted=granted,
            fault_proxies=pc.oracle.spec.fault_proxies,
        )
        self.launch_manifest = manifest
        if self.sandboxes is None:
            self.sandboxes = SandboxManager(self.ctx, self.run_id, self.ctx.runner())
        try:
            ref = await provision(
                self.ctx,
                self.sandboxes,
                manifest=manifest,
                approval_id=pc.launch.approval_id,
                scope_hash=pc.launch.scope_hash,
                app_dir=pc.checkout.app_dir,
            )
        except BuildNeedsEgress:
            await scoped_gate(
                self.ctx,
                scope=scope,
                requested_by=self.principal_id,
                reason="the image build needs to download dependencies (build step only)",
            )
            raise RetryLater("dependency egress was approved meanwhile; provisioning again") from None
        await self.handle.checkpoint()
        return ref

    # ------------------------------------------------------------------ baseline
    async def baseline(self, pc: PlanContext, ref: RuntimeRef) -> tuple[DataState, Evaluator]:
        assert self.inputs is not None and self.sandboxes is not None
        inputs = self.inputs
        await self.advance(RunStatus.BASELINE, "running the baseline")
        await self.handle.stage(Stage.BASELINE)
        runner = self.sandboxes.runner
        # FP-06: a composite dataset is restored behind the load barrier before every evaluation; the
        # single-store dataset path (introspection, synthesis, reduction) does not apply to it.
        composite = await asyncio.to_thread(load_composite, pc.app, pc.checkout.app_dir)
        db_service = pc.app.database_service if is_postgres(pc.app) and composite is None else None
        schema_sql = schema_sql_of(pc.app, pc.checkout.app_dir, pc.manifest_ref.schema_sql) if db_service else None
        schema: DatasetSchema | None = None
        if db_service and schema_sql:

            async def introspect() -> DatasetSchema:
                return await introspect_schema(runner, ref.runtime_id, db_service=db_service, schema_sql=schema_sql)

            schema = await self.ctx.activity(self.run_id, "baseline:introspect", introspect, result_type=DatasetSchema)
            schema = without_token_table(schema, token_table_of(pc.app))
        elif composite is not None:
            self.limitations.append(COMPOSITE_LIMITATION)
        elif pc.app.database_service:
            self.limitations.append("the database is not PostgreSQL or has no schema SQL: datasets are not managed")
        strategy = pc.plan.fixture_strategy
        predicates = [ScopedPredicate.model_validate(p) for p in strategy.predicates] or list(pc.manifest_ref.trigger)
        if strategy.predicates and not witness_ids(predicates)[0] and pc.manifest_ref.trigger:
            # Rule-only predicates (a discovered invariant) cannot be negated into a negative control:
            # the manifest's approved reference trigger supplies the witnesses that must not hold.
            known = {p.id for p in predicates}
            extra = [p for p in pc.manifest_ref.trigger if p.id not in known]
            witnesses = set(witness_ids(extra)[0])
            predicates.extend(p for p in extra if p.id in witnesses)
            if witnesses:
                self.limitations.append("negative-control witnesses come from the manifest's reference trigger")
        targets = [TableTarget.model_validate(t) for t in strategy.targets]
        sens = sensitive_columns(schema, strategy.sensitive_columns) if schema else []
        if pc.manifest_ref.schema is not None:
            for t in pc.manifest_ref.schema.tables:
                for c in t.columns:
                    if c.sensitive and f"{t.name}.{c.name}" not in sens:
                        sens.append(f"{t.name}.{c.name}")
        if schema is not None:
            sens = without_token_columns(sens, token_table_of(pc.app), schema.engine)
        seed = pc.manifest_ref.seed if pc.manifest_ref.seed is not None else stable_seed(inputs.case_id, "seed")
        data = DataState(
            schema=schema,
            schema_sql=schema_sql if schema else None,
            db_service=db_service if schema else None,
            seed=seed,
            predicates=predicates,
            targets=targets,
            sensitive_cols=sens,
            forbidden=[],
        )
        data.report = DatasetReport(data_mode=inputs.run.data_mode, seed=seed)
        auth = await asyncio.to_thread(auth_declaration, pc.checkout.app_dir, pc.app)
        evaluator = make_evaluator(
            self.ctx,
            run_id=self.run_id,
            runner=runner,
            ref=ref,
            oracle=pc.oracle,
            schema_sql=data.schema_sql,
            dataset_schema=schema,
            db_service=data.db_service,
            checkpoint=self.checkpoint,
            auth=auth,
            restore_state=(
                CompositeRestorer(composite, runner, ref.runtime_id, on_report=self._composite_barrier)
                if composite is not None
                else None
            ),
        )
        await self._load_reference(pc, data)
        if schema is not None:
            spec = await self.record(
                lambda s: runs.record_dataset_spec(
                    s,
                    self.run_id,
                    schema_hash=schema.schema_hash(),
                    seed=seed,
                    generation_mode=inputs.run.data_mode,
                    generator_version=f"bugclone-orchestrator/{data.reference_origin}",
                )
            )
            data.dataset_spec_id = spec.id
        if data.reference is not None:
            # Approved real data is evaluated locally first: synthesis replaces it only when it
            # reproduced (Master §7.5, approved_reference_reduction).
            await self._evaluate_reference(data, evaluator, origin="reference")
        elif schema is None:
            rec = await evaluator.evaluate(
                key="eval:baseline:app-state", fixture=None, candidate_hash="app-state", reference=self.lab_reference
            )
            if rec.classification == "infra":
                raise RetryLater("the baseline evaluation hit repeated infrastructure failures")
            self._absorb_baseline(data, rec)
        await self.handle.checkpoint()
        return data, evaluator

    async def _composite_barrier(self, report: CompositeBarrierReport) -> None:
        """Keep every barrier report with the run: a run event now, the run report at the end (FP-06)."""
        summary = barrier_summary(report)
        self.report_extra.setdefault("composite_barriers", []).append(summary)
        await self.handle.event(RunEventType.STAGE_PROGRESS, {"composite_barrier": summary})

    async def checkpoint(self) -> None:
        await self.handle.checkpoint()
        if self.sandboxes is not None and self.sandboxes.held:
            await self.sandboxes.renew_all()

    async def _load_reference(self, pc: PlanContext, data: DataState) -> None:
        if data.schema is None:
            return
        if pc.reference_artifact is not None:
            artifact_id, _sha = pc.reference_artifact
            async with self.ctx.database.session() as session:
                row = await session.get(Artifact, artifact_id)
                if row is None:
                    raise NotFoundError("reference dataset artifact not found")
                ref = to_ref(row)
            raw = await self.ctx.artifacts.read_bytes(ref)
            try:
                fixture = Fixture.model_validate_json(raw)
            except ValueError as exc:
                raise ValidationFailedError(
                    "the reference dataset is not a bugclone.fixture.v1 document",
                    details={"artifact_id": artifact_id},
                ) from exc
            data.reference = restrict_to_schema(fixture, data.schema)
            data.reference_origin = "artifact"
            data.reference_real = True
            data.forbidden = sensitive_values(data.schema, data.reference, data.sensitive_cols)
        elif pc.manifest_ref.fixture is not None:
            data.reference = restrict_to_schema(pc.manifest_ref.fixture, data.schema)
            data.reference_origin = "manifest"
        if data.reference is not None:
            data.reference_hash, size = fixture_digest(data.reference)
            data.report = data.report.model_copy(
                update={"baseline_rows": data.reference.row_count(), "baseline_bytes": size}
            )

    def _absorb_baseline(self, data: DataState, rec: EvaluationRecord) -> None:
        if rec.result is None:
            return
        data.attempts.append(rec.result)
        if data.baseline is None:
            data.baseline = rec.result
        if rec.classification == "matched" and data.signature is None:
            data.signature = self.lab_reference or reference_from_result(
                rec.result, run_id=self.run_id, provenance="baseline"
            )
        elif self.lab_reference is not None and rec.result.outcome == OracleOutcome.DIFFERENT_FAILURE:
            note = "the baseline failed differently from the failure recorded by discovery"
            if note not in self.limitations:
                self.limitations.append(note)

    async def _evaluate_reference(self, data: DataState, evaluator: Evaluator, *, origin: str) -> None:
        assert data.reference is not None and data.reference_hash is not None
        await self._reserve_candidate(f"eval:baseline:{data.reference_hash}")
        rec = await evaluator.evaluate(
            key=f"eval:baseline:{data.reference_hash}",
            fixture=data.reference,
            candidate_hash=data.reference_hash,
            reference=self.lab_reference,
        )
        if rec.classification == "infra":
            raise RetryLater("the baseline evaluation hit repeated infrastructure failures")
        _, size = fixture_digest(data.reference)
        await self._record_candidate(data, data.reference_hash, data.reference.row_count(), size, "reference", rec)
        if rec.classification == "invalid":
            self.limitations.append(f"the reference fixture did not load ({rec.load_error})")
        self._absorb_baseline(data, rec)
        if data.signature is not None:
            sig = data.signature
            await self.record(lambda s: runs.record_reference_signature(s, self.run_id, sig))

    async def _record_candidate(
        self,
        data: DataState,
        candidate_hash: str,
        rows: int,
        size: int,
        origin: str,
        rec: EvaluationRecord | None,
        *,
        parent: str | None = None,
        constraint_state: str = "ok",
        cache_hit: bool = False,
    ) -> None:
        metrics = CandidateMetrics(
            candidate_hash=candidate_hash,
            parent_hash=parent,
            origin=origin,
            row_count=rows,
            bytes=size,
            constraint_state=constraint_state,
            oracle_outcome=rec.outcome if rec is not None else None,
            accepted=rec is not None and rec.classification == "matched",
            cache_hit=cache_hit,
        )
        data.candidates.append(metrics)
        self.ctx.metrics.candidate(size)
        if data.dataset_spec_id is None:
            return
        spec_id = data.dataset_spec_id
        await self.record(lambda s: runs.record_candidate(s, self.run_id, metrics, dataset_spec_id=spec_id))

    # ------------------------------------------------------------------ synthesize
    async def synthesize(self, pc: PlanContext, data: DataState, evaluator: Evaluator) -> None:
        """Synthetic candidates (Master §7.3, §7.5, FR-30/FR-34).

        Runs when there is no reference dataset (rows from the schema and the trigger) and when a
        reference reproduced (the manifest's reference, or approved real data evaluated locally):
        a synthetic-only result must not be verified on reference rows when synthesized rows
        reproduce. Never after a reference that did not reproduce. With a reference signature
        recorded only targeted candidates are tried (a mutation copies reference rows, so it is no
        synthetic-only result: later attempts use the next seed), and a synthesis failure falls
        back to that reference, reported.
        """
        if data.schema is None:
            return
        await self.advance(RunStatus.SEARCHING, "synthesizing candidate datasets")
        await self.handle.stage(Stage.SYNTHESIZE)
        engine = await self.engine()
        targets = list(data.targets)
        if not data.predicates and not targets:
            targets = [TableTarget(table=t, min_rows=1) for t in pc.plan.fixture_strategy.root_tables]
        # Witnesses that count child rows ask for that many rows (the solver keeps one child).
        for counted in count_targets(data.predicates):
            current = next((t for t in targets if t.table == counted.table), None)
            if current is None:
                targets.append(counted)
            elif current.min_rows < counted.min_rows:
                targets[targets.index(current)] = counted
        fallback = data.signature is not None and data.reference is not None
        if engine is not None and (data.predicates or targets):
            limit = max(1, self.ctx.config.max_synthesis_candidates)
            tried: set[str] = set()
            for index in range(limit):
                # With a manifest signature already recorded or approved real reference data, later
                # attempts are targeted ones with the next seed (the solver can miss a satisfiable
                # trigger at one seed): a mutation copies reference rows, so it is no synthetic-only
                # result, and real rows are reduced locally only when synthesis fails (Master §7.3).
                targeted_only = fallback or data.reference_real
                strategy = "targeted" if index == 0 or data.reference is None or targeted_only else "mutation"
                request = {
                    "schema": data.schema,
                    "predicates": data.predicates,
                    "targets": targets,
                    "seed": data.seed + index,
                    "strategy": strategy,
                    "base_fixture": data.reference if strategy == "mutation" else None,
                    "mutation_index": index,
                    "sensitive_columns": data.sensitive_cols,
                    "forbidden_values": data.forbidden,
                    "max_rows": MAX_SYNTH_ROWS,
                }
                try:
                    generated = await engine.generate(CandidateGenerateInput.model_validate(request))
                    if strategy == "targeted" and not (generated.violations or generated.unsatisfied):
                        generated = await self._pin_to_oracle_rows(engine, pc, data, generated, request)
                except BugCloneError as exc:
                    if not fallback:
                        raise
                    self.limitations.append(f"synthesis could not run ({exc.code.value}): {exc.message}")
                    break
                origin = "synthetic" if strategy == "targeted" else "mutation"
                if generated.violations or generated.unsatisfied:
                    await self._record_candidate(
                        data,
                        generated.candidate_hash,
                        generated.row_count,
                        generated.bytes,
                        origin,
                        None,
                        constraint_state="violations",
                    )
                    continue
                if generated.candidate_hash in tried:
                    # The generator returned rows already tried at an earlier seed: evaluating them
                    # again adds no evidence, and a flaky oracle would record a second outcome.
                    continue
                tried.add(generated.candidate_hash)
                synth_key = f"eval:synth:{index}:{generated.candidate_hash}"
                try:
                    await self._reserve_candidate(synth_key)
                except BudgetExhaustedError:
                    if data.signature is None:
                        raise
                    self.limitations.append("candidate budget exhausted during synthesis")
                    break
                rec = await evaluator.evaluate(
                    key=synth_key,
                    fixture=generated.fixture,
                    candidate_hash=generated.candidate_hash,
                    reference=self.lab_reference,
                )
                await self._record_candidate(
                    data, generated.candidate_hash, generated.row_count, generated.bytes, origin, rec
                )
                await self.handle.progress(Stage.SYNTHESIZE, index + 1, limit, "synthesizing candidates")
                if rec.classification == "matched" and await self._violated_before_action(
                    pc, evaluator, generated.fixture, generated.candidate_hash
                ):
                    note = "a synthesized dataset already violated the oracle's checks before the triggering action"
                    if note not in self.limitations:
                        self.limitations.append(f"{note}; it was rejected")
                    continue
                if rec.classification == "matched":
                    self._absorb_baseline(data, rec)
                    data.reference = generated.fixture
                    data.reference_hash = generated.candidate_hash
                    if origin == "synthetic":
                        data.reference_origin = "synthetic"
                        data.reference_real = False
                    else:
                        # A mutation keeps the rows of its base: it is not synthetic-only, and rows of
                        # approved real data stay real (the export gate keeps checking them).
                        data.reference_origin = f"mutation-of-{data.reference_origin}"
                        self.limitations.append("reproduced on a mutation of the reference dataset, not synthetic-only")
                    update: dict[str, Any] = {
                        "synthetic": origin == "synthetic",
                        "generator_version": generated.provenance.generator_version,
                        "seed": generated.provenance.seed,
                    }
                    if data.report.baseline_rows is None:
                        # No reference dataset: the synthesized fixture is the baseline. With one,
                        # the baseline stays the reference size (FR-35: retained vs reference rows).
                        update |= {"baseline_rows": generated.row_count, "baseline_bytes": generated.bytes}
                    data.report = data.report.model_copy(update=update)
                    sig = data.signature
                    if sig is not None:
                        await self.record(lambda s, ref=sig: runs.record_reference_signature(s, self.run_id, ref))
                    return
        if fallback:
            kind = "approved reference" if data.reference_real else "manifest reference"
            note = f"synthesis did not reproduce; reproduced on the {kind} dataset (not synthetic-only)"
            if engine is None or not (data.predicates or targets):
                note = f"synthesis was not attempted; reproduced on the {kind} dataset (not synthetic-only)"
            if not any(n.startswith("synthesis could not run") for n in self.limitations):
                self.limitations.append(note)

    async def _violated_before_action(
        self, pc: PlanContext, evaluator: Evaluator, fixture: Fixture, digest: str
    ) -> bool:
        """Whether a synthesized dataset fails the oracle without its triggering actions.

        Generated rows can describe a state the application never reaches (shipped already above
        ordered): the oracle then "reproduces" whatever the code does, and a fixed revision fails
        too. The same setup without the ``actions`` phase (the sequence negative control) must not
        fail definitively; an oracle without actions (a property of the data) is not checked.
        """
        variant = pre_action_oracle(pc.oracle.spec)
        if variant is None:
            return False
        compiled = compile_oracle(variant)
        rec = await evaluator.with_oracle(compiled.spec, compiled.executable).evaluate(
            key=f"eval:synth:pre-action:{digest}",
            fixture=fixture,
            candidate_hash=digest,
            reference=None,
            negative=True,
        )
        outcome = rec.result.outcome if rec.result is not None else None
        return outcome in (OracleOutcome.MATCHED_FAILURE, OracleOutcome.DIFFERENT_FAILURE)

    async def _pin_to_oracle_rows(
        self,
        engine: Any,
        pc: PlanContext,
        data: DataState,
        generated: CandidateGenerateResult,
        request: dict[str, Any],
    ) -> CandidateGenerateResult:
        """Re-key synthesized rows to the rows the oracle exercises.

        The generator invents its own keys (order 1) while the oracle names its rows (``order_id:
        1042``), so a generated trigger is never exercised. Every table whose single-column key an
        oracle variable names and that has exactly one generated row gets that key, with its
        references; a witness predicate scoped to such a table is also pinned to that row. The
        engine then re-checks every predicate on the re-keyed fixture. Any doubt keeps the generated
        candidate unchanged.
        """
        assert data.schema is not None
        variables = pc.oracle.spec.variables or {}
        fixture = generated.fixture
        pinned: dict[str, tuple[str, Any]] = {}
        for table in data.schema.tables:
            value = named_key_value(data.schema, table.name, variables)
            rows = fixture.tables.get(table.name, [])
            if value is None or len(rows) != 1:
                continue
            pk = table.primary_key[0]
            current = rows[0].get(pk)
            if str(current) != str(value):
                rekeyed = rekey_row(data.schema, fixture, table.name, current, value)
                if rekeyed is None:
                    continue
                fixture = rekeyed
            pinned[table.name] = (pk, value)
        if fixture is generated.fixture:
            return generated
        pins = [
            pin_witness(p, *pinned[p.scope_table])
            for p in data.predicates
            if p.quantifier == "exists" and not p.negate and p.scope_table in pinned
        ]
        check = await engine.generate(
            CandidateGenerateInput.model_validate(
                {**request, "predicates": [*data.predicates, *pins], "base_fixture": fixture, "strategy": "targeted"}
            )
        )
        if check.violations or check.unsatisfied:
            return generated
        return check

    # ------------------------------------------------------------------ reduce
    async def reduce(self, pc: PlanContext, data: DataState, evaluator: Evaluator) -> None:
        assert data.reference is not None or data.schema is None
        await self.advance(RunStatus.SEARCHING, "reducing the dataset")
        await self.handle.stage(Stage.REDUCE)
        if data.schema is None or data.reference is None or data.reference_hash is None:
            data.minimal, data.minimal_hash = data.reference, data.reference_hash or "app-state"
            data.report = data.report.model_copy(update={"status": "unsupported"})
            return
        engine = await self.engine()
        if engine is None:
            data.minimal, data.minimal_hash = data.reference, data.reference_hash
            _, size = fixture_digest(data.reference)
            data.report = data.report.model_copy(
                update={
                    "status": "unsupported",
                    "final_rows": data.reference.row_count(),
                    "final_bytes": size,
                    "limitations": [*data.report.limitations, "reduction skipped: dataset engine unavailable"],
                }
            )
            return
        schema = data.schema
        spec = pc.oracle.spec
        root_tables = pc.plan.fixture_strategy.root_tables
        # The synthetic accounts the evaluator mints tokens for are roots too: a candidate without them
        # cannot be loaded as a test state (the token issue refuses it).
        accounts = token_accounts(getattr(getattr(evaluator, "target", None), "auth", None))
        roots: list[RowRef] = reduction_roots(schema, data.reference, root_tables, spec.variables, accounts)
        start, start_hash = data.reference, data.reference_hash
        cache: dict[str, str] = {data.reference_hash: "matched"}
        if roots:
            closure = await engine.closure(schema, data.reference, roots, child_foreign_keys(schema, root_tables))
            closure_hash, closure_size = fixture_digest(closure.fixture)
            if closure.row_count < data.reference.row_count() and closure_hash not in cache:
                rec = await self._evaluate_candidate(
                    data, evaluator, key=f"eval:closure:{closure_hash}", fixture=closure.fixture, digest=closure_hash
                )
                if rec is not None:
                    cache[closure_hash] = rec.classification
                    await self._record_candidate(
                        data, closure_hash, closure.row_count, closure_size, "reduction", rec, parent=start_hash
                    )
                    if rec.classification == "matched":
                        start, start_hash = closure.fixture, closure_hash
        snapshot = await self.record(lambda s: runs.usage_snapshot(s, self.run_id))
        used, limit = snapshot.get(runs.USAGE_CANDIDATES, (0.0, None))
        remaining = MAX_REDUCE_EVALUATIONS if limit is None else max(1, int(limit - used))
        state: dict[str, Any] | None = None
        last: ReduceLastResult | None = None
        step = 0
        infra_streak = 0
        budget_hit = False
        accepted = 0
        evaluated = 0
        result = None
        while True:
            result = await engine.reduce_next(
                ReduceNextInput.model_validate(
                    {
                        "schema": schema,
                        "reference_fixture": start,
                        "roots": roots,
                        "state": state,
                        "last_result": last,
                        "seed": data.seed,
                        "max_evaluations": min(remaining, MAX_REDUCE_EVALUATIONS),
                    }
                )
            )
            state = result.state
            candidate = result.candidate
            if result.done or candidate is None:
                break
            step += 1
            verdict = cache.get(candidate.candidate_hash)
            if verdict is None:
                rec = await self._evaluate_candidate(
                    data,
                    evaluator,
                    key=f"eval:reduce:{step}:{candidate.candidate_hash}",
                    fixture=candidate.fixture,
                    digest=candidate.candidate_hash,
                )
                if rec is None:
                    budget_hit = True
                    break
                verdict = rec.classification
                cache[candidate.candidate_hash] = verdict
                evaluated += 1
                accepted += verdict == "matched"
                await self._record_candidate(
                    data,
                    candidate.candidate_hash,
                    candidate.row_count,
                    candidate.bytes,
                    "reduction",
                    rec,
                    parent=start_hash,
                )
                infra_streak = infra_streak + 1 if verdict == "infra" else 0
                if infra_streak >= self.ctx.config.max_consecutive_infra:
                    raise RetryLater("consecutive infrastructure failures while reducing")
            if verdict == "infra":
                # The evaluator already retried it (infra_retries); the reducer would propose the same
                # candidate again forever. It is reported unresolvable: its rows are kept, never removed
                # on an infrastructure outcome (and never judged a reproduction).
                note = "reduction candidates that stayed an infrastructure outcome after retries were kept, not removed"
                if note not in self.limitations:
                    self.limitations.append(note)
                verdict = "invalid"
            last = ReduceLastResult(candidate_hash=candidate.candidate_hash, outcome=verdict)
            if step % 5 == 0:
                await self.handle.progress(
                    Stage.REDUCE, result.coverage.tested_removals, result.coverage.total_removals, "reducing"
                )
        assert result is not None
        best = result.best
        data.minimal = best.fixture
        data.minimal_hash = best.candidate_hash
        status = "budget_exhausted" if budget_hit or result.status == "budget_exhausted" else result.status
        if status == "searching":
            status = "best_found"
        baseline_rows = data.report.baseline_rows or data.reference.row_count()
        data.report = data.report.model_copy(
            update={
                "final_rows": best.row_count,
                "final_bytes": best.bytes,
                "iterations": step,
                "cache_hits": result.cache_hits,
                "coverage": MinimizationCoverage(
                    tested_removals=result.coverage.tested_removals,
                    total_removals=result.coverage.total_removals,
                    one_minimal=status == "one_minimal",
                ),
                "status": status,
                "reduction_ratio": round(best.row_count / baseline_rows, 6) if baseline_rows else None,
            }
        )
        self.ctx.metrics.reduction(
            rows_before=baseline_rows, rows_after=best.row_count, accepted=accepted, evaluated=evaluated
        )
        await self.handle.checkpoint()

    async def _evaluate_candidate(
        self, data: DataState, evaluator: Evaluator, *, key: str, fixture: Fixture, digest: str
    ) -> EvaluationRecord | None:
        try:
            await self._reserve_candidate(key)
        except BudgetExhaustedError:
            self.limitations.append("candidate budget exhausted during reduction; the best result so far is kept")
            return None
        return await evaluator.evaluate(key=key, fixture=fixture, candidate_hash=digest, reference=data.signature)

    async def _reserve_candidate(self, key: str) -> None:
        """Charge one candidate evaluation to the run budget, once per evaluation key (a resumed
        workflow does not charge again for evaluations it already paid for)."""

        async def reserve() -> bool:
            await self.handle.reserve(runs.USAGE_CANDIDATES)
            return True

        await self.ctx.activity(self.run_id, f"budget:{key}"[:300], reserve, activity_type="budget")

    # ------------------------------------------------------------------ verify
    async def verify(
        self, pc: PlanContext, data: DataState, evaluator: Evaluator
    ) -> tuple[VerificationSummary, OracleResult | None]:
        await self.advance(RunStatus.VERIFYING, "verifying the minimal reproduction")
        await self.handle.stage(Stage.VERIFY)
        spec = pc.oracle.spec
        required = max(spec.repetitions, 3)
        digest = data.minimal_hash or "app-state"
        results: list[OracleResult] = []
        for index in range(1, required + 1):
            rec = await evaluator.evaluate(
                key=f"eval:verify:{index}:{digest}",
                fixture=data.minimal,
                candidate_hash=digest,
                reference=data.signature,
                run_index=index,
            )
            if rec.result is None:
                raise RetryLater(f"the minimal fixture did not load during verification ({rec.load_error})")
            results.append(rec.result)
            await self.handle.progress(Stage.VERIFY, index, required + 1, "independent replays")
        negative, neg_sql_fixture = await self._negative_control(pc, data, evaluator, run_index=required + 1)
        await self.handle.progress(Stage.VERIFY, required + 1, required + 1, "negative control")
        summary = aggregate_verification(
            results,
            negative,
            required=required,
            has_reference=data.signature is not None,
            symptom_only=spec.symptom_only,
        )
        self.negative_fixture = neg_sql_fixture
        self.replays = results
        return summary, negative

    async def record_fault_events(self, pc: PlanContext, ref: RuntimeRef, evaluator: Evaluator) -> None:
        """FP-14: the decisions of the oracle's fault proxies become evidence of the run.

        Each proxy's ``bugclone.fault-events.v1`` log is stored as an artifact and summarized in the run report
        (``fault_proxies``: profile fingerprint, decision counts and the proxy attempt of every verification
        replay and negative control); packaging adds the logs to the capsule. The profiles themselves travel
        in the capsule's oracle and launch template, so a replay places the same proxies again."""
        proxies = pc.oracle.spec.fault_proxies
        if not proxies:
            return
        assert self.inputs is not None and self.sandboxes is not None
        runner = self.sandboxes.runner
        project_id = self.inputs.project_id
        attempts = {
            key: number
            for key, number in sorted(evaluator.fault_attempts.items(), key=lambda kv: kv[1])
            if key.startswith(("eval:verify:", "eval:negative"))
        }

        async def store() -> list[dict[str, Any]]:
            logs = await runner.fault_event_logs(ref.runtime_id)
            section: list[dict[str, Any]] = []
            for profile in proxies:
                raw = logs.get(profile.target_service)
                if raw is None:
                    raise BackendUnavailableError(
                        "the fault proxy log is not available", details={"service": profile.target_service}
                    )
                log_doc = FaultEventLog.model_validate(raw if isinstance(raw, dict) else raw.model_dump(mode="json"))
                content = json.dumps(log_doc.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
                artifact_id = await self._store_fault_log(project_id, profile.target_service, content.encode())
                actions: dict[str, int] = {}
                for event in log_doc.events:
                    actions[event.action] = actions.get(event.action, 0) + 1
                section.append(
                    {
                        "target_service": profile.target_service,
                        "profile_fingerprint": profile.fingerprint(),
                        "log_profile_fingerprint": log_doc.profile_fingerprint,
                        "direction": profile.direction,
                        "protocol": profile.protocol,
                        "seed": profile.seed,
                        "scenarios": [s.kind for s in profile.scenarios],
                        "event_count": len(log_doc.events),
                        "dropped": log_doc.dropped,
                        "actions": dict(sorted(actions.items())),
                        "evaluation_attempts": attempts,
                        "total_attempts": len(evaluator.fault_attempts),
                        "artifact_id": artifact_id,
                    }
                )
            return section

        section = await self.ctx.activity(self.run_id, "faults:events", store)
        self.report_extra["fault_proxies"] = section
        for entry in section:
            self.fault_event_files[f"fault-events-{entry['target_service']}.json"] = await self._artifact_bytes(
                str(entry["artifact_id"])
            )

    async def _store_fault_log(self, project_id: str, service: str, data: bytes) -> str:
        from bugclone_api.services import artifacts as artifact_service
        from bugclone_domain.enums import ArtifactRole, DataClassification

        async with self.ctx.database.transaction() as session:
            artifact = await artifact_service.store_internal(
                session,
                ports=self.ctx.get_ports(),
                project_id=project_id,
                data=data,
                media_type="application/json",
                classification=DataClassification.PROJECT_SANITIZED,
                role=ArtifactRole.LOG,
                created_by=str(self.principal_id),
                original_name=f"fault-events-{self.run_id}-{service}.json",
            )
            return str(artifact.id)

    async def _artifact_bytes(self, artifact_id: str) -> bytes:
        async with self.ctx.database.session() as session:
            artifact = await session.get(Artifact, artifact_id)
            if artifact is None:
                raise NotFoundError("fault-event log artifact not found")
            ref = to_ref(artifact)
        data: bytes = await self.ctx.artifacts.read_bytes(ref)
        return data

    async def _negative_control(
        self, pc: PlanContext, data: DataState, evaluator: Evaluator, *, run_index: int
    ) -> tuple[OracleResult | None, Fixture | None]:
        spec = pc.oracle.spec
        sequence = sequence_negative_oracle(spec)
        if self.lab_reference is not None and sequence is not None:
            control, fixture = await self._sequence_negative(sequence, data, evaluator, run_index=run_index)
            if not violation_without_trigger(spec, control):
                self._use_sequence_negative(sequence)
                return control, fixture
            # The recorded failure is there without the violating step: it is caused by the data (an API
            # invariant probed on a stored record), so the sequence control cannot refute it. The approved
            # recipe's control applies instead: the same oracle on a dataset in which no trigger holds.
            generated, missing = await self._dataset_negative(pc, data, evaluator, run_index=run_index)
            if generated is not None:
                self.limitations.append(DATA_NEGATIVE_NOTE)
                return generated
            self.limitations.append(f"{missing}; the sequence negative control stands (it did not pass)")
            self._use_sequence_negative(sequence)
            return control, fixture
        # A discovery hand-off replays a recorded action sequence: when no dataset can falsify its
        # trigger (a rule-only or aggregate-arithmetic witness), the sequence without the violating
        # step is the negative control (conservative: a check that needs a removed request never passes).
        handoff = sequence is not None and pc.plan.provenance.planner == "discovery"
        generated, missing = await self._dataset_negative(pc, data, evaluator, run_index=run_index)
        if generated is not None:
            return generated
        if handoff:
            assert sequence is not None
            self.limitations.append(f"{missing}; the discovery hand-off sequence is used instead")
            control, fixture = await self._sequence_negative(sequence, data, evaluator, run_index=run_index)
            self._use_sequence_negative(sequence)
            return control, fixture
        if missing is not None:
            self.limitations.append(missing)
        return None, None

    async def _dataset_negative(
        self, pc: PlanContext, data: DataState, evaluator: Evaluator, *, run_index: int
    ) -> tuple[tuple[OracleResult | None, Fixture] | None, str | None]:
        """The dataset negative control: the plan's known-good fixture artifact, or a near copy of the
        minimal dataset in which no trigger (witness) predicate holds. Returns ``((result, fixture), None)``
        when a control dataset was evaluated, else ``(None, reason)``."""
        spec = pc.oracle.spec
        fixture: Fixture | None = None
        missing: str | None = None
        ref = spec.negative_control.fixture_ref if spec.negative_control else "generated:negative"
        if ref != "generated:negative":
            fixture = await self._fixture_artifact(ref)
        elif data.schema is not None and data.minimal is not None and data.predicates:
            engine = await self.engine()
            if engine is not None:
                generated = await self._generate_negative(engine, data)
                if generated is not None:
                    fixture = generated.fixture
                    if any(c.candidate_hash == generated.candidate_hash for c in data.candidates):
                        # The search already evaluated this dataset (a flaky oracle may even have matched
                        # on it): its record stands, and the control evaluation below still decides.
                        self.limitations.append("the negative-control dataset was already evaluated during the search")
                    else:
                        await self._record_candidate(
                            data,
                            generated.candidate_hash,
                            generated.row_count,
                            generated.bytes,
                            "negative_control",
                            None,
                            parent=data.minimal_hash,
                        )
                else:
                    missing = "no negative-control dataset satisfies the inverted trigger"
            else:
                missing = "negative control not generated: the dataset engine is unavailable"
        else:
            missing = "negative control not generated: no trigger predicates or dataset schema"
        if fixture is None:
            return None, missing
        digest, _ = fixture_digest(fixture)
        rec = await evaluator.evaluate(
            key=f"eval:negative:{digest}",
            fixture=fixture,
            candidate_hash=digest,
            reference=data.signature,
            run_index=run_index,
            negative=True,
        )
        return (rec.result, fixture), None

    def _use_sequence_negative(self, sequence: OracleSpec) -> None:
        self.negative_oracle = compile_oracle(sequence).spec
        self.limitations.append(SEQUENCE_NEGATIVE_NOTE)

    async def _sequence_negative(
        self, variant: OracleSpec, data: DataState, evaluator: Evaluator, *, run_index: int
    ) -> tuple[OracleResult | None, Fixture | None]:
        """``DISCOVERY_VERIFY`` of an action-triggered finding: the discovery failure is caused by the
        recorded requests, not by the dataset, so a dataset without the trigger cannot falsify it.
        The negative control replays the same setup on the same (minimal) dataset without the
        violating step and must PASS; the oracle decides as for every other evaluation."""
        compiled = compile_oracle(variant)
        digest = data.minimal_hash or "app-state"
        rec = await evaluator.with_oracle(compiled.spec, compiled.executable).evaluate(
            key=f"eval:negative:sequence:{digest}",
            fixture=data.minimal,
            candidate_hash=digest,
            reference=data.signature,
            run_index=run_index,
            negative=True,
        )
        return rec.result, data.minimal

    async def _generate_negative(self, engine: Any, data: DataState) -> CandidateGenerateResult | None:
        """Ask the engine for a near copy of the minimal dataset in which no trigger (witness)
        predicate holds while every rule and constraint still does. The engine's own evaluator
        decides; when its solver cannot falsify a witness from the minimal dataset, structural
        variants (minus unreferenced rows) are offered as starting points."""
        assert data.schema is not None and data.minimal is not None
        witnesses, rules = witness_ids(data.predicates)
        if not witnesses:
            return None
        for base in negative_control_bases(data.schema, data.minimal, limit=MAX_NEGATIVE_BASES):
            try:
                generated: CandidateGenerateResult = await engine.generate(
                    CandidateGenerateInput.model_validate(
                        {
                            "schema": data.schema,
                            "predicates": data.predicates,
                            "targets": [],
                            "seed": data.seed,
                            "strategy": "negative_control",
                            "base_fixture": base,
                            "sensitive_columns": data.sensitive_cols,
                            "forbidden_values": data.forbidden,
                            "max_rows": MAX_SYNTH_ROWS,
                        }
                    )
                )
            except ValidationFailedError as exc:
                log.info(
                    "negative-control base rejected by the engine",
                    extra={"run_id": self.run_id, "error": exc.code.value if exc.code else None},
                )
                continue
            if (
                not generated.violations
                and set(witnesses) <= set(generated.unsatisfied)
                and set(rules) <= set(generated.satisfied)
            ):
                return generated
        return None

    async def _fixture_artifact(self, artifact_id: str) -> Fixture:
        assert self.inputs is not None
        async with self.ctx.database.session() as session:
            row = await session.get(Artifact, artifact_id)
            if row is None or row.project_id != self.inputs.project_id:
                raise NotFoundError("negative-control fixture artifact not found")
            ref = to_ref(row)
        return Fixture.model_validate_json(await self.ctx.artifacts.read_bytes(ref))

    # ------------------------------------------------------------------ finish
    def dataset_report(self, data: DataState) -> DatasetReport:
        return data.report.model_copy(
            update={
                "limitations": list(dict.fromkeys([*data.report.limitations, *self.limitations])),
                "candidates": data.candidates[-50:],
            }
        )

    async def finish_without_reproduction(self, data: DataState) -> None:
        summary = aggregate_verification(data.attempts, None, required=3, has_reference=False)
        report = {
            "dataset": self.dataset_report(data).model_dump(mode="json"),
            "limitations": self.limitations,
            "attempts": len(data.attempts),
            **(
                {"composite_barriers": self.report_extra["composite_barriers"]}
                if "composite_barriers" in self.report_extra
                else {}
            ),
        }
        if data.schema is not None:
            final = self.dataset_report(data)
            await self.record(lambda s: runs.record_dataset_report(s, self.run_id, final))
        await self.complete(summary.verdict, summary, report)

    async def finish(self, summary: VerificationSummary, data: DataState, *, capsule_id: str | None) -> None:
        final = self.dataset_report(data)
        if data.schema is not None:
            graph = {"tables": sorted((data.minimal or Fixture()).tables)}
            await self.record(lambda s: runs.record_dataset_report(s, self.run_id, final, graph=graph))
        report = {
            "dataset": final.model_dump(mode="json"),
            "minimal_fixture_hash": data.minimal_hash,
            "reference_origin": data.reference_origin,
            "capsule_id": capsule_id,
            "limitations": self.limitations,
            **self.report_extra,
        }
        await self.complete(summary.verdict, summary, report, export_gate=self.export_gate)

    async def complete(
        self,
        verdict: Verdict,
        summary: VerificationSummary,
        report: dict[str, Any],
        *,
        export_gate: ExportGate | None = None,
    ) -> None:
        def strip(value: Any) -> Any:
            return json.loads(json.dumps(value, default=str))

        async with self.ctx.database.transaction() as session:
            await runs.set_outcome(
                session,
                self.run_id,
                verdict=verdict,
                verification=summary,
                report=strip(report),
                export_gate=export_gate,
            )
        await self.handle.transition(RunStatus.COMPLETED, reason=f"verdict {verdict.value}")
        if self.inputs is not None and self.inputs.run.kind == RunKind.DISCOVERY_VERIFY:
            from bugclone_orchestrator.discovery_link import adopt_discovery_verdict

            try:
                await adopt_discovery_verdict(self.ctx, self.run_id)
            except Exception as exc:  # the run.terminal handler adopts it again (idempotent)
                log.warning(
                    "finding verdict adoption deferred", extra={"run_id": self.run_id, "error": type(exc).__name__}
                )


async def run_reproduce(ctx: Any, handle: RunHandle) -> ReproduceWorkflow:
    """Construct the workflow (the driver calls ``execute`` and ``cleanup``)."""
    return ReproduceWorkflow(ctx, handle)


__all__ = ["AnalysisOutcome", "ReproduceWorkflow", "run_reproduce", "stable_seed"]
