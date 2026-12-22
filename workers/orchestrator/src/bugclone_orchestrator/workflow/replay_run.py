# SPDX-License-Identifier: Apache-2.0
"""Queued REPLAY and VERIFY_FIX runs (API ``/capsules/{id}/replay`` and ``/verify-fix``).

Both reuse the capsule replay core of :mod:`bugclone_orchestrator.replay` with worker semantics:
sandboxes are tracked by :class:`SandboxManager`, every evaluation is an activity with a logical key
and recorded as an oracle run, build egress needs a human ENABLE_DEPENDENCY_EGRESS approval (the run
waits in WAITING_APPROVAL), and the verdict is recorded through ``services.runs.set_outcome``.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any

from bugclone_api.db.models import Artifact, Capsule, Run, RunSpec, Source
from bugclone_api.services import runs
from bugclone_api.services.artifacts import to_ref
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ApprovalType, RunStatus, Stage, Verdict
from bugclone_domain.errors import ConflictError, NotFoundError, PolicyDeniedError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import ApprovedLaunchManifest, AppSpec, RuntimeRef
from bugclone_domain.models.oracle import VerificationSummary
from bugclone_oracle import is_strict_match, negative_control_status
from bugclone_orchestrator.replay import (
    CapsuleBundle,
    ReplayRuntime,
    _verify_fix,
    open_capsule,
    replay_app,
    resolve_source,
    run_bundle,
    summarize_replay,
)
from bugclone_orchestrator.runstate import RunHandle
from bugclone_orchestrator.sandbox import SandboxManager
from bugclone_orchestrator.signals import RetryLater
from bugclone_orchestrator.signing import public_key
from bugclone_orchestrator.snapshots import SnapshotCheckout, materialize_source
from bugclone_orchestrator.workflow.gates import egress_scope, is_approved, scoped_gate
from bugclone_orchestrator.workflow.inputs import RunInputs, SourceView, inspect_app, load_inputs
from bugclone_orchestrator.workflow.reproduce import STATUS_ORDER
from bugclone_orchestrator.workflow.target import BuildNeedsEgress, provision


class CapsuleRunWorkflow:
    """Shared plumbing of REPLAY and VERIFY_FIX runs."""

    stage = Stage.REPLAY

    def __init__(self, ctx: Any, handle: RunHandle) -> None:
        self.ctx = ctx
        self.handle = handle
        self.run_id = handle.run_id
        self.inputs: RunInputs | None = None
        self.sandboxes: SandboxManager | None = None
        self.jail: Path | None = None
        self.principal_id: str | None = None

    async def advance(self, target: RunStatus, reason: str) -> None:
        view = await self.handle.view()
        current = STATUS_ORDER.get(view.status)
        if current is None:
            return
        if view.status in (RunStatus.QUEUED, RunStatus.RETRYING) or current < STATUS_ORDER[target]:
            await self.handle.transition(target, reason=reason)

    async def cleanup(self, *, reason: str) -> None:
        if self.sandboxes is not None:
            await self.sandboxes.cleanup_all(reason=reason)
        if self.jail is not None:
            shutil.rmtree(self.jail, ignore_errors=True)
            self.jail = None

    # ------------------------------------------------------------------ capsule + sources
    async def load_bundle(self) -> tuple[CapsuleBundle, str]:
        assert self.inputs is not None
        params = self.inputs.params
        capsule_id = params.get("capsule_id") or self.inputs.run.capsule_id
        if not capsule_id:
            raise ValidationFailedError("the run does not reference a capsule")
        async with self.ctx.database.session() as session:
            capsule = await session.get(Capsule, capsule_id)
            if capsule is None or capsule.project_id != self.inputs.project_id:
                raise NotFoundError("capsule not found")
            if capsule.revoked_at is not None:
                raise PolicyDeniedError("the capsule was revoked")
            if capsule.capsule_artifact_id is None:
                raise ConflictError("the capsule has not been built yet")
            artifact = await session.get(Artifact, capsule.capsule_artifact_id)
            if artifact is None:
                raise NotFoundError("capsule archive not found")
            ref = to_ref(artifact)
            expected = params.get("manifest_hash") or capsule.manifest_hash
            origin_run_id = capsule.run_id
        self.jail = self.ctx.home / "tmp" / f"run-{self.run_id}-{new_id()}"
        self.jail.mkdir(parents=True, exist_ok=True)
        bcz = self.jail / "capsule.bcz"
        await self.ctx.artifacts.copy_to_path(ref, bcz)
        pub = public_key(self.ctx.home)
        bundle = await asyncio.to_thread(
            open_capsule,
            bcz,
            self.jail,
            public_key_pem=pub,
            require_signature=pub is not None,
            expected_manifest_hash=expected,
        )
        return bundle, origin_run_id

    async def source_checkout(self, source_id: str | None) -> SnapshotCheckout | None:
        if not source_id:
            return None
        async with self.ctx.database.session() as session:
            row = await session.get(Source, source_id)
            if row is None or row.project_id != (self.inputs.project_id if self.inputs else None):
                raise NotFoundError("source not found")
            view = SourceView(
                id=row.id,
                kind=row.kind,
                commit_sha=row.commit_sha,
                subdir=row.subdir,
                snapshot_artifact_id=row.snapshot_artifact_id,
                snapshot_sha256=row.snapshot_sha256,
                adapter_id=row.adapter_id,
                repo_uri_redacted=row.repo_uri_redacted,
                license_note=row.license_note,
            )
        return await materialize_source(self.ctx, view)

    async def original_source_id(self, origin_run_id: str) -> str | None:
        async with self.ctx.database.session() as session:
            run = await session.get(Run, origin_run_id)
            if run is None:
                return None
            spec = await session.get(RunSpec, run.run_spec_id)
            if spec is None:
                return None
            return spec.source_id or (spec.params or {}).get("source_id")

    # ------------------------------------------------------------------ runtime
    def runtime(self, label: str) -> ReplayRuntime:
        assert self.inputs is not None
        if self.sandboxes is None:
            self.sandboxes = SandboxManager(self.ctx, self.run_id, self.ctx.runner())
        sandboxes = self.sandboxes
        inputs = self.inputs

        async def grants(app: AppSpec) -> set[ApprovalType]:
            scope = egress_scope(
                project_id=inputs.project_id,
                case_id=inputs.case_id,
                app_spec_hash=content_hash(app),
                services=[s.name for s in app.services if s.build_context_ref],
            )
            if scope.materials and await is_approved(self.ctx, scope) is not None:
                return {ApprovalType.ENABLE_DEPENDENCY_EGRESS}
            return set()

        async def acquire(approved: ApprovedLaunchManifest, app_dir: Path) -> RuntimeRef:
            try:
                return await provision(
                    self.ctx,
                    sandboxes,
                    manifest=approved.manifest,
                    approval_id=approved.approval_id,
                    scope_hash=approved.scope_hash,
                    app_dir=app_dir,
                )
            except BuildNeedsEgress as need:
                assert self.principal_id is not None
                scope = egress_scope(
                    project_id=inputs.project_id,
                    case_id=inputs.case_id,
                    app_spec_hash=need.app_spec_hash or approved.manifest.app_spec_hash,
                    services=need.services,
                )
                await scoped_gate(
                    self.ctx,
                    scope=scope,
                    requested_by=self.principal_id,
                    reason=f"{label}: the image build needs to download dependencies (build step only)",
                )
                raise RetryLater("dependency egress was approved meanwhile; provisioning again") from None

        async def release(runtime_id: str) -> None:
            await sandboxes.cleanup(runtime_id, reason=f"{label}_finished")

        async def ready() -> None:
            await self.advance(RunStatus.VERIFYING, f"{label}: running the capsule oracle")

        async def checkpoint() -> None:
            await self.handle.checkpoint()
            if sandboxes.held:
                await sandboxes.renew_all()

        return ReplayRuntime(
            ctx=self.ctx,
            run_id=self.run_id,
            runner=sandboxes.runner,
            acquire=acquire,
            release=release,
            grants=grants,
            checkpoint=checkpoint,
            on_ready=ready,
            record=True,
        )

    async def complete(self, *, verdict: Verdict, report: dict[str, Any], **outcome: Any) -> None:
        payload = json.loads(json.dumps(report, default=str))
        async with self.ctx.database.transaction() as session:
            await runs.set_outcome(session, self.run_id, verdict=verdict, report=payload, **outcome)
        await self.handle.transition(RunStatus.COMPLETED, reason=f"verdict {verdict.value}")


class ReplayRunWorkflow(CapsuleRunWorkflow):
    stage = Stage.REPLAY

    async def execute(self) -> None:
        self.inputs = await load_inputs(self.ctx, self.run_id)
        self.principal_id = await self.ctx.service_principal_id()
        await self.advance(RunStatus.PROVISIONING, "replaying the capsule")
        await self.handle.stage(Stage.REPLAY)
        bundle, _origin = await self.load_bundle()
        assert self.jail is not None
        checkout = await self.source_checkout(self.inputs.params.get("source_id"))
        if checkout is not None:
            app_dir, source_desc = checkout.app_dir, "registered-source"
        else:
            found, source_desc, _ = await asyncio.to_thread(
                resolve_source, bundle, None, home=self.ctx.home, jail=self.jail
            )
            if found is None:
                raise ValidationFailedError(
                    "the capsule references its source and no snapshot of it is available",
                    details={"remediation": "start the replay with an approved source_id"},
                )
            app_dir = found
        requested = self.inputs.params.get("repetitions")
        reps = max(int(requested or bundle.oracle.repetitions), 3)
        app = replay_app(bundle.app_spec, self.inputs.run.profile)
        results, negative = await run_bundle(
            self.runtime("replay"),
            bundle,
            app=app,
            app_dir=app_dir,
            project_id=self.inputs.project_id,
            policy=self.inputs.policy,
            repetitions=reps,
            key_prefix="replay",
            with_negative=True,
        )
        summary = summarize_replay(bundle, results, negative, reps)
        await self.complete(
            verdict=summary.verdict,
            verification=summary,
            reference_signature=bundle.reference,
            report={
                "capsule_id": bundle.manifest.capsule_id,
                "manifest_hash": bundle.manifest_hash,
                "capsule_verdict": bundle.manifest.verdict.value,
                "matches_capsule": summary.verdict == bundle.manifest.verdict,
                "signature_verified": bundle.signature_verified,
                "source": source_desc,
                "repetitions": reps,
            },
        )


class FixRunWorkflow(CapsuleRunWorkflow):
    stage = Stage.FIX_COMPARE

    async def execute(self) -> None:
        self.inputs = await load_inputs(self.ctx, self.run_id)
        self.principal_id = await self.ctx.service_principal_id()
        await self.advance(RunStatus.PROVISIONING, "verifying a fix against the capsule")
        await self.handle.stage(Stage.FIX_COMPARE)
        bundle, origin_run_id = await self.load_bundle()
        assert self.jail is not None
        patched = await self.source_checkout(self.inputs.params.get("source_id"))
        if patched is None:
            raise ValidationFailedError("fix verification needs the patched source (source_id)")
        baseline = await self.source_checkout(await self.original_source_id(origin_run_id))
        baseline_dir = baseline.app_dir if baseline is not None else None
        if baseline_dir is None:
            found, _, _ = await asyncio.to_thread(resolve_source, bundle, None, home=self.ctx.home, jail=self.jail)
            baseline_dir = found
        reps = max(int(self.inputs.params.get("repetitions") or bundle.oracle.repetitions), 3)
        outcome = await _verify_fix(
            self.ctx,
            None,
            bundle,
            baseline_dir=baseline_dir,
            patched_dir=patched.app_dir,
            profile=self.inputs.run.profile,
            granted=set(),
            repetitions=reps,
            inspect=inspect_app,
            runtime_factory=self.runtime,
            policy=self.inputs.policy,
        )
        report, verification = fix_run_record(outcome)
        report.update(
            capsule_id=bundle.manifest.capsule_id,
            manifest_hash=bundle.manifest_hash,
            patched_snapshot_sha256=patched.snapshot_sha256,
        )
        await self.complete(
            verdict=Verdict.NOT_EVALUATED, fix_verdict=outcome["verdict"], verification=verification, report=report
        )


def fix_run_record(outcome: dict[str, Any]) -> tuple[dict[str, Any], VerificationSummary]:
    """Report and verification summary of a VERIFY_FIX run (Master §7.7, FR-26, FP-17).

    The fix verdict and its reasons come only from :func:`bugclone_oracle.explain_fix_verdict`; the
    report's ``summary`` and ``verification.reasons`` repeat them so ``GET /runs/{id}/report`` (API, CLI,
    SDK, Web UI) explains each verdict. ``verification`` describes the runs on the patch: how many still
    match the reference failure, their outcomes and the patch's negative control. The reproduction
    verdict of a fix run stays ``NOT_EVALUATED``.
    """
    on_patch = list(outcome["on_patch"])
    control = outcome["patch_control"]
    reasons = [str(reason) for reason in outcome["reasons"]]
    verdict = outcome["verdict"].value
    control_status, _ = negative_control_status(control)
    total = len(on_patch)
    verification = VerificationSummary(
        matched_replays=sum(1 for result in on_patch if is_strict_match(result)),
        total_replays=total,
        negative_control=control_status,
        outcomes=[result.outcome for result in on_patch],
        verdict=Verdict.NOT_EVALUATED,
        reasons=reasons,
    )
    report: dict[str, Any] = {
        "summary": f"Fix verdict {verdict}: " + "; ".join(reasons),
        "fix_verdict": verdict,
        "reasons": reasons,
        "baseline_still_fails": outcome["baseline_still_fails"],
        "on_patch": [result.outcome.value for result in on_patch],
        "patch_control": control.outcome.value if control else "NOT_RUN",
        "limitations": list(outcome["limitations"]),
        "repetitions": outcome.get("repetitions", total),
    }
    return report, verification


__all__ = ["CapsuleRunWorkflow", "FixRunWorkflow", "ReplayRunWorkflow", "fix_run_record"]
