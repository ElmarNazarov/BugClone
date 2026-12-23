# SPDX-License-Identifier: Apache-2.0
"""Experiments on a reproduced case (Master §11, §19.4 ``ExperimentResult``, FP-07, FP-11, FP-14, FP-15, BD-13).

``experiment.start`` runs the attempts and reports them through ``services.experiments``;
``experiment.cancel`` stops them cooperatively (checked before every attempt and between arms).

Every kind repeats the case's verified oracle plan - the signed capsule of its latest packaged
reproduction - with a fresh database reset and fixture load per attempt, judged strictly by the oracle
against the capsule's reference signature. Verdicts come only from the verification gate
(``bugclone_oracle.aggregate_verification``), never from statistics or model output.

* **flaky_repeat** - ``attempts`` strict attempts plus the negative control; the match rate and its
  Wilson 95 % interval are reported next to the strict verdict. Infrastructure outcomes are kept but
  excluded from the rate.
* **fault_injection** - the same attempts with an FP-14 fault proxy in front of
  ``FaultProfile.target_service`` (``DockerRunner.attach_fault_proxy``); the negative control runs
  under the same faults. Every proxy decision is a ``FaultEvent``: per-attempt counts are stored with
  each attempt, the ``bugclone.fault-events.v1`` log becomes an artifact (``fault_events_artifact_id``)
  and ``parameters.scenarios`` reports, per scenario, the attempts it acted in and how many of them
  matched.
* **cross_browser** - one arm per listed engine: the verified plan's UI actions run in that engine.
  Engines are probed first (exact versions, ``DockerRunner.browser_engines``); an engine that cannot run
  is a blocked arm naming the image and the reason. Arms are judged separately; the experiment's strict
  verdict is the arm of the engine the verified plan used, and ``parameters.engine_specific`` reports a
  failure that reproduces on some engines and not on others.
* **event_order** - the capsule's event plans (FP-11) with seeded permutations of their delivery steps
  (``publish``/``redeliver`` between barrier steps; a redelivery never precedes its publish). Odd
  attempts replay the recorded order (the baseline arm, with the negative control), even attempts a
  permutation; each distinct order is its own arm.
* **differential** - the baseline revision (``baseline_ref`` or the case's) and ``variant_ref`` with the
  identical AppSpec, fixtures and profile (BD-13), one sandbox per arm. Without ``variant_ref`` there is
  nothing to compare: the experiment ends FAILED / NOT_EVALUATED.
* **version_variant** - the baseline and one arm per ``<service>=<image>`` variant. A variant launch
  needs its own LAUNCH_PLAN approval (requested here; the arm is blocked until a human approves it).

``attempts`` is the experiment's total budget (the API numbers attempts 1..attempts): comparative kinds
split it across their runnable arms, so an arm needs at least three definite attempts to reach a
verified verdict. A kind that cannot run on this worker ends FAILED with ``strict_verdict =
NOT_EVALUATED`` and the exact missing capability and remediation in ``blocked_reasons``.

Durability: an attempt is recorded once (``record_attempt`` is idempotent per attempt number) with its
arm; a redelivered start message skips recorded attempts and continues.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import random
import shutil
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import select

from bugclone_api.db.models import Artifact, Capsule, Run, RunSpec, Source
from bugclone_api.services import experiments as experiment_service
from bugclone_api.services.artifacts import to_ref
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import (
    ApprovalType,
    ArtifactRole,
    DataClassification,
    OracleOutcome,
    RunKind,
    RunStatus,
    Verdict,
)
from bugclone_domain.errors import (
    BugCloneError,
    NotFoundError,
    PolicyDeniedError,
    UnsupportedError,
    ValidationFailedError,
)
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import ApprovedLaunchManifest, AppSpec
from bugclone_domain.models.approvals import ApprovalScope
from bugclone_domain.models.oracle import EventAction, FailureSignature, OracleResult, OracleSpec, UiAction
from bugclone_domain.models.platform import (
    AttemptSummary,
    EventPlan,
    EventPlanBinding,
    EventStep,
    ExperimentResult,
    ExperimentVariantResult,
)
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_domain.state import RUN_TERMINAL
from bugclone_oracle import INFRA_OUTCOMES, aggregate_verification, is_strict_match
from bugclone_orchestrator.evaluation import Evaluator
from bugclone_orchestrator.logs import get_logger
from bugclone_orchestrator.replay import (
    CapsuleBundle,
    StandaloneContext,
    open_capsule,
    replay_app,
    resolve_source,
    standalone_runtime,
)
from bugclone_orchestrator.signals import WaitForApproval
from bugclone_orchestrator.signing import public_key
from bugclone_orchestrator.snapshots import materialize_source
from bugclone_orchestrator.workflow.gates import egress_scope, is_approved, scoped_gate
from bugclone_orchestrator.workflow.inputs import SourceView
from bugclone_orchestrator.workflow.target import (
    BuildNeedsEgress,
    CompiledOracle,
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
KINDS = frozenset(
    {"flaky_repeat", "fault_injection", "cross_browser", "event_order", "differential", "version_variant"}
)
REPRODUCED = frozenset({Verdict.VERIFIED_REPRODUCTION.value, Verdict.SYMPTOM_REPRODUCED.value})
Z_95 = 1.959963984540054
FAULT_EVENTS_MEDIA_TYPE = "application/json"
MOVABLE_EVENT_ACTIONS = frozenset({"publish", "redeliver"})
MAX_PERMUTATION_TRIES = 16
REQUIRED_MATCHES = 3
ArmKind = Literal["baseline", "browser", "revision", "variant"]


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


# ------------------------------------------------------------------------------------------ pure helpers
def allocate_attempts(attempts: int, arms: Sequence[str], *, recorded: dict[int, str] | None = None) -> dict[int, str]:
    """Attempt number -> arm. Recorded attempts keep their arm; the others are split into contiguous
    blocks over ``arms`` (earlier arms get the remainder), so an arm runs in one sandbox."""
    recorded = dict(recorded or {})
    plan = {n: arm for n, arm in recorded.items() if 1 <= n <= attempts}
    free = [n for n in range(1, attempts + 1) if n not in plan]
    if not arms:
        return plan
    base, extra = divmod(len(free), len(arms))
    cursor = 0
    for index, arm in enumerate(arms):
        size = base + (1 if index < extra else 0)
        for n in free[cursor : cursor + size]:
            plan[n] = arm
        cursor += size
    return plan


def ui_actions(spec: OracleSpec) -> list[UiAction]:
    return [a for phase in (spec.setup, spec.actions, spec.observe) for a in phase if isinstance(a, UiAction)]


def event_actions(spec: OracleSpec) -> list[EventAction]:
    return [a for phase in (spec.setup, spec.actions, spec.observe) for a in phase if isinstance(a, EventAction)]


def with_browser(spec: OracleSpec, browser: str) -> OracleSpec:
    """The oracle with every UI action running in ``browser`` (all other fields unchanged)."""

    def swap(actions: list[Any]) -> list[Any]:
        return [a.model_copy(update={"browser": browser}) if isinstance(a, UiAction) else a for a in actions]

    return spec.model_copy(
        update={"setup": swap(spec.setup), "actions": swap(spec.actions), "observe": swap(spec.observe)}
    )


def derived_seed(experiment_id: str, attempt: int) -> int:
    digest = hashlib.sha256(f"{experiment_id}:{attempt}".encode()).digest()
    return int.from_bytes(digest[:8], "big") >> 1


def _movable_blocks(steps: Sequence[EventStep]) -> list[list[int]]:
    blocks: list[list[int]] = [[]]
    for index, step in enumerate(steps):
        if step.action in MOVABLE_EVENT_ACTIONS:
            blocks[-1].append(index)
        elif blocks[-1]:
            blocks.append([])
    return [b for b in blocks if len(b) > 1]


def reorderable(plan: EventPlan) -> bool:
    """Whether at least two delivery steps share a block between barrier steps."""
    return bool(_movable_blocks(plan.steps))


def permute_event_plan(plan: EventPlan, rng: random.Random) -> EventPlan:
    """A seeded order of the plan's delivery steps.

    ``publish`` and ``redeliver`` steps are shuffled within each run between barrier steps (``expect``,
    ``delay``, ``drop``, ``reorder``, ``restart_consumer`` keep their place); a ``redeliver`` stays after
    the ``publish`` of the same channel and key."""
    steps = list(plan.steps)
    ordered: list[EventStep] = []
    published: set[tuple[str, str | None]] = set()
    block: list[EventStep] = []

    def flush() -> None:
        pending = list(block)
        while pending:
            ready = [
                s for s in pending if s.action != "redeliver" or (s.channel, s.key) in published or not _has_publish(s)
            ]
            pick = ready[rng.randrange(len(ready))] if ready else pending[0]
            pending.remove(pick)
            if pick.action == "publish":
                published.add((pick.channel, pick.key))
            ordered.append(pick)
        block.clear()

    def _has_publish(step: EventStep) -> bool:
        return any(s.action == "publish" and (s.channel, s.key) == (step.channel, step.key) for s in block)

    for step in steps:
        if step.action in MOVABLE_EVENT_ACTIONS:
            block.append(step)
            continue
        flush()
        ordered.append(step)
    flush()
    return plan.model_copy(update={"steps": ordered})


def event_order(bindings: dict[str, EventPlanBinding]) -> dict[str, list[str]]:
    return {ref: [s.step_id for s in binding.plan.steps] for ref, binding in sorted(bindings.items())}


def order_violations(binding: EventPlanBinding) -> list[str]:
    """``expected_partial_order`` pairs the delivered order puts the other way round."""
    position = {s.step_id: i for i, s in enumerate(binding.plan.steps)}
    out = []
    for first, then in binding.plan.expected_partial_order:
        if first in position and then in position and position[first] > position[then]:
            out.append(f"{binding.plan.plan_id}:{first}>{then}")
    return out


def variant_app(app: AppSpec, variant: str) -> AppSpec:
    """The AppSpec with one service's image replaced (``<service>=<image>``); the service is no longer
    built from source."""
    service, _, image = variant.partition("=")
    names = [s.name for s in app.services]
    if service not in names:
        raise ValidationFailedError(
            f"variant service {service!r} is not part of the application", details={"services": names}
        )
    services = [
        s.model_copy(update={"image": image, "build_context_ref": None, "dockerfile": None}) if s.name == service else s
        for s in app.services
    ]
    document = {**app.model_dump(mode="json"), "services": [s.model_dump(mode="json") for s in services]}
    return AppSpec.model_validate(document)


def variant_launch_scope(*, project_id: str, case_id: str, app: AppSpec, variant: str) -> ApprovalScope:
    """LAUNCH_PLAN scope of one version_variant arm: the variant AppSpec in the local sandbox."""
    return ApprovalScope(
        approval_type=ApprovalType.LAUNCH_PLAN,
        project_id=project_id,
        case_id=case_id,
        spec_hash=content_hash(app),
        action="launch_version_variant",
        materials=[variant],
        destinations=["local-sandbox"],
        expected_effect=f"run the case's verified plan with {variant} in the local sandbox",
    )


def _reasons(exc: BugCloneError) -> list[str]:
    reasons = [f"{exc.code.value if exc.code else 'ERROR'}: {exc.message}"]
    details = exc.details if isinstance(exc.details, dict) else {}
    if details.get("remediation"):
        reasons.append(f"remediation: {details['remediation']}")
    return reasons


# ------------------------------------------------------------------------------------------ state
class ExperimentCancelled(Exception):
    """The experiment was cancelled between attempts."""


class ExperimentBlocked(Exception):
    """The experiment (or its setup) cannot run here; the reasons name the missing capability."""

    def __init__(self, reasons: list[str], status: RunStatus = RunStatus.FAILED) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons
        self.status = status

    @classmethod
    def of(cls, exc: BugCloneError) -> ExperimentBlocked:
        status = RunStatus.POLICY_DENIED if isinstance(exc, PolicyDeniedError) else RunStatus.FAILED
        return cls(_reasons(exc), status)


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
    project_id: str = ""
    case_id: str = ""
    profile: Any = None


@dataclass
class Arm:
    """One judged arm: the oracle, application and source it runs, or why it cannot run."""

    name: str
    kind: ArmKind
    oracle: CompiledOracle
    app: AppSpec
    app_dir: Path
    ref: str | None = None
    negative_oracle: OracleSpec | None = None
    event_plans: dict[str, EventPlanBinding] | None = None
    profile: dict[str, Any] = field(default_factory=dict)
    granted: set[ApprovalType] = field(default_factory=set)
    blocked: list[str] = field(default_factory=list)
    with_negative: bool = True


@dataclass
class ArmRun:
    results: dict[int, OracleResult] = field(default_factory=dict)
    negative: OracleResult | None = None
    evaluations: int = 0
    blocked: list[str] = field(default_factory=list)
    ran: bool = False


class SessionHooks:
    """Per-sandbox extension points of an arm (fault proxies, event orders)."""

    async def opened(self, runner: Any, runtime_id: str) -> None:
        return None

    def evaluator(self, base: Evaluator, attempt: int) -> Evaluator:
        return base

    async def before(self, attempt: int) -> None:
        return None

    async def after(self, attempt: int) -> dict[str, Any]:
        return {}

    async def closing(self) -> None:
        return None


class FaultHooks(SessionHooks):
    """Attach the FP-14 proxy after provisioning, mark attempts, count events, keep the final log."""

    def __init__(self, profile: Any) -> None:
        self.profile = profile
        self.handle: Any = None
        self.log: Any = None
        self.seen = 0

    async def opened(self, runner: Any, runtime_id: str) -> None:
        self.handle = await runner.attach_fault_proxy(runtime_id, self.profile)

    async def before(self, attempt: int) -> None:
        await self.handle.begin_attempt(attempt)

    async def after(self, attempt: int) -> dict[str, Any]:
        events = await self.handle.events()
        counts: dict[str, dict[str, int]] = {}
        for event in events:
            if event.attempt != attempt:
                continue
            bucket = counts.setdefault(str(event.scenario_index), {})
            bucket[event.action] = bucket.get(event.action, 0) + 1
        return {"fault_events": counts, "fault_event_count": sum(sum(c.values()) for c in counts.values())}

    async def closing(self) -> None:
        if self.handle is not None:
            self.log = await self.handle.detach()


class EventOrderHooks(SessionHooks):
    """Swap the event plan bindings per attempt (recorded order or a seeded permutation)."""

    def __init__(self, orders: dict[int, dict[str, EventPlanBinding]]) -> None:
        self.orders = orders

    def evaluator(self, base: Evaluator, attempt: int) -> Evaluator:
        bindings = self.orders.get(attempt)
        if bindings is None:
            return base
        return Evaluator(
            ctx=base.ctx,
            run_id=base.run_id,
            runner=base.runner,
            target=replace(base.target, event_plans=dict(bindings)),
            checkpoint=base.checkpoint,
            record=base.record,
        )


# ------------------------------------------------------------------------------------------ executor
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
        keys = ("attempts", "seeds", "browsers", "fault_profile", "fault", "baseline_ref", "variant_ref", "variants")
        base = ExperimentResult(
            experiment_id=experiment_id,
            case_id=case_id,
            kind=kind if kind in KINDS else "flaky_repeat",
            profile_fingerprint="",
            strict_verdict=Verdict.NOT_EVALUATED.value,
            parameters={k: spec[k] for k in keys if spec.get(k)},
        )
        if status == RunStatus.CANCELLING:
            await self._finish(base, RunStatus.CANCELLED)
            return
        if kind not in KINDS:
            reasons = [f"unknown experiment kind {kind}", "remediation: use one of " + ", ".join(sorted(KINDS))]
            await self._finish(base.model_copy(update={"blocked_reasons": reasons}), RunStatus.FAILED)
            return
        event = self._cancel.setdefault(experiment_id, asyncio.Event())
        started = time.monotonic()
        prepared: Prepared | None = None
        try:
            checked = self._check_request(kind, spec)
            prepared = await self._prepare(experiment_id, project_id, case_id)
            runner = getattr(self.ctx, "runner")  # noqa: B009 - the context attribute is a factory
            await self._run_kind(kind, experiment_id, spec, base, prepared, event, started, runner, checked)
        except ExperimentBlocked as blocked:
            await self._finish(base.model_copy(update={"blocked_reasons": blocked.reasons}), blocked.status)
        except BugCloneError as exc:
            # typed failures are final: the attempts recorded so far stay authoritative
            status = ExperimentBlocked.of(exc).status
            await self._finish(base.model_copy(update={"blocked_reasons": _reasons(exc)}), status)
        finally:
            self._cancel.pop(experiment_id, None)
            if prepared is not None:
                shutil.rmtree(prepared.jail, ignore_errors=True)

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
            kind = str(experiment.kind)
            base = ExperimentResult(
                experiment_id=experiment.id,
                case_id=experiment.case_id,
                kind=kind if kind in KINDS else "flaky_repeat",
                profile_fingerprint="",
                strict_verdict=Verdict.NOT_EVALUATED.value,
            )
        await self._finish(base, RunStatus.CANCELLED)

    # ------------------------------------------------------------------ request checks (before any sandbox)
    def _check_request(self, kind: str, spec: dict[str, Any]) -> Any:
        if kind == "fault_injection":
            return self._fault_profile(spec)
        if kind == "cross_browser":
            browsers = [str(b) for b in spec.get("browsers") or []]
            if len(browsers) < 2:
                raise ExperimentBlocked(
                    ["cross_browser needs at least two browsers", "remediation: list two or more engines in browsers"]
                )
            return browsers
        if kind == "differential" and not spec.get("variant_ref"):
            raise ExperimentBlocked(
                [
                    "blocked: a differential experiment without variant_ref has nothing to compare",
                    "remediation: give variant_ref (source:<id>, commit:<sha> or snapshot:sha256:<hex>)",
                ]
            )
        if kind == "version_variant" and not spec.get("variants"):
            raise ExperimentBlocked(
                ["blocked: version_variant needs at least one variant", "remediation: list <service>=<pinned image>"]
            )
        return None

    @staticmethod
    def _fault_profile(spec: dict[str, Any]) -> Any:
        from bugclone_domain.models.faults import FaultProfile

        raw = spec.get("fault") or spec.get("fault_profile")
        if not raw:
            raise ExperimentBlocked(["fault_injection needs a fault profile", "remediation: give fault (FaultProfile)"])
        try:
            return FaultProfile.model_validate(raw)
        except ValueError as exc:
            fields = sorted({".".join(str(p) for p in e.get("loc", ())) for e in getattr(exc, "errors", list)()})
            raise ExperimentBlocked(
                [
                    "unsupported: the fault profile does not conform to the FP-14 FaultProfile contract"
                    + (f" ({', '.join(fields[:6])})" if fields else ""),
                    "remediation: declare target_service, direction and scenarios (delay, failure, retry, "
                    "duplicate, reorder) as documented in docs/architecture/wave4-contracts.md section 8",
                ]
            ) from None

    # ------------------------------------------------------------------ preparation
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
            source_view = _source_view(source) if source is not None and source.project_id == project_id else None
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
            granted = await self._egress(project_id, case_id, app)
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
            project_id=project_id,
            case_id=case_id,
            profile=profile,
        )

    async def _egress(self, project_id: str, case_id: str, app: AppSpec) -> set[ApprovalType]:
        scope = egress_scope(
            project_id=project_id,
            case_id=case_id,
            app_spec_hash=content_hash(app),
            services=[s.name for s in app.services if s.build_context_ref],
        )
        granted: set[ApprovalType] = set()
        if scope.materials and await is_approved(self.ctx, scope) is not None:
            granted.add(ApprovalType.ENABLE_DEPENDENCY_EGRESS)
        return granted

    def _evaluation_context(self) -> StandaloneContext:
        """Evaluations of an experiment are not run activities (there is no run row): durability is
        per attempt (``record_attempt``), so the evaluator gets pass-through activities."""
        context = StandaloneContext(self.ctx.home, self.ctx.config)
        context.oracle = self.ctx.oracle
        context.metrics = self.ctx.metrics
        return context

    def _fingerprint(self, prepared: Prepared, **extra: Any) -> str:
        bundle = prepared.bundle
        return str(
            content_hash(
                {
                    "capsule_manifest": bundle.manifest_hash,
                    "app_spec": content_hash(prepared.app),
                    "profile": prepared.app.runtime.profile.value,
                    "runner_image": bundle.manifest.runtime.runner_image,
                    "oracle": content_hash(bundle.oracle),
                    **extra,
                }
            )
        )

    def _baseline_arm(self, prepared: Prepared, name: str = "baseline") -> Arm:
        bundle = prepared.bundle
        return Arm(
            name=name,
            kind="baseline",
            oracle=compile_oracle(bundle.oracle),
            app=prepared.app,
            app_dir=prepared.app_dir,
            negative_oracle=bundle.negative_oracle,
            granted=set(prepared.granted),
        )

    # ------------------------------------------------------------------ kinds
    async def _run_kind(
        self,
        kind: str,
        experiment_id: str,
        spec: dict[str, Any],
        base: ExperimentResult,
        prepared: Prepared,
        cancel: asyncio.Event,
        started: float,
        runner_factory: Callable[[], Any],
        checked: Any,
    ) -> None:
        runner = runner_factory()
        attempts = int(spec.get("attempts") or 5)
        done = {a.attempt: a for a in await self._recorded(experiment_id)}
        base = base.model_copy(update={"run_ids": [prepared.origin_run_id]})
        if kind == "flaky_repeat":
            await self._single(experiment_id, spec, base, prepared, cancel, started, runner, done, attempts)
        elif kind == "fault_injection":
            await self._fault(experiment_id, spec, base, prepared, cancel, started, runner, done, attempts, checked)
        elif kind == "cross_browser":
            await self._browsers(experiment_id, base, prepared, cancel, started, runner, done, attempts, checked)
        elif kind == "event_order":
            await self._event_order(experiment_id, spec, base, prepared, cancel, started, runner, done, attempts)
        else:
            await self._revisions(kind, experiment_id, spec, base, prepared, cancel, started, runner, done, attempts)

    async def _single(
        self,
        experiment_id: str,
        spec: dict[str, Any],
        base: ExperimentResult,
        prepared: Prepared,
        cancel: asyncio.Event,
        started: float,
        runner: Any,
        done: dict[int, AttemptSummary],
        attempts: int,
    ) -> None:
        """flaky_repeat: one arm, every attempt in one sandbox."""
        arm = self._baseline_arm(prepared)
        numbers = list(range(1, attempts + 1))
        outcome = await self._run_arm(experiment_id, spec, prepared, arm, numbers, done, cancel, runner)
        base = base.model_copy(update={"profile_fingerprint": self._fingerprint(prepared)})
        await self._finish_single(base, prepared, outcome, done, started, sandboxes=1)

    async def _fault(
        self,
        experiment_id: str,
        spec: dict[str, Any],
        base: ExperimentResult,
        prepared: Prepared,
        cancel: asyncio.Event,
        started: float,
        runner: Any,
        done: dict[int, AttemptSummary],
        attempts: int,
        profile: Any,
    ) -> None:
        """fault_injection: the single arm with the FP-14 proxy in front of the target service."""
        services = [s.name for s in prepared.app.services]
        if profile.target_service not in services:
            raise ExperimentBlocked(
                [
                    f"the fault profile targets {profile.target_service!r}, which is not a service of the application",
                    "remediation: target one of " + ", ".join(services),
                ]
            )
        declared = {p.target_service for p in prepared.bundle.oracle.fault_proxies}
        if profile.target_service in declared:
            raise ExperimentBlocked(
                [
                    f"the verified oracle already places a fault proxy in front of {profile.target_service!r}",
                    "remediation: target another service, or change the approved oracle's fault_proxies",
                ]
            )
        if not callable(getattr(runner, "attach_fault_proxy", None)):
            raise ExperimentBlocked(
                [
                    f"unsupported: the {type(runner).__name__} backend has no fault proxy hook (attach_fault_proxy)",
                    "remediation: run fault_injection experiments on the local Docker runner "
                    "(python -m bugclone_runner images build --image fault-proxy)",
                ]
            )
        hooks = FaultHooks(profile)
        arm = self._baseline_arm(prepared)
        numbers = list(range(1, attempts + 1))
        outcome = await self._run_arm(experiment_id, spec, prepared, arm, numbers, done, cancel, runner, hooks=hooks)
        artifact_id = await self._store_fault_log(experiment_id, prepared.project_id, hooks.log)
        fingerprint = self._fingerprint(prepared, fault=profile.fingerprint())
        recorded = {**done, **{a.attempt: a for a in await self._recorded(experiment_id)}}
        scenarios = []
        for index, scenario in enumerate(profile.scenarios):
            acted = [
                a
                for n, a in sorted(recorded.items())
                if any(
                    act != "passed" for act in ((a.parameters.get("fault_events") or {}).get(str(index)) or {}).keys()
                )
            ]
            totals: dict[str, int] = {}
            for a in recorded.values():
                for act, count in ((a.parameters.get("fault_events") or {}).get(str(index)) or {}).items():
                    totals[act] = totals.get(act, 0) + int(count)
            scenarios.append(
                {
                    "index": index,
                    "kind": scenario.kind,
                    "events": totals,
                    "attempts_acted": [a.attempt for a in acted],
                    "matched_when_acted": sum(1 for a in acted if a.parameters.get("strict_match")),
                }
            )
        extra = {
            "fault_profile_fingerprint": profile.fingerprint(),
            "fault_target": profile.target_service,
            "fault_direction": profile.direction,
            "scenarios": scenarios,
            "fault_events_cover_attempts": sorted(
                {*outcome.results} - set(done) | ({attempts + 1} if outcome.negative is not None else set())
            ),
            "negative_control_under_faults": outcome.negative is not None,
        }
        if hooks.log is not None:
            extra["fault_events_dropped"] = int(getattr(hooks.log, "dropped", 0))
        base = base.model_copy(
            update={
                "profile_fingerprint": fingerprint,
                "fault_events_artifact_id": artifact_id,
                "parameters": {**base.parameters, **extra},
            }
        )
        await self._finish_single(base, prepared, outcome, done, started, sandboxes=1)

    async def _browsers(
        self,
        experiment_id: str,
        base: ExperimentResult,
        prepared: Prepared,
        cancel: asyncio.Event,
        started: float,
        runner: Any,
        done: dict[int, AttemptSummary],
        attempts: int,
        browsers: list[str],
    ) -> None:
        """cross_browser: one arm per engine, judged separately, interleaved in one sandbox."""
        spec_oracle = prepared.bundle.oracle
        actions = ui_actions(spec_oracle)
        if not actions:
            raise ExperimentBlocked(
                [
                    "unsupported: the verified plan has no UI actions, so there is nothing to run in a browser",
                    "remediation: reproduce the case with a UI oracle (an observe/actions step of kind ui)",
                ]
            )
        baseline_browser = actions[0].browser
        probe = getattr(runner, "browser_engines", None)
        report = await probe() if callable(probe) else None
        arms: list[Arm] = []
        for browser in browsers:
            oracle = with_browser(spec_oracle, browser)
            sequence = prepared.bundle.negative_oracle
            negative = with_browser(sequence, browser) if sequence is not None else None
            arm = Arm(
                name=browser,
                kind="browser",
                ref=browser,
                oracle=compile_oracle(oracle),
                app=prepared.app,
                app_dir=prepared.app_dir,
                negative_oracle=negative,
                granted=set(prepared.granted),
            )
            if report is None:
                arm.profile = {"browser": browser, "browser_version": None, "note": "the runner has no engine probe"}
            else:
                engine = report.engine(browser)
                arm.profile = engine.profile()
                if not engine.available:
                    arm.blocked = [f"blocked: {engine.blocked_reason()}"]
                    if engine.remediation:
                        arm.blocked.append(f"remediation: {engine.remediation}")
            arms.append(arm)
        runnable = [a for a in arms if not a.blocked]
        recorded = {n: str(a.parameters.get("arm")) for n, a in done.items() if a.parameters.get("arm")}
        plan = _interleave(attempts, [a.name for a in runnable], recorded)
        runs = await self._run_shared_sandbox(experiment_id, prepared, arms, plan, done, cancel, runner)
        await self._finish_arms(
            base,
            prepared,
            arms,
            runs,
            done,
            started,
            baseline=baseline_browser,
            fingerprint=self._fingerprint(prepared, browsers={a.name: a.profile for a in arms}),
            extra={"baseline_browser": baseline_browser},
            sandboxes=1 if runnable else 0,
            engine_view=True,
        )

    async def _event_order(
        self,
        experiment_id: str,
        spec: dict[str, Any],
        base: ExperimentResult,
        prepared: Prepared,
        cancel: asyncio.Event,
        started: float,
        runner: Any,
        done: dict[int, AttemptSummary],
        attempts: int,
    ) -> None:
        """event_order: the recorded order (odd attempts) against seeded permutations (even attempts)."""
        refs = sorted({a.event_plan_ref for a in event_actions(prepared.bundle.oracle)})
        bindings = load_event_plans(prepared.bundle)
        if not refs or any(ref not in bindings for ref in refs):
            missing = [ref for ref in refs if ref not in bindings]
            raise ExperimentBlocked(
                [
                    "unsupported: event-order permutations need event actions of the verified plan bound to an "
                    "EventPlan carried by the capsule (FP-11)"
                    + (f"; unbound: {', '.join(missing)}" if missing else "; the plan has no event actions"),
                    "remediation: declare the event plan in bugclone.app.yaml and reproduce the case again",
                ]
            )
        used = {ref: bindings[ref] for ref in refs}
        if not any(reorderable(b.plan) for b in used.values()):
            raise ExperimentBlocked(
                [
                    "unsupported: the event plans have no two delivery steps between barriers, "
                    "so no other order exists",
                    "remediation: use flaky_repeat for this case",
                ]
            )
        if attempts < 2:
            raise ExperimentBlocked(["event_order needs at least two attempts", "remediation: set attempts >= 2"])
        seeds = [int(s) for s in spec.get("seeds") or []]
        baseline_key = json.dumps(event_order(used), sort_keys=True)
        orders: dict[int, dict[str, EventPlanBinding]] = {}
        seeds_used: dict[int, int] = {}
        for n in range(1, attempts + 1):
            if n % 2 == 1:
                orders[n] = used
                continue
            seed = seeds[n - 1] if n <= len(seeds) else derived_seed(experiment_id, n)
            chosen = used
            for tries in range(MAX_PERMUTATION_TRIES):
                rng = random.Random(seed if tries == 0 else derived_seed(f"{experiment_id}:{seed}", tries))  # noqa: S311
                candidate = {
                    ref: b.model_copy(update={"plan": permute_event_plan(b.plan, rng)}) if reorderable(b.plan) else b
                    for ref, b in used.items()
                }
                if json.dumps(event_order(candidate), sort_keys=True) != baseline_key:
                    chosen = candidate
                    break
            orders[n] = chosen
            seeds_used[n] = seed
        names: dict[str, str] = {baseline_key: "baseline"}
        plan: dict[int, str] = {}
        for n in range(1, attempts + 1):
            key = json.dumps(event_order(orders[n]), sort_keys=True)
            names.setdefault(key, f"order-{len(names)}")
            plan[n] = names[key]
        for n, a in done.items():
            if a.parameters.get("arm"):
                plan[n] = str(a.parameters["arm"])
        arms: list[Arm] = []
        base_arm = self._baseline_arm(prepared)
        base_arm.event_plans = used
        base_arm.ref = "order:" + _order_ref(used)
        arms.append(base_arm)
        for name in names.values():
            if name == "baseline":
                continue
            sample = next(orders[n] for n in plan if plan[n] == name and n in orders)
            arms.append(
                Arm(
                    name=name,
                    kind="variant",
                    ref="order:" + _order_ref(sample),
                    oracle=base_arm.oracle,
                    app=prepared.app,
                    app_dir=prepared.app_dir,
                    event_plans=sample,
                    granted=set(prepared.granted),
                    with_negative=False,
                )
            )
        hooks = EventOrderHooks(orders)
        extras = {
            n: {
                "event_order": event_order(orders[n]),
                "violates_expected_order": [v for b in orders[n].values() for v in order_violations(b)],
                **({"event_seed": seeds_used[n]} if n in seeds_used else {}),
            }
            for n in orders
        }
        runs = await self._run_shared_sandbox(
            experiment_id, prepared, arms, plan, done, cancel, runner, hooks=hooks, extras=extras, seeds=seeds_used
        )
        await self._finish_arms(
            base,
            prepared,
            arms,
            runs,
            done,
            started,
            baseline="baseline",
            fingerprint=self._fingerprint(prepared, event_plans=event_order(used)),
            extra={"event_plans": refs},
            sandboxes=1,
        )

    async def _revisions(
        self,
        kind: str,
        experiment_id: str,
        spec: dict[str, Any],
        base: ExperimentResult,
        prepared: Prepared,
        cancel: asyncio.Event,
        started: float,
        runner: Any,
        done: dict[int, AttemptSummary],
        attempts: int,
    ) -> None:
        """differential / version_variant: one sandbox per arm, arms in sequence."""
        baseline = self._baseline_arm(prepared)
        baseline_ref = spec.get("baseline_ref")
        if baseline_ref:
            baseline.ref = str(baseline_ref)
            try:
                baseline.app_dir = await self._revision_dir(prepared, str(baseline_ref))
            except ExperimentBlocked as blocked:
                baseline.blocked = blocked.reasons
        arms = [baseline]
        if kind == "differential":
            variant_ref = str(spec["variant_ref"])
            arm = Arm(
                name="variant",
                kind="revision",
                ref=variant_ref,
                oracle=baseline.oracle,
                app=prepared.app,
                app_dir=prepared.app_dir,
                negative_oracle=baseline.negative_oracle,
                granted=set(prepared.granted),
            )
            if variant_ref == baseline_ref:
                arm.blocked = ["blocked: variant_ref equals baseline_ref; there is nothing to compare"]
            else:
                try:
                    arm.app_dir = await self._revision_dir(prepared, variant_ref)
                except ExperimentBlocked as blocked:
                    arm.blocked = blocked.reasons
            arms.append(arm)
        else:
            for variant in [str(v) for v in spec.get("variants") or []]:
                arms.append(await self._variant_arm(prepared, baseline, variant))
        runnable = [a for a in arms if not a.blocked]
        recorded = {n: str(a.parameters.get("arm")) for n, a in done.items() if a.parameters.get("arm")}
        plan = allocate_attempts(attempts, [a.name for a in runnable], recorded=recorded)
        runs: dict[str, ArmRun] = {}
        sandboxes = 0
        for arm in arms:
            numbers = sorted(n for n, name in plan.items() if name == arm.name)
            if arm.blocked:
                runs[arm.name] = ArmRun(blocked=list(arm.blocked))
                continue
            if not numbers:
                runs[arm.name] = ArmRun()
                continue
            if await self._cancel_requested(experiment_id, cancel):
                runs[arm.name] = ArmRun(blocked=["cancelled"])
                break
            try:
                runs[arm.name] = await self._run_arm(experiment_id, spec, prepared, arm, numbers, done, cancel, runner)
                sandboxes += 1
            except ExperimentBlocked as blocked:
                runs[arm.name] = ArmRun(blocked=blocked.reasons)
            if runs[arm.name].blocked == ["cancelled"]:
                break
        await self._finish_arms(
            base,
            prepared,
            arms,
            runs,
            done,
            started,
            baseline="baseline",
            fingerprint=self._fingerprint(prepared, arms={a.name: a.ref or content_hash(a.app) for a in arms}),
            extra={"arms": [{"name": a.name, "ref": a.ref} for a in arms]},
            sandboxes=sandboxes,
        )

    async def _variant_arm(self, prepared: Prepared, baseline: Arm, variant: str) -> Arm:
        try:
            app = variant_app(prepared.app, variant)
        except ValidationFailedError as exc:
            return Arm(
                name=variant,
                kind="variant",
                ref=variant,
                oracle=baseline.oracle,
                app=prepared.app,
                app_dir=baseline.app_dir,
                blocked=_reasons(exc),
            )
        arm = Arm(
            name=variant,
            kind="variant",
            ref=variant,
            oracle=baseline.oracle,
            app=app,
            app_dir=baseline.app_dir,
            negative_oracle=baseline.negative_oracle,
            profile={"variant": variant, "app_spec": content_hash(app)},
        )
        scope = variant_launch_scope(project_id=prepared.project_id, case_id=prepared.case_id, app=app, variant=variant)
        try:
            async with self.ctx.database.transaction() as session:
                from bugclone_orchestrator.principal import ensure_service_principal

                principal = await ensure_service_principal(session)
            await scoped_gate(
                self.ctx, scope=scope, requested_by=principal, reason=f"version variant {variant} of the verified plan"
            )
        except WaitForApproval as wait:
            arm.blocked = [
                f"blocked: the variant launch needs LAUNCH_PLAN approval {wait.approval_id}",
                "remediation: approve it (POST /approvals/{id}/decide), then start the experiment again",
            ]
            return arm
        built = {s.name for s in app.services if s.build_context_ref}
        baseline_built = {s.name for s in prepared.app.services if s.build_context_ref}
        arm.granted = await self._egress(prepared.project_id, prepared.case_id, app)
        if built <= baseline_built and ApprovalType.ENABLE_DEPENDENCY_EGRESS in prepared.granted:
            # The variant builds a subset of the baseline's services from the same contexts.
            arm.granted.add(ApprovalType.ENABLE_DEPENDENCY_EGRESS)
        return arm

    async def _revision_dir(self, prepared: Prepared, ref: str) -> Path:
        """Snapshot directory of a pinned revision registered as a source of the project."""
        kind, _, value = ref.partition(":")
        async with self.ctx.database.session() as session:
            query = select(Source).where(Source.project_id == prepared.project_id)
            if kind == "source":
                query = query.where(Source.id == value)
            elif kind == "commit":
                query = query.where(Source.commit_sha.is_not(None))
            elif kind == "snapshot":
                digest = value.removeprefix("sha256:")
                query = query.where(Source.snapshot_sha256.in_([digest, f"sha256:{digest}"]))
            else:
                raise ExperimentBlocked([f"unsupported revision ref {ref[:80]}"])
            rows = list((await session.execute(query)).scalars())
            if kind == "commit":
                rows = [r for r in rows if str(r.commit_sha or "").lower().startswith(value.lower())]
            rows = [r for r in rows if r.snapshot_artifact_id]
            view = _source_view(rows[0]) if len({r.snapshot_sha256 for r in rows}) == 1 else None
        if view is None:
            raise ExperimentBlocked(
                [
                    f"blocked: revision {ref[:80]} is not a registered source snapshot of this project"
                    + (" (ambiguous)" if rows else ""),
                    "remediation: register the revision as a source (POST /projects/{id}/sources) and pin it "
                    "with source:<id>",
                ]
            )
        try:
            return (await materialize_source(self.ctx, view)).app_dir
        except BugCloneError as exc:
            raise ExperimentBlocked(_reasons(exc)) from None

    # ------------------------------------------------------------------ sandbox sessions
    async def _open(
        self, experiment_id: str, prepared: Prepared, arm: Arm, runner: Any
    ) -> tuple[StandaloneContext, Any, Any, str]:
        context = self._evaluation_context()
        eval_run_id = f"experiment-{experiment_id}"
        rt = standalone_runtime(context, runner, eval_run_id, arm.granted)
        try:
            manifest = compile_manifest(
                context,
                app=arm.app,
                project_id=prepared.bundle.launch_template.project_id,
                run_id=eval_run_id,
                policy=prepared.policy,
                granted=arm.granted,
                fault_proxies=prepared.bundle.oracle.fault_proxies,
            )
            approved = ApprovedLaunchManifest(
                manifest=manifest, approval_id=None, scope_hash=prepared.bundle.manifest_hash
            )
            ref = await rt.acquire(approved, arm.app_dir)
        except BuildNeedsEgress:
            raise ExperimentBlocked(
                [
                    "blocked: the application image build needs dependency downloads",
                    "remediation: approve ENABLE_DEPENDENCY_EGRESS for the case (a reproduction run asks for it)",
                ]
            ) from None
        except BugCloneError as exc:
            raise ExperimentBlocked.of(exc) from None
        return context, rt, ref, eval_run_id

    async def _evaluator(
        self, context: StandaloneContext, prepared: Prepared, arm: Arm, runner: Any, ref: Any, eval_run_id: str
    ) -> Evaluator:
        db_service = arm.app.database_service if is_postgres(arm.app) else None
        auth = await asyncio.to_thread(auth_declaration, arm.app_dir)
        return make_evaluator(
            context,
            run_id=eval_run_id,
            runner=runner,
            ref=ref,
            oracle=arm.oracle,
            schema_sql=prepared.bundle.schema_sql if db_service else None,
            dataset_schema=None,
            db_service=db_service,
            checkpoint=None,
            record=False,
            auth=auth,
            event_plans=dict(arm.event_plans) if arm.event_plans else None,
        )

    async def _run_arm(
        self,
        experiment_id: str,
        spec: dict[str, Any],
        prepared: Prepared,
        arm: Arm,
        numbers: list[int],
        done: dict[int, AttemptSummary],
        cancel: asyncio.Event,
        runner: Any,
        *,
        hooks: SessionHooks | None = None,
    ) -> ArmRun:
        """Every attempt of one arm (and its negative control) in one sandbox."""
        seeds = [int(s) for s in spec.get("seeds") or []]
        plan = dict.fromkeys(numbers, arm.name)
        runs = await self._run_shared_sandbox(
            experiment_id,
            prepared,
            [arm],
            plan,
            done,
            cancel,
            runner,
            hooks=hooks,
            seeds={n: seeds[n - 1] for n in numbers if n <= len(seeds)},
            negative_index=max(numbers, default=0) + 1 if arm.kind == "baseline" else None,
        )
        return runs[arm.name]

    async def _run_shared_sandbox(
        self,
        experiment_id: str,
        prepared: Prepared,
        arms: list[Arm],
        plan: dict[int, str],
        done: dict[int, AttemptSummary],
        cancel: asyncio.Event,
        runner: Any,
        *,
        hooks: SessionHooks | None = None,
        extras: dict[int, dict[str, Any]] | None = None,
        seeds: dict[int, int] | None = None,
        negative_index: int | None = None,
    ) -> dict[str, ArmRun]:
        """Attempts of arms that share one application (one sandbox), in attempt order, then each arm's
        negative control. Blocked arms get no attempts."""
        hooks = hooks or SessionHooks()
        runs = {a.name: ArmRun(blocked=list(a.blocked)) for a in arms}
        eval_run_id = f"experiment-{experiment_id}"
        for n, attempt in done.items():
            name = str(attempt.parameters.get("arm") or plan.get(n) or arms[0].name)
            if name in runs:
                runs[name].results[n] = result_of(attempt, eval_run_id)
        runnable = [a for a in arms if not a.blocked]
        pending = sorted(n for n, name in plan.items() if n not in done and any(a.name == name for a in runnable))
        if not runnable:
            return runs
        first = runnable[0]
        context, rt, ref, eval_run_id = await self._open(experiment_id, prepared, first, runner)
        cancelled = False
        try:
            try:
                await hooks.opened(runner, ref.runtime_id)
            except UnsupportedError as exc:
                raise ExperimentBlocked(_reasons(exc)) from None
            evaluator = await self._evaluator(context, prepared, first, runner, ref, eval_run_id)
            compiled = {a.name: evaluator.with_oracle(a.oracle.spec, a.oracle.executable) for a in runnable}
            fixture_hash = prepared.bundle.manifest.fixture_hash or content_hash(prepared.bundle.fixture_sql)
            evidence = [f"capsule:{prepared.capsule_id}", f"run:{prepared.origin_run_id}"]
            for n in pending:
                if await self._cancel_requested(experiment_id, cancel):
                    cancelled = True
                    break
                arm_name = plan[n]
                await hooks.before(n)
                current = hooks.evaluator(compiled[arm_name], n)
                t0 = time.monotonic()
                rec = await current.evaluate(
                    key=f"experiment:{experiment_id}:{n}",
                    fixture=None,
                    fixture_sql=prepared.bundle.fixture_sql,
                    candidate_hash=fixture_hash,
                    reference=prepared.bundle.reference,
                    run_index=n,
                )
                result = rec.result or OracleResult(
                    run_id=eval_run_id,
                    run_index=n,
                    candidate_hash=fixture_hash,
                    outcome=OracleOutcome.INFRA_ERROR,
                    infrastructure_ok=False,
                    notes=[f"dataset did not load: {rec.load_error}"],
                )
                extra = await hooks.after(n)
                summary = AttemptSummary(
                    attempt=n,
                    seed=(seeds or {}).get(n),
                    outcome=result.outcome.value[:32],
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    evidence_refs=evidence,
                    parameters={**attempt_parameters(result), "arm": arm_name, **(extras or {}).get(n, {}), **extra},
                )
                runs[arm_name].evaluations += 1
                runs[arm_name].ran = True
                if not await self._record(experiment_id, summary):
                    cancelled = True
                    break
                runs[arm_name].results[n] = result
            if not cancelled and prepared.bundle.negative_sql:
                for index, arm in enumerate(runnable):
                    if not arm.with_negative:
                        continue
                    if await self._cancel_requested(experiment_id, cancel):
                        cancelled = True
                        break
                    neg_evaluator = compiled[arm.name]
                    if arm.negative_oracle is not None:  # a sequence negative control of a discovery finding
                        neg = compile_oracle(arm.negative_oracle)
                        neg_evaluator = neg_evaluator.with_oracle(neg.spec, neg.executable)
                    marker = (negative_index or (max(plan, default=0) + 1)) + index
                    await hooks.before(marker)
                    rec = await hooks.evaluator(neg_evaluator, marker).evaluate(
                        key=f"experiment:{experiment_id}:negative:{arm.name}",
                        fixture=None,
                        fixture_sql=prepared.bundle.negative_sql,
                        candidate_hash=content_hash(prepared.bundle.negative_sql),
                        reference=prepared.bundle.reference,
                        run_index=marker,
                        negative=True,
                    )
                    await hooks.after(marker)
                    runs[arm.name].negative = rec.result
                    runs[arm.name].evaluations += 1
            await hooks.closing()
        finally:
            await rt.release(ref.runtime_id)
        if cancelled:
            for run in runs.values():
                if not run.blocked:
                    run.blocked = ["cancelled"]
        return runs

    # ------------------------------------------------------------------ results
    async def _finish_single(
        self,
        base: ExperimentResult,
        prepared: Prepared,
        outcome: ArmRun,
        done: dict[int, AttemptSummary],
        started: float,
        *,
        sandboxes: int,
    ) -> None:
        bundle = prepared.bundle
        cancelled = outcome.blocked == ["cancelled"]
        ordered = [outcome.results[n] for n in sorted(outcome.results)]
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
            "negative_control": outcome.negative.outcome.value if outcome.negative is not None else "NOT_RUN",
            "reset_per_attempt": "fresh database reset and fixture load in one sandbox",
        }
        if cancelled:
            verdict = Verdict.NOT_EVALUATED.value
            parameters["cancelled_after_attempts"] = len(ordered)
        else:
            summary_v = aggregate_verification(
                ordered,
                outcome.negative,
                required=REQUIRED_MATCHES,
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
                    "evaluations": outcome.evaluations,
                    "sandboxes": sandboxes,
                },
            }
        )
        await self._finish(final, RunStatus.CANCELLED if cancelled else RunStatus.COMPLETED)

    async def _finish_arms(
        self,
        base: ExperimentResult,
        prepared: Prepared,
        arms: list[Arm],
        runs: dict[str, ArmRun],
        done: dict[int, AttemptSummary],
        started: float,
        *,
        baseline: str,
        fingerprint: str,
        extra: dict[str, Any],
        sandboxes: int,
        engine_view: bool = False,
    ) -> None:
        bundle = prepared.bundle
        cancelled = any(r.blocked == ["cancelled"] for r in runs.values())
        variants: list[ExperimentVariantResult] = []
        verdicts: dict[str, str] = {}
        total_matches = total_samples = 0
        for arm in arms:
            run = runs.get(arm.name) or ArmRun(blocked=list(arm.blocked))
            ordered = [run.results[n] for n in sorted(run.results)]
            definite = [r for r in ordered if r.outcome not in INFRA_OUTCOMES]
            matches = sum(1 for r in definite if is_strict_match(r))
            total_matches += matches
            total_samples += len(ordered)
            reasons = [r for r in run.blocked if r != "cancelled"]
            if (run.blocked and run.blocked != ["cancelled"]) or cancelled or not ordered:
                verdict = Verdict.NOT_EVALUATED.value
                if not ordered and not reasons and not cancelled:
                    reasons.append("no attempts were assigned to this arm (raise attempts)")
            else:
                summary_v = aggregate_verification(
                    ordered,
                    run.negative,
                    required=REQUIRED_MATCHES,
                    has_reference=bundle.reference is not None,
                    symptom_only=bundle.oracle.symptom_only,
                )
                verdict = summary_v.verdict.value
                reasons.extend(r for r in summary_v.reasons[:6] if r not in reasons)
            if len(ordered) - len(definite):
                reasons.append(f"{len(ordered) - len(definite)} infrastructure attempt(s) excluded from the rate")
            verdicts[arm.name] = verdict
            negative: Literal["PASS", "FAIL", "NOT_RUN"] = "NOT_RUN"
            if run.negative is not None:
                negative = "PASS" if run.negative.outcome == OracleOutcome.PASS else "FAIL"
            variants.append(
                ExperimentVariantResult(
                    name=arm.name[:200],
                    kind=arm.kind,
                    ref=(arm.ref or None) and str(arm.ref)[:300],
                    run_ids=[prepared.origin_run_id] if arm.kind == "baseline" else [],
                    match_count=matches,
                    sample_count=len(ordered),
                    strict_verdict=verdict,
                    negative_control=negative,
                    confidence_interval=wilson_interval(matches, len(definite)),
                    profile_fingerprint=content_hash(arm.profile) if arm.profile else None,
                    blocked_reasons=reasons[:20],
                )
            )
        blocked: list[str] = []
        overall = verdicts.get(baseline, Verdict.NOT_EVALUATED.value)
        if baseline not in verdicts:
            blocked.append(
                f"the verified plan ran on {baseline}, which this experiment does not include; "
                "per-arm verdicts are in variants"
            )
        parameters: dict[str, Any] = {
            **base.parameters,
            **extra,
            "capsule_id": prepared.capsule_id,
            "capsule_manifest_hash": bundle.manifest_hash,
            "baseline_arm": baseline,
            "arm_verdicts": verdicts,
            "attempts_completed": total_samples,
            "pooled": False,
        }
        reproduced = sorted(n for n, v in verdicts.items() if v in REPRODUCED)
        not_reproduced = sorted(n for n, v in verdicts.items() if v == Verdict.NO_REPRODUCTION.value)
        parameters["reproduces_on"] = reproduced
        parameters["does_not_reproduce_on"] = not_reproduced
        parameters["arm_specific"] = bool(reproduced and not_reproduced)
        if engine_view:
            parameters["engine_specific"] = bool(reproduced and not_reproduced)
            parameters["engine_profiles"] = {a.name: a.profile for a in arms}
            if reproduced and not_reproduced:
                parameters["engine_specificity"] = (
                    f"engine-specific: reproduces on {', '.join(reproduced)}, not on {', '.join(not_reproduced)}"
                )
        for arm in arms:
            if arm.blocked:
                blocked.append(f"arm {arm.name}: " + "; ".join(arm.blocked)[:400])
        if not bundle.negative_sql:
            blocked.append("the capsule has no negative-control dataset; no arm can be VERIFIED")
        if cancelled:
            overall = Verdict.NOT_EVALUATED.value
            parameters["cancelled_after_attempts"] = total_samples
        final = base.model_copy(
            update={
                "strict_verdict": overall,
                "profile_fingerprint": fingerprint,
                "match_count": total_matches,
                "sample_count": total_samples,
                "confidence_interval": None,
                "variants": variants,
                "parameters": parameters,
                "blocked_reasons": blocked,
                "cost": {
                    "duration_ms": int((time.monotonic() - started) * 1000),
                    "evaluations": sum(r.evaluations for r in runs.values()),
                    "sandboxes": sandboxes,
                },
            }
        )
        runnable = [a for a in arms if not a.blocked]
        if cancelled:
            status = RunStatus.CANCELLED
        elif not runnable or not any(runs.get(a.name, ArmRun()).results for a in runnable):
            status = RunStatus.FAILED
        else:
            status = RunStatus.COMPLETED
        await self._finish(final, status)

    async def _store_fault_log(self, experiment_id: str, project_id: str, log_doc: Any) -> str | None:
        if log_doc is None:
            return None
        from bugclone_api.services import artifacts as artifact_service
        from bugclone_orchestrator.principal import ensure_service_principal

        data = json.dumps(log_doc.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode("utf-8")
        async with self.ctx.database.transaction() as session:
            principal = await ensure_service_principal(session)
            artifact = await artifact_service.store_internal(
                session,
                ports=self.ctx.get_ports(),
                project_id=project_id,
                data=data,
                media_type=FAULT_EVENTS_MEDIA_TYPE,
                classification=DataClassification.PROJECT_SANITIZED,
                role=ArtifactRole.LOG,
                created_by=principal,
                original_name=f"fault-events-{experiment_id}.json",
            )
            return str(artifact.id)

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


# ------------------------------------------------------------------------------------------ helpers
def _source_view(source: Any) -> SourceView:
    return SourceView(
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


def _interleave(attempts: int, arms: Sequence[str], recorded: dict[int, str]) -> dict[int, str]:
    """Attempt number -> arm, round robin over ``arms`` (one shared sandbox; temporal effects spread
    evenly). Recorded attempts keep their arm."""
    plan = {n: arm for n, arm in recorded.items() if 1 <= n <= attempts}
    if not arms:
        return plan
    for n in range(1, attempts + 1):
        plan.setdefault(n, arms[(n - 1) % len(arms)])
    return plan


def _order_ref(bindings: dict[str, EventPlanBinding]) -> str:
    return ";".join(f"{ref}={','.join(ids)}" for ref, ids in event_order(bindings).items())


def load_event_plans(bundle: CapsuleBundle) -> dict[str, EventPlanBinding]:
    """The EventPlanBindings the capsule carries (``portability.event_scripts``), by script id."""
    doc = bundle.portability
    if doc is None:
        return {}
    out: dict[str, EventPlanBinding] = {}
    for script in doc.event_scripts:
        path = bundle.root.joinpath(*script.file.path.split("/"))
        try:
            out[script.id] = EventPlanBinding.model_validate(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out


__all__ = [
    "ExperimentExecutor",
    "allocate_attempts",
    "attempt_parameters",
    "load_event_plans",
    "permute_event_plan",
    "result_of",
    "variant_app",
    "wilson_interval",
    "with_browser",
]
