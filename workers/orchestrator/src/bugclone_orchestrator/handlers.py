# SPDX-License-Identifier: Apache-2.0
"""Built-in outbox handlers for every event type the API emits (INTERFACES §1).

``run.start`` / ``run.cancel`` / ``run.resume`` / ``run.terminal`` / ``approval.decided`` steer runs; ``case.analyze``,
``capsule.build``, ``artifact.validate``, ``case.delete`` and ``project.delete`` are background jobs.
Handlers are idempotent (each message may be delivered more than once): side effects go through
``ctx.activity`` receipts or through services that are idempotent by design. Typed
``BugCloneError`` failures are final for the message; anything else is retried with backoff.
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from sqlalchemy import select

from bugclone_api.db.models import (
    Analysis,
    Approval,
    Artifact,
    Capsule,
    Case,
    CaseArtifact,
    Project,
    Run,
    Sandbox,
    Source,
)
from bugclone_api.services import analysis as analysis_service
from bugclone_api.services import artifacts as artifact_service
from bugclone_api.services import deletion, runs
from bugclone_capsule import CapsuleInputs
from bugclone_domain.enums import (
    ApprovalStatus,
    ArtifactStatus,
    CapsuleVariant,
    ExportGate,
    RunStatus,
)
from bugclone_domain.errors import BugCloneError, NotFoundError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.capsule import CapsuleSource
from bugclone_domain.models.evidence import Observation
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_orchestrator.discovery_link import adopt_discovery_verdict, reconcile_discovery_approval
from bugclone_orchestrator.experiments import ExperimentExecutor
from bugclone_orchestrator.fix_proposals import FixProposalGenerator
from bugclone_orchestrator.logs import get_logger
from bugclone_orchestrator.principal import ensure_service_principal
from bugclone_orchestrator.sandbox import CLEANUP_FAILED, CLEANUP_PENDING, SandboxManager

log = get_logger("handlers")
Handler = Callable[[dict[str, Any]], Awaitable[None]]
EVENT_TYPES = (
    "run.start",
    "run.cancel",
    "run.resume",
    "run.terminal",
    "case.analyze",
    "capsule.build",
    "artifact.validate",
    "case.delete",
    "project.delete",
    "approval.decided",
    "experiment.start",
    "experiment.cancel",
    "fix_proposal.generate",
)


class DeletionPending(Exception):
    """The deletion job is not finished yet (runs still stopping); the message is retried."""


def _require(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise ValidationFailedError(f"message payload has no {key}")
    return value


class BuiltinHandlers:
    def __init__(self, ctx: Any, *, wake: Callable[[], None] | None = None) -> None:
        self.ctx = ctx
        self.wake = wake or (lambda: None)
        self.experiments = ExperimentExecutor(ctx)
        self.fix_proposals = FixProposalGenerator(ctx)

    def mapping(self) -> dict[str, Handler]:
        return {
            "run.start": self.run_start,
            "run.cancel": self.run_cancel,
            "run.resume": self.run_resume,
            "run.terminal": self.run_terminal,
            "case.analyze": self.case_analyze,
            "capsule.build": self.capsule_build,
            "artifact.validate": self.artifact_validate,
            "case.delete": self.case_delete,
            "project.delete": self.project_delete,
            "approval.decided": self.approval_decided,
            **self.experiments.mapping(),
            **self.fix_proposals.mapping(),
        }

    # ------------------------------------------------------------------ runs
    async def run_start(self, payload: dict[str, Any]) -> None:
        """Local backend: the run row is the queue; the message only wakes the run loop."""
        run_id = _require(payload, "run_id")
        async with self.ctx.database.session() as session:
            if await session.get(Run, run_id) is None:
                raise NotFoundError("run not found", details={"run_id": run_id})
        self.wake()

    async def run_cancel(self, payload: dict[str, Any]) -> None:
        run_id = _require(payload, "run_id")
        if not self.ctx.signal_cancel(run_id):
            # Not executing here: the CANCELLING run is claimable and the run loop finishes it.
            self.wake()

    async def run_resume(self, payload: dict[str, Any]) -> None:
        """Continue a ``WAITING_INPUT`` run after the missing input was supplied (INTERFACES 1).

        The message names the pause it answers (``pause_seq``: the status change that started the
        ``WAITING_INPUT`` pause when the resume was requested). It moves the run back to ``INGESTING`` only
        while the run is still in exactly that pause; a run that already resumed, paused again, ended
        or was cancelled refuses the message without an error (a redelivered or stale message is a
        no-op, never a second resume). The workflow then reads the case and its evidence again."""
        run_id = _require(payload, "run_id")
        raw_seq = payload.get("pause_seq")
        pause_seq = raw_seq if isinstance(raw_seq, int) and not isinstance(raw_seq, bool) else None
        requested_by = str(payload.get("requested_by") or "unknown")[:64]
        reason = str(payload.get("reason") or "").strip()[:300]
        async with self.ctx.database.transaction() as session:
            if await session.get(Run, run_id) is None:
                raise NotFoundError("run not found", details={"run_id": run_id})
            run = await runs.get_run(session, run_id, lock=True)
            refusal: str | None = None
            case_id = payload.get("case_id")
            if case_id is not None and case_id != run.case_id:
                refusal = "case_mismatch"
            elif run.status != RunStatus.WAITING_INPUT:
                refusal = "not_waiting_for_input"
            elif pause_seq is None:
                refusal = "no_pause_seq"
            else:
                current = await runs.current_pause_seq(session, run_id)
                if int(current or 0) != pause_seq:
                    refusal = "pause_seq_mismatch"
            if refusal is not None:
                log.info(
                    "run.resume refused",
                    extra={"run_id": run_id, "status": run.status.value, "refusal": refusal},
                )
                return
            text = f"resumed by {requested_by}" + (f": {reason}" if reason else "")
            await runs.transition(session, run_id, RunStatus.INGESTING, reason=text, actor=self.ctx.executor_id)
        self.wake()

    async def run_terminal(self, payload: dict[str, Any]) -> None:
        """Terminal bookkeeping: no sandbox of this executor may outlive its run (NFR-13); a finished
        ``DISCOVERY_VERIFY`` run hands its verdict to its finding (§21, DT-13)."""
        run_id = _require(payload, "run_id")
        await adopt_discovery_verdict(self.ctx, run_id)
        async with self.ctx.database.session() as session:
            leftovers = (
                await session.execute(
                    select(Sandbox.runtime_handle).where(
                        Sandbox.run_id == run_id,
                        Sandbox.executor_id == self.ctx.executor_id,
                        Sandbox.cleanup_state.in_([CLEANUP_PENDING, CLEANUP_FAILED]),
                    )
                )
            ).all()
        if leftovers:
            manager = SandboxManager(self.ctx, run_id, self.ctx.runner())
            failed = await manager.cleanup_all(reason="run_terminal")
            if failed:
                raise RuntimeError(f"{len(failed)} sandbox cleanup(s) failed; retrying")

    async def approval_decided(self, payload: dict[str, Any]) -> None:
        """Resume (approved) or deny (rejected) every run waiting on this approval; queue or deny the
        discovery campaigns and schedules waiting on it."""
        approval_id = _require(payload, "approval_id")
        decision = str(payload.get("decision") or "").upper()
        async with self.ctx.database.session() as session:
            approval = await session.get(Approval, approval_id)
            if approval is None:
                raise NotFoundError("approval not found")
        await reconcile_discovery_approval(self.ctx, approval_id)
        async with self.ctx.database.session() as session:
            waiting = (
                (
                    await session.execute(
                        select(Run.id).where(
                            Run.pending_approval_id == approval_id, Run.status == RunStatus.WAITING_APPROVAL
                        )
                    )
                )
                .scalars()
                .all()
            )
        approved = decision == ApprovalStatus.APPROVED.value
        for run_id in waiting:
            async with self.ctx.database.transaction() as session:
                run = await runs.get_run(session, run_id, lock=True)
                if run.status != RunStatus.WAITING_APPROVAL or run.pending_approval_id != approval_id:
                    continue
                if approved:
                    await runs.transition(
                        session, run_id, RunStatus.PLANNING, reason="approval granted", actor=self.ctx.executor_id
                    )
                else:
                    await runs.transition(
                        session,
                        run_id,
                        RunStatus.POLICY_DENIED,
                        reason=f"approval {decision.lower() or 'rejected'} by a reviewer",
                        actor=self.ctx.executor_id,
                    )
        if waiting:
            self.wake()

    # ------------------------------------------------------------------ analysis
    async def case_analyze(self, payload: dict[str, Any]) -> None:
        case_id = _require(payload, "case_id")
        analysis_id = _require(payload, "analysis_id")

        async def job() -> dict[str, Any]:
            return await self._analyze(case_id, analysis_id)

        try:
            await self.ctx.activity(None, f"case.analyze:{analysis_id}", job, scope=f"case:{case_id}")
        except BugCloneError as exc:
            async with self.ctx.database.transaction() as session:
                await analysis_service.mark_failed(session, analysis_id=analysis_id, error=exc.message)
            raise

    async def _analyze(self, case_id: str, analysis_id: str) -> dict[str, Any]:
        from bugclone_orchestrator.analysis_run import run_analysis
        from bugclone_orchestrator.datasets import load_openapi
        from bugclone_orchestrator.intake import VisualEvidence, visual_observations
        from bugclone_orchestrator.llm_roles import case_material, find_canaries
        from bugclone_orchestrator.snapshots import materialize_source
        from bugclone_orchestrator.workflow.inputs import SourceView, inspect_app

        async with self.ctx.database.transaction() as session:
            analysis = await session.get(
                Analysis, analysis_id, populate_existing=True, with_for_update=analysis_service.row_lock(session)
            )
            if analysis is None or analysis.case_id != case_id:
                raise NotFoundError("analysis not found")
            if analysis.status == analysis_service.DONE:
                return {"status": "already_done"}
            analysis.status = analysis_service.RUNNING
            case = await session.get(Case, case_id)
            if case is None:
                raise NotFoundError("case not found")
            project = await session.get(Project, case.project_id)
            policy = ProjectPolicy.model_validate(project.policy if project else {})
            source = await session.get(Source, case.source_id) if case.source_id else None
            source_view = (
                SourceView(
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
                if source is not None
                else None
            )
            case_spec = _case_spec(case, source_view)
            stored = [
                analysis_service.observation_out(r) for r in await analysis_service.observations_for(session, case_id)
            ]
            known = {o.source_artifact_id for o in stored if o.source_artifact_id}
            links = (
                await session.execute(
                    select(CaseArtifact, Artifact)
                    .join(Artifact, Artifact.id == CaseArtifact.artifact_id)
                    .where(CaseArtifact.case_id == case_id)
                )
            ).all()
            usable = [
                (link, a) for link, a in links if a.status in (ArtifactStatus.VALIDATED, ArtifactStatus.PUBLISHED)
            ]
            evidence = [
                (a.id, link.role, a.media_type, artifact_service.to_ref(a)) for link, a in usable if a.id not in known
            ]
            visual_evidence = [
                VisualEvidence(a.id, link.role, a.media_type, artifact_service.to_ref(a)) for link, a in usable
            ]
        fresh = await self._extract(case_id, evidence, policy)
        visual, visual_warnings = await visual_observations(
            self.ctx,
            case_id=case_id,
            evidence=visual_evidence,
            stored=stored,
            limits=policy.uploads,
            texts=[p.text for p in (case_spec.observed, case_spec.expected) if p is not None],
            canaries=find_canaries(case_material(case_spec, [*stored, *fresh])),
        )
        app_spec = None
        app_dir: Path | None = None
        openapi = None
        if source_view is not None and source_view.snapshot_artifact_id:
            checkout = await materialize_source(self.ctx, source_view)
            app_dir = checkout.app_dir
            try:
                app_spec = await inspect_app(
                    app_dir,
                    source_id=source_view.id,
                    commit=source_view.commit_sha,
                    snapshot_sha256=source_view.snapshot_sha256,
                    adapter_id=source_view.adapter_id,
                )
                openapi = await asyncio.to_thread(load_openapi, app_dir, app_spec.openapi_path)
            except BugCloneError as exc:
                log.info("app inspection unavailable for analysis", extra={"case_id": case_id, "error": exc.code})
        result, plan = await run_analysis(
            self.ctx,
            case=case_spec,
            policy=policy,
            stored=stored,
            fresh=fresh,
            visual=visual,
            visual_warnings=visual_warnings,
            app_spec=app_spec,
            openapi=openapi,
            source_dir=app_dir,
            commit=source_view.commit_sha if source_view else None,
            lease_id=f"analysis-{analysis_id}",
        )
        async with self.ctx.database.transaction() as session:
            await analysis_service.record_result(session, analysis_id=analysis_id, result=result)
            approval_id = None
            if plan is not None:
                case = await session.get(Case, case_id)
                principal = await ensure_service_principal(session)
                ttl = int(self.ctx.config.approval_ttl_s or self.ctx.settings.approval_ttl_seconds)
                assert case is not None
                _, approval = await analysis_service.submit_plan(
                    session, case=case, plan=plan, submitted_by=principal, ttl_seconds=ttl
                )
                approval_id = approval.id
        return {"verdict_hint": result.verdict_hint, "plan": plan.plan_id if plan else None, "approval_id": approval_id}

    async def _extract(
        self, case_id: str, evidence: list[tuple[str, Any, str, Any]], policy: ProjectPolicy
    ) -> list[Observation]:
        from bugclone_media import extract_observations

        out: list[Observation] = []
        tmp_root = self.ctx.home / "tmp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        for artifact_id, role, media_type, ref in evidence:
            path = tmp_root / f"evidence-{new_id()}"
            try:
                await self.ctx.artifacts.copy_to_path(ref, path)
                out.extend(
                    await asyncio.to_thread(
                        extract_observations,
                        case_id=case_id,
                        artifact_id=artifact_id,
                        role=role,
                        path=path,
                        media_type=media_type,
                        limits=policy.uploads,
                    )
                )
            except Exception as exc:  # one broken artifact must not block the analysis
                log.info("evidence extraction failed", extra={"artifact_id": artifact_id, "error": type(exc).__name__})
            finally:
                path.unlink(missing_ok=True)
        return out

    # ------------------------------------------------------------------ artifacts
    async def artifact_validate(self, payload: dict[str, Any]) -> None:
        artifact_id = _require(payload, "artifact_id")

        async def job() -> dict[str, Any]:
            return await self._validate(artifact_id)

        await self.ctx.activity(None, f"artifact.validate:{artifact_id}", job, scope=f"artifact:{artifact_id}")

    async def _validate(self, artifact_id: str) -> dict[str, Any]:
        """Validate and scan one quarantined upload, then release or reject it (idempotent: an
        artifact that already left quarantine is not touched again)."""
        ports = self.ctx.get_ports()
        if ports.validate_upload is None:
            raise RuntimeError("upload validator unavailable (install bugclone-media); retrying later")
        async with self.ctx.database.session() as session:
            artifact = await session.get(Artifact, artifact_id)
            if artifact is None:
                raise NotFoundError("artifact not found")
            if artifact.status != ArtifactStatus.QUARANTINED:
                return {"status": str(artifact.status), "validated": False}
            project = await session.get(Project, artifact.project_id)
            policy = ProjectPolicy.model_validate(project.policy if project else {})
            role = artifact.role
            declared = (artifact.validation or {}).get("declared_media_type") or artifact.media_type
            store_id = artifact.store_artifact_id
        limits = artifact_service.effective_upload_limits(policy, self.ctx.settings.max_upload_mib)
        store = self.ctx.artifacts
        ref = await store.get_quarantined(store_id)
        tmp = self.ctx.home / "tmp" / f"validate-{new_id()}"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        try:
            await store.copy_to_path(ref, tmp)
            outcome = await ports.validate_upload(tmp, declared, role, limits)
            scan = await ports.scan_content(tmp, outcome.media_type) if outcome.ok and ports.scan_content else None
        finally:
            tmp.unlink(missing_ok=True)
        async with self.ctx.database.transaction() as session:
            current = await session.get(Artifact, artifact_id, populate_existing=True)
            if current is None or current.status != ArtifactStatus.QUARANTINED:
                return {"status": str(current.status) if current else "deleted", "validated": False}
            await artifact_service.complete_validation(
                session, ports=ports, artifact_id=artifact_id, outcome=outcome, scan=scan
            )
            final = await session.get(Artifact, artifact_id, populate_existing=True)
            return {"status": str(final.status) if final else "deleted", "validated": True}

    # ------------------------------------------------------------------ capsules
    async def capsule_build(self, payload: dict[str, Any]) -> None:
        from bugclone_orchestrator.snapshots import materialize_source
        from bugclone_orchestrator.workflow.inputs import SourceView
        from bugclone_orchestrator.workflow.packaging import (
            build_and_store,
            gate_inputs,
            packaged_experiments,
            pin_image_digests,
            source_archive,
        )

        capsule_id = _require(payload, "capsule_id")
        async with self.ctx.database.session() as session:
            capsule = await session.get(Capsule, capsule_id)
            if capsule is None:
                raise NotFoundError("capsule not found")
            if capsule.capsule_artifact_id is not None:
                return
            run = await session.get(Run, capsule.run_id)
            if run is None or run.status != RunStatus.COMPLETED:
                raise ValidationFailedError("capsules are built from COMPLETED runs only")
            inputs_id = (run.report or {}).get("capsule_inputs_artifact_id")
            if not inputs_id:
                raise ValidationFailedError(
                    "the run did not produce a packageable reproduction (no verified or symptom verdict)",
                    details={"run_id": run.id},
                )
            stored = await session.get(Artifact, inputs_id)
            if stored is None:
                raise NotFoundError("capsule inputs artifact not found")
            inputs_ref = artifact_service.to_ref(stored)
            variant = capsule.variant
            project_id = capsule.project_id
            case_id, run_id = capsule.case_id, capsule.run_id
            spec_source_id = None
            if variant == CapsuleVariant.SOURCE_INCLUDED:
                from bugclone_api.db.models import RunSpec

                spec = await session.get(RunSpec, run.run_spec_id)
                spec_source_id = spec.source_id if spec else None
                source = await session.get(Source, spec_source_id) if spec_source_id else None
                source_view = (
                    SourceView(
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
                    if source is not None
                    else None
                )
        inputs = CapsuleInputs.model_validate_json(await self.ctx.artifacts.read_bytes(inputs_ref))
        if inputs.privacy.gate == ExportGate.BLOCKED:
            # The run's own leak gate (with the sensitive values of its reference data) blocked the
            # capsule: no variant of it is built, and the capsule says so instead of staying NOT_RUN.
            await self._mark_capsule_blocked(capsule_id)
            raise ValidationFailedError(
                "the privacy leak gate of the run blocked its capsule", details={"capsule_id": capsule_id}
            )
        update: dict[str, Any] = {"capsule_id": capsule_id, "variant": variant}
        if variant == CapsuleVariant.SOURCE_INCLUDED:
            if source_view is None:
                raise ValidationFailedError("the run's source is not available for a SOURCE_INCLUDED capsule")
            checkout = await materialize_source(self.ctx, source_view)
            update["source_archive"] = await asyncio.to_thread(source_archive, checkout.app_dir)
            update["source"] = CapsuleSource(**{**inputs.source.model_dump(), "source_included": True})
            if inputs.source_lock is not None:
                update["source_lock"] = {**inputs.source_lock, "source_included": True}
        experiments, notes = await packaged_experiments(self.ctx, project_id=project_id, case_id=case_id, run_id=run_id)
        update["experiments"] = experiments
        draft, digest_notes = await pin_image_digests(self.ctx.runner(), inputs.model_copy(update=update))
        notes = [n for n in [*notes, *digest_notes] if n not in draft.limitations]
        if notes:
            draft = draft.model_copy(update={"limitations": [*draft.limitations, *notes]})
        gated = await gate_inputs(self.ctx, draft, sensitive=[])
        principal = await self.ctx.service_principal_id()
        if gated.privacy.gate == ExportGate.BLOCKED:
            await self._mark_capsule_blocked(capsule_id)
            raise ValidationFailedError(
                "the privacy leak gate blocked this capsule", details={"capsule_id": capsule_id}
            )

        async def build() -> dict[str, Any]:
            return await build_and_store(
                self.ctx, project_id=project_id, capsule_id=capsule_id, inputs=gated, principal_id=principal
            )

        await self.ctx.activity(None, f"capsule.build:{capsule_id}", build, scope=f"capsule:{capsule_id}")

    async def _mark_capsule_blocked(self, capsule_id: str) -> None:
        from bugclone_domain.enums import CapsuleVerificationState

        async with self.ctx.database.transaction() as session:
            row = await session.get(Capsule, capsule_id, populate_existing=True)
            if row is not None:
                row.export_gate = ExportGate.BLOCKED
                row.verification_state = CapsuleVerificationState.BLOCKED

    # ------------------------------------------------------------------ deletion
    async def case_delete(self, payload: dict[str, Any]) -> None:
        case_id = _require(payload, "case_id")
        async with self.ctx.database.transaction() as session:
            result = await deletion.process_case_deletion(
                session, case_id=case_id, ports=self.ctx.get_ports(), actor=self.ctx.executor_id
            )
        if result.cancelled_runs:
            for run_id in result.cancelled_runs:
                self.ctx.signal_cancel(run_id)
            self.wake()
        if not result.done:
            raise DeletionPending(result.pending_reason or "case deletion is waiting for runs to stop")

    async def project_delete(self, payload: dict[str, Any]) -> None:
        project_id = _require(payload, "project_id")
        async with self.ctx.database.transaction() as session:
            result = await deletion.process_project_deletion(
                session, project_id=project_id, ports=self.ctx.get_ports(), actor=self.ctx.executor_id
            )
        if result.cancelled_runs:
            for run_id in result.cancelled_runs:
                self.ctx.signal_cancel(run_id)
            self.wake()
        if not result.done:
            raise DeletionPending(result.pending_reason or "project deletion is waiting for runs to stop")
        with contextlib.suppress(OSError):
            shutil.rmtree(self.ctx.home / "tmp" / f"project-{project_id}", ignore_errors=True)


def _case_spec(case: Case, source: Any) -> Any:
    from bugclone_domain.models.case import CaseSpec, PredicateText, SourceRef
    from bugclone_domain.models.common import Budgets

    def predicate(value: dict[str, Any] | None) -> PredicateText | None:
        if not value or not value.get("text"):
            return None
        try:
            return PredicateText.model_validate(value)
        except ValueError:
            return PredicateText(kind="text", text=str(value.get("text"))[:2000])

    source_ref = None
    if source is not None:
        commit = source.commit_sha if source.commit_sha and len(source.commit_sha) >= 7 else None
        if commit is not None and not set(commit) <= set("0123456789abcdef"):
            commit = None
        source_ref = SourceRef(
            kind=source.kind,
            source_id=source.id,
            commit=commit,
            snapshot_sha256=source.snapshot_sha256,
            repo_uri_redacted=source.repo_uri_redacted,
        )
    return CaseSpec(
        case_id=case.id,
        project_id=case.project_id,
        title=case.title[:300] or "untitled case",
        description=case.description_sanitized,
        category=case.category,
        expected=predicate(case.expected),
        observed=predicate(case.observed),
        source=source_ref,
        run_profile=case.run_profile,
        data_mode=case.data_mode,
        budgets=Budgets.model_validate(case.budgets or {}),
        external_provider_allowed=bool(case.external_provider_allowed),
    )


def builtin_handlers(ctx: Any, *, wake: Callable[[], None] | None = None) -> dict[str, Handler]:
    return BuiltinHandlers(ctx, wake=wake).mapping()


__all__ = ["EVENT_TYPES", "BuiltinHandlers", "DeletionPending", "builtin_handlers"]
