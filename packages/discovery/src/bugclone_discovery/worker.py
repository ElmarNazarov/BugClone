# SPDX-License-Identifier: Apache-2.0
"""Outbox handlers for autonomous discovery (INTERFACES 1/2).

``handlers(ctx)`` returns the coroutines for ``discovery.campaign.start``,
``discovery.campaign.control`` and ``discovery.finding.reproduce``. The worker materializes the
campaign's immutable source snapshot, provisions one sandbox through ``ctx.runner_factory()``, runs
the engine with a database recorder (``bugclone_api.services.discovery``) and drives the campaign
through exactly the ``bugclone_domain.state`` transitions. Typed failures end the campaign with an
honest status (POLICY_DENIED / FAILED with remediation); unexpected errors propagate so the
dispatcher retries, and a retried start resumes from durable progress.
"""

from __future__ import annotations

import logging
import shutil
import tarfile
from collections.abc import Awaitable, Callable, Iterable, Mapping
from datetime import timedelta
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, TypeVar

from sqlalchemy import select
from sqlalchemy.orm.exc import StaleDataError

from bugclone_discovery.appmodel import LoadedApp, load_app
from bugclone_discovery.budget import BUDGET_REASONS
from bugclone_discovery.engine import CampaignResult, DiscoveryEngine, EngineConfig
from bugclone_discovery.findings import EngineFinding, Occurrence, grouping_key
from bugclone_discovery.invariants import InvariantSet
from bugclone_discovery.recorder import (
    PROBE_STRATEGY,
    Checkpoint,
    ControlSignal,
    EpisodeHandle,
    Phase,
    Progress,
    StepRecord,
)
from bugclone_discovery.sandbox import DockerSandbox, Sandbox
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import (
    ApprovalStatus,
    ApprovalType,
    CampaignStatus,
    FindingStatus,
    InvariantProvenance,
    InvariantReviewStatus,
    RunKind,
)
from bugclone_domain.errors import (
    BackendUnavailableError,
    BugCloneError,
    NotFoundError,
    PolicyDeniedError,
    ValidationFailedError,
)
from bugclone_domain.models.app import AppSourceLock
from bugclone_domain.models.common import Budgets
from bugclone_domain.models.discovery import CoverageReport, DiscoverySpec, InvariantSpec
from bugclone_domain.models.oracle import ReferenceSignature
from bugclone_domain.models.policy import ProjectPolicy

if TYPE_CHECKING:  # lazy: the orchestrator loads this module through its plug-in entry point
    from bugclone_orchestrator.context import WorkerContext

log = logging.getLogger("bugclone.discovery")

START_EVENT = "discovery.campaign.start"
CONTROL_EVENT = "discovery.campaign.control"
REPRODUCE_EVENT = "discovery.finding.reproduce"
MAX_SNAPSHOT_FILES = 20_000
MAX_SNAPSHOT_BYTES = 512 * 1024 * 1024
STALE_EPISODE_AFTER = timedelta(minutes=30)
T = TypeVar("T")
SandboxFactory = Callable[[LoadedApp, dict[str, Any]], Sandbox]


# ---------------------------------------------------------------------------------- source snapshot
def extract_snapshot(data: bytes, dest: Path) -> Path:
    """Extract a source snapshot tar: regular files and directories only, jailed below ``dest``."""
    import io

    dest.mkdir(parents=True, exist_ok=True)
    root = dest.resolve()
    total = 0
    count = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
            for member in tar:
                name = member.name.replace("\\", "/")
                parts = PurePosixPath(name).parts
                if name.startswith("/") or ".." in parts or (parts and ":" in parts[0]):
                    raise ValidationFailedError("the source snapshot contains an unsafe path")
                if not (member.isfile() or member.isdir()):
                    continue
                target = (root / Path(*[p for p in parts if p not in ("", ".")])).resolve()
                if target != root and root not in target.parents:
                    raise ValidationFailedError("the source snapshot contains an unsafe path")
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                count += 1
                total += member.size
                if count > MAX_SNAPSHOT_FILES or total > MAX_SNAPSHOT_BYTES:
                    raise ValidationFailedError("the source snapshot exceeds the discovery extraction limits")
                handle = tar.extractfile(member)
                if handle is None:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with handle, open(target, "wb") as out:
                    shutil.copyfileobj(handle, out)
    except tarfile.TarError as exc:
        raise ValidationFailedError("the source snapshot is not a readable tar archive") from exc
    from bugclone_adapter_sdk.app_manifest import find_app_manifest

    if find_app_manifest(root) is not None:
        return root
    children = [p for p in root.iterdir() if p.is_dir()]
    if len(children) == 1 and find_app_manifest(children[0]) is not None:
        return children[0]
    raise ValidationFailedError(
        "no bugclone.app.yaml at the root of the source snapshot",
        details={"remediation": "commit an app manifest (bugclone.app.yaml) at the snapshot root"},
    )


