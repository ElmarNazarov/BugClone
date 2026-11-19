"""Experiments on a reproduced case (Master §11, §19.4 ``ExperimentResult``, FP-14, FP-15, FT-11).

``experiment.start`` runs the attempts and reports them through ``services.experiments``;
``experiment.cancel`` stops them cooperatively.

* **flaky_repeat** repeats the case's verified oracle plan - the signed capsule of its latest packaged
  reproduction - ``attempts`` times. Every attempt is a fresh database reset and fixture load in one
  sandbox, judged strictly by the oracle against the capsule's reference signature, then the negative
  control runs once. The strict verdict comes from ``bugclone_oracle.aggregate_verification`` (never
  from the statistics); the match rate and its Wilson 95 % interval are reported next to it.
  Attempts that ended in an infrastructure outcome are kept but excluded from the rate.
* **fault_injection, cross_browser, event_order, differential** need runner or request capabilities
  that do not exist yet: they end ``FAILED`` with ``strict_verdict = NOT_EVALUATED`` and the exact
  missing capability in ``blocked_reasons`` (never a simulated result).

Durability: an attempt is recorded once (``record_attempt`` is idempotent per attempt number); a
redelivered start message skips recorded attempts and continues. Cancellation is checked before
every attempt (``CANCELLING`` in the database or a local ``experiment.cancel``).
"""

from __future__ import annotations

import asyncio
import math
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select

from bugclone_api.db.models import Artifact, Capsule, Run, RunSpec, Source
from bugclone_api.services import experiments as experiment_service
from bugclone_api.services.artifacts import to_ref
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ApprovalType, OracleOutcome, RunKind, RunStatus, Verdict
from bugclone_domain.errors import BugCloneError, NotFoundError, PolicyDeniedError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import ApprovedLaunchManifest, AppSpec
from bugclone_domain.models.oracle import FailureSignature, OracleResult
from bugclone_domain.models.platform import AttemptSummary, ExperimentResult
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_domain.state import RUN_TERMINAL
from bugclone_oracle import INFRA_OUTCOMES, aggregate_verification, is_strict_match
from bugclone_orchestrator.logs import get_logger
from bugclone_orchestrator.replay import (
    CapsuleBundle,
    StandaloneContext,
    open_capsule,
    replay_app,
    resolve_source,
    standalone_runtime,
)
from bugclone_orchestrator.signing import public_key
from bugclone_orchestrator.snapshots import materialize_source
from bugclone_orchestrator.workflow.gates import egress_scope, is_approved
from bugclone_orchestrator.workflow.inputs import SourceView
from bugclone_orchestrator.workflow.target import (
    BuildNeedsEgress,
    auth_declaration,
    compile_manifest,
    compile_oracle,
    is_postgres,
    make_evaluator,
)

log = get_logger("experiments")
START_EVENT = experiment_service.START_EVENT
CANCEL_EVENT = experiment_service.CANCEL_EVENT
PACKAGED_VERDICTS = (Verdict.VERIFIED_REPRODUCTION, Verdict.SYMPTOM_REPRODUCED)
SOURCE_RUN_KINDS = (RunKind.REPRODUCE, RunKind.DISCOVERY_VERIFY)
Z_95 = 1.959963984540054

UNSUPPORTED: dict[str, str] = {
    "fault_injection": (
        "fault injection needs a runner fault hook: bugclone_dependencies ships a TCP/HTTP fault proxy, but the "
        "Docker runner cannot place it inside the sandbox network and reroute a service through it yet"
    ),
    "cross_browser": (
        "cross-browser attempts need a runner with Firefox and WebKit images; the runner executes browser "
        "actions in its single pinned Chromium image"
    ),
    "event_order": (
        "event-order permutations need an EventPlan bound to the case's verified plan (FP-11); the verified "
        "capsule carries no event plan bindings"
    ),
    "differential": (
        "differential experiments need a second source revision or dependency variant in the request; "
        "ExperimentCreate has no field for it (contract gap)"
    ),
}
REMEDIATION: dict[str, str] = {
    "fault_injection": "use flaky_repeat, or reproduce the fault with an approved dependency stub (FP-10)",
    "cross_browser": "use flaky_repeat on the verified plan",
    "event_order": "declare the event plan in bugclone.app.yaml and reproduce the case again",
    "differential": "verify a fix (POST /capsules/{id}/verify-fix) against the other revision",
}