async def canonical_app_spec_hash(app: LoadedApp) -> str:
    """The AppSpec hash a reproduction run of the same snapshot computes: the app adapters' ``inspect``
    (``bugclone_adapters_apps``, installed with the orchestrator that loads this plug-in) adds its adapter
    version and notes to the manifest's AppSpec. Build egress approvals are bound to this hash, so one
    approval serves the campaign and the reproduction runs of its findings (INTERFACES 3). Without the
    app adapters the campaign's own AppSpec hash is used (no reuse across the two, never a wider grant)."""
    import asyncio
    import importlib

    from bugclone_domain.protocols import SourceRefInput

    try:
        adapters = importlib.import_module("bugclone_adapters_apps")
    except ImportError:
        return str(content_hash(app.app_spec))
    lock = app.app_spec.source
    try:
        name = await asyncio.to_thread(adapters.detect_adapter, app.root)
        spec = await adapters.get_app_adapter(name).inspect(
            SourceRefInput(
                source_id="discovery",
                snapshot_dir=str(app.root),
                commit=lock.commit,
                snapshot_sha256=lock.snapshot_sha256,
            )
        )
    except Exception as exc:  # an adapter that cannot read the snapshot: keep the campaign's own hash
        log.info("app adapter inspection unavailable for the egress scope (%s)", type(exc).__name__)
        return str(content_hash(app.app_spec))
    return str(content_hash(spec))


def build_services(app: LoadedApp) -> list[str]:
    """Services the sandbox builds from source (the scope of a build egress approval)."""
    return sorted(s.name for s in app.app_spec.services if s.build_context_ref)


def effective_invariants(
    declared: list[InvariantSpec],
    registry: list[InvariantSpec],
    selected: list[str] | None = None,
    proposed: Iterable[InvariantSpec] = (),
) -> list[InvariantSpec]:
    """The campaign's user invariants (BD-10, DT-07).

    Registry-approved versions win over a manifest declaration with the same id. Invariants committed
    in the immutable source revision keep their declared review status (they are versioned contracts
    like a test file), except ``AI_PROPOSED`` rules, which stay PROPOSED until approved through the
    registry (APPROVE_INVARIANT). ``selected`` (``DiscoverySpec.invariants``) restricts the set.

    DT-07: a campaign may run with a registry invariant that is still awaiting approval
    (``proposed``) when it names it. It runs as PROPOSED, so ``supports_strict_verification()`` is false
    and its findings stay NEEDS_ORACLE_REVIEW - never a strict defect. A name that is neither declared,
    approved nor proposed is a validation error rather than a silently weaker campaign.
    """
    by_id: dict[str, InvariantSpec] = {s.invariant_id: s for s in declared}
    for spec in declared:
        if spec.provenance == InvariantProvenance.AI_PROPOSED:
            by_id[spec.invariant_id] = spec.model_copy(update={"review_status": InvariantReviewStatus.PROPOSED})
    for spec in registry:
        current = by_id.get(spec.invariant_id)
        if (
            current is None
            or current.version <= spec.version
            or current.review_status != InvariantReviewStatus.APPROVED
        ):
            by_id[spec.invariant_id] = spec
    if selected:
        wanted = set(selected)
        pending: dict[str, InvariantSpec] = {}
        for spec in proposed:
            if spec.invariant_id not in wanted or spec.invariant_id in by_id:
                continue
            latest = pending.get(spec.invariant_id)
            if latest is None or latest.version < spec.version:
                pending[spec.invariant_id] = spec.model_copy(update={"review_status": InvariantReviewStatus.PROPOSED})
        by_id.update(pending)
        missing = sorted(wanted - set(by_id))
        if missing:
            raise ValidationFailedError(
                "the campaign names invariants that are neither declared, approved nor proposed",
                details={
                    "missing": missing[:20],
                    "remediation": "declare them in the app manifest or propose them in the invariant registry",
                },
            )
        return [by_id[i] for i in dict.fromkeys(selected)]
    return list(by_id.values())