def wilson_interval(successes: int, samples: int, z: float = Z_95) -> tuple[float, float] | None:
    """Wilson score interval of a binomial rate (``None`` without samples)."""
    if samples <= 0:
        return None
    p = successes / samples
    denom = 1 + z * z / samples
    centre = (p + z * z / (2 * samples)) / denom
    half = z * math.sqrt(p * (1 - p) / samples + z * z / (4 * samples * samples)) / denom
    return round(max(0.0, centre - half), 6), round(min(1.0, centre + half), 6)


def attempt_parameters(result: OracleResult) -> dict[str, Any]:
    """What a resumed experiment needs to aggregate an attempt again (no assertion values)."""
    return {
        "strict_match": is_strict_match(result),
        "preconditions_pass": result.preconditions_pass,
        "infrastructure_ok": result.infrastructure_ok,
        "reference_signature_id": result.reference_signature_id,
        "candidate_hash": result.candidate_hash,
        "observed_signature": (
            result.observed_signature.model_dump(mode="json") if result.observed_signature is not None else None
        ),
    }


def result_of(attempt: AttemptSummary, run_id: str) -> OracleResult:
    """The oracle result of a recorded attempt, rebuilt from its stored parameters."""
    params = attempt.parameters
    try:
        outcome = OracleOutcome(attempt.outcome)
    except ValueError:
        outcome = OracleOutcome.INFRA_ERROR
    observed = params.get("observed_signature")
    return OracleResult(
        run_id=run_id,
        run_index=attempt.attempt,
        outcome=outcome,
        candidate_hash=params.get("candidate_hash"),
        reference_signature_id=params.get("reference_signature_id"),
        observed_signature=FailureSignature.model_validate(observed) if isinstance(observed, dict) else None,
        preconditions_pass=bool(params.get("preconditions_pass")),
        infrastructure_ok=bool(params.get("infrastructure_ok", True)),
        duration_ms=attempt.duration_ms,
    )


class ExperimentCancelled(Exception):
    """The experiment was cancelled between attempts."""


@dataclass
class Prepared:
    """The verified plan an experiment repeats, ready to provision."""

    bundle: CapsuleBundle
    app: AppSpec
    app_dir: Path
    origin_run_id: str
    capsule_id: str
    jail: Path
    policy: ProjectPolicy
    granted: set[ApprovalType] = field(default_factory=set)