async def proposed_invariants(session: Any, project_id: str, names: Iterable[str]) -> list[InvariantSpec]:
    """Registry invariants of ``names`` still awaiting approval (read after ``approved_invariants``
    reconciled their approvals); rejected or superseded versions are never returned."""
    from bugclone_api.db.models import InvariantSpecRecord

    wanted = sorted(set(names))
    if not wanted:
        return []
    rows = (
        await session.execute(
            select(InvariantSpecRecord.spec).where(
                InvariantSpecRecord.project_id == project_id,
                InvariantSpecRecord.invariant_id.in_(wanted),
                InvariantSpecRecord.review_status == InvariantReviewStatus.PROPOSED,
            )
        )
    ).scalars()
    return [InvariantSpec.model_validate(spec) for spec in rows]


# ---------------------------------------------------------------------------------- database recorder
class DbRecorder:
    """Persists the engine's progress through ``bugclone_api.services.discovery`` (one transaction per call)."""

    def __init__(self, database: Any, campaign_id: str, *, project_id: str, revision: str, profile: str) -> None:
        self.database = database
        self.campaign_id = campaign_id
        self.project_id = project_id
        self.revision = revision
        self.profile = profile
        self.episode_ids: dict[str, str] = {}

    async def _tx(self, fn: Callable[[Any], Awaitable[T]], attempts: int = 3) -> T:
        for attempt in range(attempts):
            try:
                async with self.database.transaction() as session:
                    return await fn(session)
            except StaleDataError:
                if attempt == attempts - 1:
                    raise
        raise AssertionError("unreachable")

    async def load_progress(self) -> Progress:
        from bugclone_api.services import discovery as svc

        async def run(session: Any) -> Progress:
            campaign = await svc.get_campaign(session, self.campaign_id)
            stored = await svc.load_progress(session, campaign)
            return Progress(
                completed_episodes=stored.completed_episodes,
                attempts=stored.attempts,
                cells=stored.cells,
                states=stored.states,
                transitions=stored.transitions,
                permissions=stored.permissions,
                actions_done=stored.actions_done,
                episodes_done=stored.episodes_done,
                elapsed_seconds=stored.elapsed_seconds,
            )

        return await self._tx(run)

    async def phase(self, phase: Phase) -> None:
        from bugclone_api.services import discovery as svc

        if phase == "exploring":
            target, allowed = CampaignStatus.EXPLORING, (CampaignStatus.PROVISIONING,)
        else:
            target, allowed = CampaignStatus.TRIAGING, (CampaignStatus.EXPLORING,)

        async def run(session: Any) -> None:
            await svc.move_campaign(session, self.campaign_id, target, allowed_from=allowed)

        await self._tx(run)

    async def episode_started(
        self, key: str, *, seed: int, strategy: str, actor_profile: str, runtime_id: str | None
    ) -> EpisodeHandle | None:
        from bugclone_api.services import discovery as svc

        async def run(session: Any) -> EpisodeHandle | None:
            episode = await svc.start_episode(
                session,
                campaign_id=self.campaign_id,
                key=key,
                seed=seed,
                actor_profile=actor_profile,
                runtime_id=runtime_id,
            )
            if episode is None:
                return None
            return EpisodeHandle(key=key, attempt=episode.attempt, seed=seed, strategy=strategy, record_id=episode.id)

        handle = await self._tx(run)
        if handle is not None and handle.record_id:
            self.episode_ids[key] = handle.record_id
        return handle

    async def step_recorded(self, episode: EpisodeHandle, record: StepRecord) -> None:
        from bugclone_api.services import discovery as svc

        states = [
            (s.state_hash, s.role, s.route, s.app_state)
            for s in {
                record.state_before.state_hash: record.state_before,
                record.state_after.state_hash: record.state_after,
            }.values()
        ]
        transitions = [
            {
                "from_state": t.from_state,
                "to_state": t.to_state,
                "role": role,
                "action_kind": t.action_kind.value,
                "action_handle": t.action_handle,
                "actor_id": t.actor_id,
                "coverage_key": key,
            }
            for t, role, key in record.transitions
        ]

        async def run(session: Any) -> None:
            await svc.record_step(
                session,
                campaign_id=self.campaign_id,
                episode_id=str(episode.record_id),
                actions=[(r.as_action(), outcome) for r, outcome in record.actions],
                states=states,
                transitions=transitions,
                http_actions=sum(1 for r, _ in record.actions if r.kind == "http"),
            )

        await self._tx(run)

    async def finding_recorded(self, finding: EngineFinding, occurrence: Occurrence, created: bool) -> None:
        from bugclone_api.services import discovery as svc

        v = finding.violation

        async def run(session: Any) -> None:
            campaign = await svc.get_campaign(session, self.campaign_id)
            await svc.record_finding(
                session,
                campaign=campaign,
                fingerprint=finding.fingerprint,
                grouping_key=grouping_key(
                    project_id=self.project_id,
                    revision=self.revision,
                    fingerprint_value=finding.fingerprint,
                    invariant=v.invariant_id,
                    version=v.invariant_version,
                    profile=self.profile,
                ),
                invariant_ref=v.invariant_id,
                invariant_version=v.invariant_version,
                status=finding.status,
                confidence=finding.confidence,
                severity=finding.severity,
                expected=v.expected,
                actual=v.actual,
                spec=finding.spec_payload(),
                episode_id=self.episode_ids.get(occurrence.episode_key),
                occurrence=occurrence.context(),
                evidence_ref=f"discovery:{self.campaign_id}/{occurrence.episode_key}#step{occurrence.step}"[:200],
            )

        await self._tx(run)

    async def episode_finished(self, episode: EpisodeHandle, *, status: str, action_count: int) -> None:
        from bugclone_api.services import discovery as svc

        async def run(session: Any) -> None:
            await svc.finish_episode(
                session,
                campaign_id=self.campaign_id,
                episode_id=str(episode.record_id),
                status=status,
                action_count=action_count,
                counts_as_episode=episode.strategy != PROBE_STRATEGY,
            )

        await self._tx(run)

    async def triaged(self, finding: EngineFinding) -> None:
        from bugclone_api.services import discovery as svc

        async def run(session: Any) -> None:
            await svc.update_finding_triage(
                session,
                campaign_id=self.campaign_id,
                fingerprint=finding.fingerprint,
                status=finding.status,
                confidence=finding.confidence,
                triage=finding.triage,
            )

        await self._tx(run)

    async def checkpoint(self, checkpoint: Checkpoint) -> None:
        await self._coverage(checkpoint.report, checkpoint.cells, checkpoint.permissions, checkpoint.states)

    async def coverage_recorded(self, report: CoverageReport) -> None:
        await self._coverage(report, set(), {}, set(), final=True)

    async def _coverage(
        self,
        report: CoverageReport,
        cells: set[str],
        permissions: dict[tuple[str, str], str],
        states: set[str],
        *,
        final: bool = False,
    ) -> None:
        from bugclone_api.services import discovery as svc

        async def run(session: Any) -> None:
            campaign = await svc.get_campaign(session, self.campaign_id)
            if final:
                previous = await svc.load_progress(session, campaign)
                cells.update(previous.cells)
                permissions.update(previous.permissions)
                states.update(previous.states)
            await svc.record_coverage(
                session, campaign=campaign, report=report, cells=cells, permissions=permissions, states=states
            )

        await self._tx(run)

    async def control(self) -> ControlSignal:
        from bugclone_api.services import discovery as svc

        async def run(session: Any) -> CampaignStatus:
            return await svc.campaign_status(session, self.campaign_id)

        status = await self._tx(run)
        if status == CampaignStatus.PAUSED:
            return "pause"
        if status in (CampaignStatus.CANCELLING, CampaignStatus.CANCELLED):
            return "cancel"
        return "continue"