class ExperimentExecutor:
    """Outbox handlers ``experiment.start`` and ``experiment.cancel`` (INTERFACES §1)."""

    def __init__(self, ctx: Any) -> None:
        self.ctx = ctx
        self._cancel: dict[str, asyncio.Event] = {}

    def mapping(self) -> dict[str, Any]:
        return {START_EVENT: self.start, CANCEL_EVENT: self.cancel}

    # ------------------------------------------------------------------ handlers
    async def start(self, payload: dict[str, Any]) -> None:
        experiment_id = payload.get("experiment_id")
        if not isinstance(experiment_id, str) or not experiment_id:
            raise ValidationFailedError("experiment.start requires experiment_id")
        async with self.ctx.database.transaction() as session:
            experiment = await experiment_service.mark_running(session, experiment_id)
            status = experiment.status
            kind = str(experiment.kind)
            case_id = experiment.case_id
            project_id = experiment.project_id
            spec = dict(experiment.spec or {})
        if status in RUN_TERMINAL:
            return
        base = ExperimentResult(
            experiment_id=experiment_id,
            case_id=case_id,
            kind=kind,
            profile_fingerprint="",
            strict_verdict=Verdict.NOT_EVALUATED.value,
            parameters={k: spec[k] for k in ("attempts", "seeds", "browsers", "fault_profile") if spec.get(k)},
        )
        if status == RunStatus.CANCELLING:
            await self._finish(base, RunStatus.CANCELLED)
            return
        if kind in UNSUPPORTED:
            blocked = base.model_copy(
                update={"blocked_reasons": [f"unsupported: {UNSUPPORTED[kind]}", f"remediation: {REMEDIATION[kind]}"]}
            )
            await self._finish(blocked, RunStatus.FAILED)
            return
        if kind != "flaky_repeat":
            await self._finish(base.model_copy(update={"blocked_reasons": [f"unknown kind {kind}"]}), RunStatus.FAILED)
            return
        event = self._cancel.setdefault(experiment_id, asyncio.Event())
        try:
            await self._flaky(experiment_id, project_id, case_id, spec, base, event)
        finally:
            self._cancel.pop(experiment_id, None)

    async def cancel(self, payload: dict[str, Any]) -> None:
        """Cooperative cancellation: a running experiment stops before its next attempt; one that no
        worker is executing (e.g. its worker died) is finished as CANCELLED here."""
        experiment_id = payload.get("experiment_id")
        if not isinstance(experiment_id, str) or not experiment_id:
            raise ValidationFailedError("experiment.cancel requires experiment_id")
        event = self._cancel.get(experiment_id)
        if event is not None:
            event.set()
            return
        async with self.ctx.database.session() as session:
            experiment = await experiment_service.get(session, experiment_id)
            if experiment.status != RunStatus.CANCELLING:
                return
            base = ExperimentResult(
                experiment_id=experiment.id,
                case_id=experiment.case_id,
                kind=str(experiment.kind),
                profile_fingerprint="",
                strict_verdict=Verdict.NOT_EVALUATED.value,
            )
        await self._finish(base, RunStatus.CANCELLED)

    # ------------------------------------------------------------------ flaky_repeat
    async def _flaky(
        self,
        experiment_id: str,
        project_id: str,
        case_id: str,
        spec: dict[str, Any],
        base: ExperimentResult,
        cancel: asyncio.Event,
    ) -> None:
        started = time.monotonic()
        try:
            prepared = await self._prepare(experiment_id, project_id, case_id)
        except BugCloneError as exc:
            remediation = (exc.details or {}).get("remediation") if isinstance(exc.details, dict) else None
            reasons = [f"{exc.code.value if exc.code else 'ERROR'}: {exc.message}"]
            if remediation:
                reasons.append(f"remediation: {remediation}")
            status = RunStatus.POLICY_DENIED if isinstance(exc, PolicyDeniedError) else RunStatus.FAILED
            await self._finish(base.model_copy(update={"blocked_reasons": reasons}), status)
            return
        try:
            await self._repeat(experiment_id, spec, base, prepared, cancel, started)
        except BugCloneError as exc:
            # typed failures are final: the attempts recorded so far stay authoritative
            reasons = [f"{exc.code.value if exc.code else 'ERROR'}: {exc.message}"]
            status = RunStatus.POLICY_DENIED if isinstance(exc, PolicyDeniedError) else RunStatus.FAILED
            await self._finish(base.model_copy(update={"blocked_reasons": reasons}), status)
        finally:
            shutil.rmtree(prepared.jail, ignore_errors=True)

    async def _prepare(self, experiment_id: str, project_id: str, case_id: str) -> Prepared:
        async with self.ctx.database.session() as session:
            found = (
                await session.execute(
                    select(Run, Capsule)
                    .join(Capsule, Capsule.run_id == Run.id)
                    .where(
                        Run.case_id == case_id,
                        Run.project_id == project_id,
                        Run.status == RunStatus.COMPLETED,
                        Run.kind.in_(SOURCE_RUN_KINDS),
                        Run.verdict.in_(PACKAGED_VERDICTS),
                        Capsule.capsule_artifact_id.is_not(None),
                    )
                    .order_by(Run.finished_at.desc(), Capsule.created_at.desc())
                    .limit(1)
                )
            ).first()
            if found is None:
                raise ValidationFailedError(
                    "the case has no verified reproduction with a built capsule to repeat",
                    details={"remediation": "reproduce the case until it is VERIFIED_REPRODUCTION, then repeat"},
                )
            run, capsule = found
            if capsule.revoked_at is not None:
                raise PolicyDeniedError("the capsule of the verified reproduction was revoked")
            artifact = await session.get(Artifact, capsule.capsule_artifact_id)
            if artifact is None:
                raise NotFoundError("capsule archive not found")
            ref = to_ref(artifact)
            manifest_hash = capsule.manifest_hash
            run_spec = await session.get(RunSpec, run.run_spec_id)
            source_id = None if run_spec is None else (run_spec.source_id or (run_spec.params or {}).get("source_id"))
            source = await session.get(Source, source_id) if source_id else None
            source_view = None
            if source is not None and source.project_id == project_id:
                source_view = SourceView(
                    id=source.id,
                    kind=source.kind,
                    commit_sha=source.commit_sha,
                    subdir=source.subdir,
                    snapshot_artifact_id=source.snapshot_artifact_id,
                    snapshot_sha256=source.snapshot_sha256,
                    adapter_id=source.adapter_id,
                    repo_uri_redacted=source.repo_uri_redacted,
                    license_note=source.license_note,
                )
            from bugclone_api.db.models import Project

            project = await session.get(Project, project_id)
            if project is None:
                raise NotFoundError("project not found")
            policy = ProjectPolicy.model_validate(project.policy)
            origin_run_id, capsule_id, profile = run.id, capsule.id, run.profile
        jail = self.ctx.home / "tmp" / f"experiment-{experiment_id}-{new_id()}"
        jail.mkdir(parents=True, exist_ok=True)
        try:
            bcz = jail / "capsule.bcz"
            await self.ctx.artifacts.copy_to_path(ref, bcz)
            pub = public_key(self.ctx.home)
            bundle = await asyncio.to_thread(
                open_capsule,
                bcz,
                jail,
                public_key_pem=pub,
                require_signature=pub is not None,
                expected_manifest_hash=manifest_hash,
            )
            app_dir: Path | None = None
            if source_view is not None and source_view.snapshot_artifact_id:
                app_dir = (await materialize_source(self.ctx, source_view)).app_dir
            if app_dir is None:
                app_dir, _desc, _verified = await asyncio.to_thread(
                    resolve_source, bundle, None, home=self.ctx.home, jail=jail
                )
            if app_dir is None:
                raise ValidationFailedError(
                    "the source of the verified reproduction is not available",
                    details={"remediation": "register the source snapshot again and reproduce the case"},
                )
            app = replay_app(bundle.app_spec, profile)
            scope = egress_scope(
                project_id=project_id,
                case_id=case_id,
                app_spec_hash=content_hash(app),
                services=[s.name for s in app.services if s.build_context_ref],
            )
            granted: set[ApprovalType] = set()
            if scope.materials and await is_approved(self.ctx, scope) is not None:
                granted.add(ApprovalType.ENABLE_DEPENDENCY_EGRESS)
        except BaseException:
            shutil.rmtree(jail, ignore_errors=True)
            raise
        return Prepared(
            bundle=bundle,
            app=app,
            app_dir=app_dir,
            origin_run_id=origin_run_id,
            capsule_id=capsule_id,
            jail=jail,
            policy=policy,
            granted=granted,
        )

    def _evaluation_context(self) -> StandaloneContext:
        """Evaluations of an experiment are not run activities (there is no run row): durability is
        per attempt (``record_attempt``), so the evaluator gets pass-through activities."""
        context = StandaloneContext(self.ctx.home, self.ctx.config)
        context.oracle = self.ctx.oracle
        context.metrics = self.ctx.metrics
        return context

    async def _repeat(
        self,
        experiment_id: str,
        spec: dict[str, Any],
        base: ExperimentResult,
        prepared: Prepared,
        cancel: asyncio.Event,
        started: float,
    ) -> None:
        bundle = prepared.bundle
        attempts = int(spec.get("attempts") or 5)
        seeds = [int(s) for s in spec.get("seeds") or []]
        eval_run_id = f"experiment-{experiment_id}"
        fingerprint = content_hash(
            {
                "capsule_manifest": bundle.manifest_hash,
                "app_spec": content_hash(prepared.app),
                "profile": prepared.app.runtime.profile.value,
                "runner_image": bundle.manifest.runtime.runner_image,
                "oracle": content_hash(bundle.oracle),
            }
        )
        base = base.model_copy(update={"profile_fingerprint": fingerprint, "run_ids": [prepared.origin_run_id]})
        done = {a.attempt: a for a in await self._recorded(experiment_id)}
        results: dict[int, OracleResult] = {n: result_of(a, eval_run_id) for n, a in done.items()}
        negative: OracleResult | None = None
        context = self._evaluation_context()
        runner = self.ctx.runner()
        rt = standalone_runtime(context, runner, eval_run_id, prepared.granted)
        evidence = [f"capsule:{prepared.capsule_id}", f"run:{prepared.origin_run_id}"]
        cancelled = False
        try:
            manifest = compile_manifest(
                context,
                app=prepared.app,
                project_id=bundle.launch_template.project_id,
                run_id=eval_run_id,
                policy=prepared.policy,
                granted=prepared.granted,
            )
            approved = ApprovedLaunchManifest(manifest=manifest, approval_id=None, scope_hash=bundle.manifest_hash)
            ref = await rt.acquire(approved, prepared.app_dir)
        except BuildNeedsEgress:
            reasons = [
                "blocked: the application image build needs dependency downloads",
                "remediation: approve ENABLE_DEPENDENCY_EGRESS for the case (a reproduction run asks for it)",
            ]
            await self._finish(base.model_copy(update={"blocked_reasons": reasons}), RunStatus.FAILED)
            return
        except BugCloneError as exc:
            detail = (exc.details or {}).get("remediation") if isinstance(exc.details, dict) else None
            reasons = [f"{exc.code.value if exc.code else 'ERROR'}: {exc.message}"]
            if detail:
                reasons.append(f"remediation: {detail}")
            status = RunStatus.POLICY_DENIED if isinstance(exc, PolicyDeniedError) else RunStatus.FAILED
            await self._finish(base.model_copy(update={"blocked_reasons": reasons}), status)
            return
        try:
            db_service = prepared.app.database_service if is_postgres(prepared.app) else None
            auth = await asyncio.to_thread(auth_declaration, prepared.app_dir)
            evaluator = make_evaluator(
                context,
                run_id=eval_run_id,
                runner=runner,
                ref=ref,
                oracle=compile_oracle(bundle.oracle),
                schema_sql=bundle.schema_sql if db_service else None,
                dataset_schema=None,
                db_service=db_service,
                checkpoint=None,
                record=False,
                auth=auth,
            )
            fixture_hash = bundle.manifest.fixture_hash or content_hash(bundle.fixture_sql)
            for index in range(1, attempts + 1):
                if index in done:
                    continue
                if await self._cancel_requested(experiment_id, cancel):
                    cancelled = True
                    break
                t0 = time.monotonic()
                rec = await evaluator.evaluate(
                    key=f"experiment:{experiment_id}:{index}",
                    fixture=None,
                    fixture_sql=bundle.fixture_sql,
                    candidate_hash=fixture_hash,
                    reference=bundle.reference,
                    run_index=index,
                )
                result = rec.result or OracleResult(
                    run_id=eval_run_id,
                    run_index=index,
                    candidate_hash=fixture_hash,
                    outcome=OracleOutcome.INFRA_ERROR,
                    infrastructure_ok=False,
                    notes=[f"dataset did not load: {rec.load_error}"],
                )
                summary = AttemptSummary(
                    attempt=index,
                    seed=seeds[index - 1] if index <= len(seeds) else None,
                    outcome=result.outcome.value[:32],
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    evidence_refs=evidence,
                    parameters=attempt_parameters(result),
                )
                if not await self._record(experiment_id, summary):
                    cancelled = True
                    break
                results[index] = result
            if not cancelled and bundle.negative_sql:
                negative_evaluator = evaluator
                if bundle.negative_oracle is not None:  # a sequence negative control of a discovery finding
                    compiled = compile_oracle(bundle.negative_oracle)
                    negative_evaluator = evaluator.with_oracle(compiled.spec, compiled.executable)
                neg = await negative_evaluator.evaluate(
                    key=f"experiment:{experiment_id}:negative",
                    fixture=None,
                    fixture_sql=bundle.negative_sql,
                    candidate_hash=content_hash(bundle.negative_sql),
                    reference=bundle.reference,
                    run_index=attempts + 1,
                    negative=True,
                )
                negative = neg.result
        finally:
            await rt.release(ref.runtime_id)
        ordered = [results[n] for n in sorted(results)]
        definite = [r for r in ordered if r.outcome not in INFRA_OUTCOMES]
        matches = sum(1 for r in definite if is_strict_match(r))
        infra = len(ordered) - len(definite)
        blocked: list[str] = []
        if infra:
            blocked.append(f"{infra} attempt(s) ended in an infrastructure outcome and are excluded from the rate")
        if not bundle.negative_sql:
            blocked.append("the capsule has no negative-control dataset; the strict verdict cannot be VERIFIED")
        parameters = {
            **base.parameters,
            "capsule_id": prepared.capsule_id,
            "capsule_manifest_hash": bundle.manifest_hash,
            "attempts_completed": len(ordered),
            "definite_samples": len(definite),
            "infra_attempts": infra,
            "match_rate": round(matches / len(definite), 6) if definite else None,
            "negative_control": negative.outcome.value if negative is not None else "NOT_RUN",
            "reset_per_attempt": "fresh database reset and fixture load in one sandbox",
        }
        if cancelled:
            verdict = Verdict.NOT_EVALUATED.value
            parameters["cancelled_after_attempts"] = len(ordered)
        else:
            summary_v = aggregate_verification(
                ordered,
                negative,
                required=3,
                has_reference=bundle.reference is not None,
                symptom_only=bundle.oracle.symptom_only,
            )
            verdict = summary_v.verdict.value
            parameters["verdict_reasons"] = summary_v.reasons[:10]
        final = base.model_copy(
            update={
                "strict_verdict": verdict,
                "match_count": matches,
                "sample_count": len(ordered),
                "confidence_interval": wilson_interval(matches, len(definite)),
                "parameters": parameters,
                "blocked_reasons": blocked,
                "cost": {
                    "duration_ms": int((time.monotonic() - started) * 1000),
                    "evaluations": len(ordered) - len(done) + (1 if negative is not None else 0),
                    "sandboxes": 1,
                },
            }
        )
        await self._finish(final, RunStatus.CANCELLED if cancelled else RunStatus.COMPLETED)

    # ------------------------------------------------------------------ persistence
    async def _recorded(self, experiment_id: str) -> list[AttemptSummary]:
        async with self.ctx.database.session() as session:
            rows = await experiment_service.attempts_of(session, experiment_id)
            return [
                AttemptSummary(
                    attempt=r.attempt,
                    seed=r.seed,
                    outcome=r.outcome,
                    duration_ms=r.duration_ms,
                    evidence_refs=list(r.evidence_refs or []),
                    parameters=dict(r.parameters or {}),
                )
                for r in rows
            ]

    async def _cancel_requested(self, experiment_id: str, event: asyncio.Event) -> bool:
        if event.is_set():
            return True
        async with self.ctx.database.session() as session:
            experiment = await experiment_service.get(session, experiment_id)
            return experiment.status == RunStatus.CANCELLING or experiment.status in RUN_TERMINAL

    async def _record(self, experiment_id: str, summary: AttemptSummary) -> bool:
        """Store one attempt; ``False`` when the experiment was finished meanwhile (cancelled)."""
        async with self.ctx.database.transaction() as session:
            experiment = await experiment_service.get(session, experiment_id)
            if experiment.status in RUN_TERMINAL:
                return False
            await experiment_service.record_attempt(session, experiment_id, summary)
        return True

    async def _finish(self, result: ExperimentResult, status: RunStatus) -> None:
        async with self.ctx.database.transaction() as session:
            await experiment_service.finish(session, result.experiment_id, result, status=status)
        log.info(
            "experiment finished",
            extra={"experiment_id": result.experiment_id, "status": status.value, "verdict": result.strict_verdict},
        )


__all__ = ["ExperimentExecutor", "attempt_parameters", "result_of", "wilson_interval"]