# ---------------------------------------------------------------------------------- handlers
_FINAL_STATUS: dict[str, CampaignStatus] = {
    **dict.fromkeys(BUDGET_REASONS, CampaignStatus.BUDGET_EXHAUSTED),
    "infra_failure": CampaignStatus.FAILED,
    "policy_denied": CampaignStatus.POLICY_DENIED,
}


class DiscoveryWorker:
    def __init__(
        self,
        ctx: WorkerContext,
        *,
        config: EngineConfig | None = None,
        sandbox_factory: SandboxFactory | None = None,
    ) -> None:
        self.ctx = ctx
        self.config = config or EngineConfig()
        self.sandbox_factory = sandbox_factory

    # ------------------------------------------------------------------ helpers
    async def _move(self, campaign_id: str, target: CampaignStatus, reason: str | None = None) -> None:
        from bugclone_api.services import discovery as svc

        async with self.ctx.database.transaction() as session:
            await svc.move_campaign(session, campaign_id, target, stop_reason=reason)

    async def _egress_approved(self, project_id: str, app: LoadedApp, app_spec_hash: str) -> bool:
        """An approved ENABLE_DEPENDENCY_EGRESS of the project for exactly this AppSpec hash (the hash
        binds the images and build contexts; listed services must cover the app's build services):
        one approval is reused by every campaign of the same AppSpec (INTERFACES 3); a changed AppSpec
        needs a new review."""
        from bugclone_api.db.models import Approval
        from bugclone_api.services import approvals

        services = build_services(app)
        if not services:
            return False
        async with self.ctx.database.transaction() as session:
            rows = (
                await session.execute(
                    select(Approval).where(
                        Approval.project_id == project_id,
                        Approval.approval_type == ApprovalType.ENABLE_DEPENDENCY_EGRESS,
                        Approval.status == ApprovalStatus.APPROVED,
                    )
                )
            ).scalars()
            for approval in rows:
                scope = approval.scope or {}
                if (
                    approvals.effective_status(approval) == ApprovalStatus.APPROVED
                    and scope.get("spec_hash") == app_spec_hash
                    and set(services) <= set(scope.get("materials") or services)
                    and content_hash(scope) == approval.scope_hash
                ):
                    return True
        return False

    async def _request_egress(self, info: dict[str, Any], app: LoadedApp, exc: ValidationFailedError) -> None:
        """The offline image build failed: ask for ENABLE_DEPENDENCY_EGRESS bound to the AppSpec hash
        (``request_dependency_egress``: the campaign waits in WAITING_APPROVAL and is queued again on
        ``approval.decided``). Without that API function the campaign fails with a remediation."""
        from bugclone_api.services import discovery as svc

        campaign_id = info["campaign_id"]
        app_spec_hash = info["app_spec_hash"]
        services = build_services(app)
        request = getattr(svc, "request_dependency_egress", None)
        if request is None:
            await self._fail(
                campaign_id,
                ValidationFailedError(
                    "the offline image build failed; dependency downloads need an ENABLE_DEPENDENCY_EGRESS approval",
                    details={
                        "services": services,
                        "remediation": (
                            "approve ENABLE_DEPENDENCY_EGRESS for the image builds of this project "
                            f"(app_spec_hash {app_spec_hash}) and start the campaign again"
                        ),
                    },
                ),
            )
            return
        async with self.ctx.database.transaction() as session:
            campaign = await svc.get_campaign(session, campaign_id, lock=True)
            approval = await request(
                session,
                campaign,
                app_spec_hash=app_spec_hash,
                reason=f"image builds of {', '.join(services) or 'the app'} need dependency downloads (build only)",
            )
        log.info(
            "discovery campaign %s waits for build egress approval %s (%s)",
            campaign_id[:40],
            str(getattr(approval, "id", ""))[:40],
            (exc.details or {}).get("build_network"),
        )

    async def _prepare(self, campaign_id: str) -> tuple[dict[str, Any], LoadedApp, list[InvariantSpec], Path] | None:
        from bugclone_api.db.models import Artifact, Project, Source
        from bugclone_api.services import artifacts as artifact_service
        from bugclone_api.services import discovery as svc

        async with self.ctx.database.transaction() as session:
            try:
                campaign = await svc.begin_campaign(session, campaign_id)
            except NotFoundError:
                log.info("discovery campaign %s no longer exists; start event ignored", campaign_id[:40])
                return None
            if campaign is None:
                return None
            project = await session.get(Project, campaign.project_id)
            source_id = (campaign.spec_ref or "").removeprefix("source:")
            source = await session.get(Source, source_id)
            artifact = await session.get(Artifact, source.snapshot_artifact_id) if source is not None else None
            registry = await svc.approved_invariants(session, campaign.project_id)
            selected = DiscoverySpec.model_validate(campaign.spec).invariants
            proposed = await proposed_invariants(session, campaign.project_id, selected or [])
            info = {
                "campaign_id": campaign.id,
                "project_id": campaign.project_id,
                "spec": DiscoverySpec.model_validate(campaign.spec),
                "revision": campaign.immutable_revision,
                "profile": campaign.profile,
                "created_by": campaign.created_by,
                "policy": ProjectPolicy.model_validate((project.policy if project is not None else None) or {}),
                "lock": AppSourceLock(
                    commit=source.commit_sha if source is not None else None,
                    snapshot_sha256=source.snapshot_sha256 if source is not None else None,
                ),
            }
            ref = artifact_service.to_ref(artifact) if artifact is not None else None
        if ref is None:
            raise ValidationFailedError(
                "the campaign source snapshot is no longer available",
                details={"remediation": "register the source again and start a new campaign"},
            )
        workdir = Path(self.ctx.home) / "work" / "discovery" / campaign_id
        shutil.rmtree(workdir, ignore_errors=True)
        data = await self.ctx.artifacts.read_bytes(ref)
        root = extract_snapshot(data, workdir / "src")
        app = load_app(root, source=info["lock"])
        info["app_spec_hash"] = await canonical_app_spec_hash(app)
        info["egress"] = await self._egress_approved(info["project_id"], app, info["app_spec_hash"])
        invariants = effective_invariants(app.declared_invariants, registry, info["spec"].invariants, proposed)
        return info, app, invariants, workdir

    # ------------------------------------------------------------------ start
    async def start(self, payload: Mapping[str, Any]) -> None:
        campaign_id = payload.get("campaign_id")
        if not isinstance(campaign_id, str) or not campaign_id:
            raise ValidationFailedError("discovery.campaign.start requires campaign_id")
        workdir: Path | None = None
        try:
            try:
                prepared = await self._prepare(campaign_id)
            except BugCloneError as exc:
                await self._fail(campaign_id, exc)
                return
            if prepared is None:
                return
            info, app, invariants, workdir = prepared
            runner: Any = None
            if self.sandbox_factory is None:
                try:
                    runner = self.ctx.runner_factory()
                except BackendUnavailableError as exc:
                    await self._fail(campaign_id, exc)
                    return
            result = await self._run(info, app, invariants, runner, workdir)
            await self._finish(info, result)
        finally:
            if workdir is not None:
                shutil.rmtree(workdir, ignore_errors=True)

    async def _run(
        self, info: dict[str, Any], app: LoadedApp, invariants: list[InvariantSpec], runner: Any, workdir: Path
    ) -> CampaignResult | None:
        spec: DiscoverySpec = info["spec"]
        from bugclone_domain.enums import DiscoveryCapability

        invariant_set = InvariantSet.build(
            invariants,
            app.model,
            app.dataset_schema,
            store_enabled=DiscoveryCapability.STORE_OBSERVATION in spec.allowed_capabilities,
        )
        sandbox: Sandbox
        if self.sandbox_factory is not None:
            sandbox = self.sandbox_factory(app, info)
        else:
            sandbox = DockerSandbox(
                runner=runner,
                app=app,
                project_id=info["project_id"],
                campaign_id=info["campaign_id"],
                policy=info["policy"],
                snapshot_dir=app.root,
                holder=f"discovery:{self.ctx.executor_id}"[:100],
                allow_build_egress=bool(info["egress"]),
            )
        recorder = DbRecorder(
            self.ctx.database,
            info["campaign_id"],
            project_id=info["project_id"],
            revision=info["revision"],
            profile=info["profile"],
        )
        engine = DiscoveryEngine(
            campaign_id=info["campaign_id"],
            model=app.model,
            spec=spec,
            invariants=invariant_set,
            sandbox=sandbox,
            recorder=recorder,
            config=self.config,
        )
        try:
            return await engine.run()
        except ValidationFailedError as exc:
            if (exc.details or {}).get("build_network") == "none" and not info["egress"]:
                await self._request_egress(info, app, exc)
                return None
            await self._fail(info["campaign_id"], exc)
            return None
        except PolicyDeniedError as exc:
            await self._move(info["campaign_id"], CampaignStatus.POLICY_DENIED, f"policy denied: {exc.message}")
            return None
        except BugCloneError as exc:
            await self._fail(info["campaign_id"], exc)
            return None

    async def _fail(self, campaign_id: str, exc: BugCloneError) -> None:
        remediation = (exc.details or {}).get("remediation") if isinstance(exc.details, dict) else None
        reason = f"{exc.code}: {exc.message}" + (f" (remediation: {remediation})" if remediation else "")
        target = CampaignStatus.POLICY_DENIED if isinstance(exc, PolicyDeniedError) else CampaignStatus.FAILED
        log.warning("discovery campaign %s ended: %s", campaign_id, exc.code)
        await self._move(campaign_id, target, reason)

    async def _finish(self, info: dict[str, Any], result: CampaignResult | None) -> None:
        if result is None:
            return
        campaign_id = info["campaign_id"]
        reason = result.stop_reason
        if reason == "paused":
            return
        if reason == "cancelled":
            await self._move(campaign_id, CampaignStatus.CANCELLED, "cancelled by request")
            return
        if reason in _FINAL_STATUS:
            await self._move(campaign_id, _FINAL_STATUS[reason], f"stopped: {reason}")
            if reason in BUDGET_REASONS:
                await self._handoffs(info, result)
            return
        from bugclone_api.services import discovery as svc

        async with self.ctx.database.transaction() as session:
            campaign = await svc.move_campaign(
                session, campaign_id, CampaignStatus.TRIAGING, allowed_from=(CampaignStatus.EXPLORING,)
            )
            if campaign.status == CampaignStatus.TRIAGING:
                await svc.move_campaign(session, campaign_id, CampaignStatus.VERIFYING)
        await self._handoffs(info, result)
        async with self.ctx.database.transaction() as session:
            await svc.move_campaign(
                session,
                campaign_id,
                CampaignStatus.COMPLETED,
                stop_reason="completed",
                allowed_from=(CampaignStatus.VERIFYING,),
            )

    async def _handoffs(self, info: dict[str, Any], result: CampaignResult) -> None:
        """Auto-handoff of strict candidates whose replay matched (case + reviewed plan, BD-17)."""
        from bugclone_api.db.models import DiscoveryFinding, Project
        from bugclone_api.ports import load_default_ports
        from bugclone_api.services import discovery as svc

        eligible = [
            f
            for f in result.findings
            if f.status == FindingStatus.CANDIDATE
            and f.confidence == "strict"
            and f.triage.get("outcome") == "MATCHED_FAILURE"
        ]
        if not eligible:
            return
        redactor = load_default_ports(self.ctx.settings).redact_text
        ttl = int(getattr(self.ctx.settings, "approval_ttl_seconds", 3600))
        for finding in eligible:
            try:
                async with self.ctx.database.transaction() as session:
                    row = (
                        await session.execute(
                            select(DiscoveryFinding).where(
                                DiscoveryFinding.campaign_id == info["campaign_id"],
                                DiscoveryFinding.fingerprint == finding.fingerprint,
                            )
                        )
                    ).scalar_one_or_none()
                    project = await session.get(Project, info["project_id"])
                    if row is None or project is None:
                        continue
                    handoff = await svc.reproduce_finding(
                        session,
                        row,
                        project=project,
                        requested_by=info["created_by"],
                        idempotency_key=f"auto:{row.id}",
                        approval_ttl_seconds=ttl,
                        redactor=redactor,
                    )
                    finding_id, case_id = row.id, handoff.case_id
                # Enqueue the verification run before the campaign reports COMPLETED, so that a client
                # that sees COMPLETED finds it (the outbox event that follows is idempotent).
                await self.reproduce({"finding_id": finding_id, "case_id": case_id})
            except BugCloneError as exc:
                log.info("discovery handoff skipped for %s: %s", finding.fingerprint[:23], exc.code)

    # ------------------------------------------------------------------ control
    async def control(self, payload: Mapping[str, Any]) -> None:
        from bugclone_api.services import discovery as svc

        campaign_id = payload.get("campaign_id")
        action = payload.get("action")
        if not isinstance(campaign_id, str) or action not in ("pause", "resume", "cancel"):
            raise ValidationFailedError("discovery.campaign.control requires campaign_id and a valid action")
        if action == "resume":
            async with self.ctx.database.transaction() as session:
                status = await svc.campaign_status(session, campaign_id)
            if status == CampaignStatus.QUEUED:
                await self.start({"campaign_id": campaign_id})
            return
        if action == "cancel":
            async with self.ctx.database.transaction() as session:
                status = await svc.campaign_status(session, campaign_id)
                if status != CampaignStatus.CANCELLING:
                    return
                running, stale = await svc.running_episodes(session, campaign_id, stale_after=STALE_EPISODE_AFTER)
                if running == stale:
                    await svc.move_campaign(
                        session, campaign_id, CampaignStatus.CANCELLED, stop_reason="cancelled by request"
                    )
        # pause: the running engine observes PAUSED between steps; nothing else to do

    # ------------------------------------------------------------------ reproduce
    async def reproduce(self, payload: Mapping[str, Any]) -> None:
        finding_id = payload.get("finding_id")
        case_id = payload.get("case_id")
        if not isinstance(finding_id, str) or not isinstance(case_id, str):
            raise ValidationFailedError("discovery.finding.reproduce requires finding_id and case_id")

        async def enqueue() -> dict[str, Any]:
            return await self._enqueue_verification(finding_id, case_id)

        await self.ctx.activity(None, f"discovery-reproduce:{finding_id}", enqueue, scope=f"finding:{finding_id}")

    async def _enqueue_verification(self, finding_id: str, case_id: str) -> dict[str, Any]:
        from bugclone_api.db.models import Case
        from bugclone_api.services import discovery as svc
        from bugclone_api.services import runs

        async with self.ctx.database.transaction() as session:
            finding = await svc.get_finding(session, finding_id)
            case = await session.get(Case, case_id)
            reproduction = (finding.spec or {}).get("reproduction") or {}
            if case is None or finding.case_id != case_id or not reproduction.get("plan_record_id"):
                raise ValidationFailedError("the finding has no reproduction handoff for this case")
            result = await runs.enqueue(
                session,
                project_id=case.project_id,
                case_id=case.id,
                created_by=str(reproduction.get("requested_by") or case.created_by),
                kind=RunKind.DISCOVERY_VERIFY,
                idempotency_key=f"discovery-finding:{finding.id}",
                params={
                    "plan_id": reproduction["plan_record_id"],
                    "finding_id": finding.id,
                    "campaign_id": finding.campaign_id,
                    "source_id": case.source_id,
                    "reason": "verify a discovery finding",
                },
                profile=case.run_profile,
                data_mode=case.data_mode,
                budgets=Budgets.model_validate(case.budgets or {}),
                source_id=case.source_id,
                plan_id=reproduction["plan_record_id"],
            )
            reference = ((finding.spec or {}).get("triage") or {}).get("reference_signature")
            if result.created and isinstance(reference, dict):
                await runs.record_reference_signature(
                    session, result.run.id, ReferenceSignature.model_validate(reference)
                )
            await svc.record_reproduction_run(session, finding, result.run.id)
            return {"run_id": result.run.id, "created": result.created}


def handlers(ctx: WorkerContext) -> dict[str, Callable[[dict[str, Any]], Awaitable[None]]]:
    """Entry point ``bugclone.worker_handlers: discovery`` (INTERFACES 1/2)."""
    worker = DiscoveryWorker(ctx)
    return {START_EVENT: worker.start, CONTROL_EVENT: worker.control, REPRODUCE_EVENT: worker.reproduce}
