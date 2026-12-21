# SPDX-License-Identifier: Apache-2.0
"""Benchmark helpers (§21.9, guide §12): run a discovery campaign on a demo and score it.

``run_bench`` loads a demo snapshot, runs a campaign in a sandbox (the Docker runner by default, an
in-process sandbox in unit tests) and scores the reportable findings against a ground-truth file
that lists the planted defects. A finding counts as a *claim* when it asserts a defect (CANDIDATE,
NEEDS_ORACLE_REVIEW, VERIFIED_DEFECT); observations, expected behaviour and infrastructure findings
are not claims. Precision = matched claims / claims; recall = planted defects found / planted.
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from bugclone_discovery.appmodel import LoadedApp, load_app
from bugclone_discovery.engine import CampaignResult, DiscoveryEngine, EngineConfig
from bugclone_discovery.findings import EngineFinding
from bugclone_discovery.invariants import InvariantSet
from bugclone_discovery.recorder import MemoryRecorder
from bugclone_discovery.sandbox import DockerSandbox, Sandbox
from bugclone_domain.enums import DiscoveryCapability, DiscoveryStrategy, FindingStatus
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.discovery import DiscoveryBudget, DiscoverySpec, InvariantSpec
from bugclone_domain.models.policy import ProjectPolicy

CLAIM_STATUSES = frozenset({FindingStatus.CANDIDATE, FindingStatus.NEEDS_ORACLE_REVIEW, FindingStatus.VERIFIED_DEFECT})
BENCH_STRATEGIES = (
    DiscoveryStrategy.MODEL_BASED,
    DiscoveryStrategy.MULTI_ACTOR,
    DiscoveryStrategy.ASYNC_FAULT,
    DiscoveryStrategy.BOUNDARY_VALUES,
)


@dataclass(frozen=True)
class PlantedDefect:
    """One planted defect: the operations that trigger it and the rules that may expose it (globs)."""

    defect_id: str
    description: str
    operations: tuple[str, ...]
    invariants: tuple[str, ...]

    def matches(self, *, invariant_id: str | None, operation_id: str | None) -> bool:
        if operation_id not in self.operations:
            return False
        return any(fnmatchcase(invariant_id or "", pattern) for pattern in self.invariants)


@dataclass(frozen=True)
class GroundTruth:
    demo: str
    defects: tuple[PlantedDefect, ...]

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> GroundTruth:
        try:
            defects = tuple(
                PlantedDefect(
                    defect_id=str(d["id"]),
                    description=str(d.get("description", "")),
                    operations=tuple(str(o) for o in d["operations"]),
                    invariants=tuple(str(i) for i in d["invariants"]),
                )
                for d in data["defects"]
            )
        except (KeyError, TypeError) as exc:
            raise ValidationFailedError(f"invalid ground-truth document: missing {exc}") from exc
        if not defects:
            raise ValidationFailedError("a ground-truth document must list at least one planted defect")
        return cls(demo=str(data.get("demo", "")), defects=defects)

    @classmethod
    def load(cls, path: Path) -> GroundTruth:
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


@dataclass
class BenchScore:
    precision: float | None
    recall: float
    f1: float | None
    claims: int
    matched_claims: int
    found: list[str]
    missed: list[str]
    false_positives: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _claim_fields(finding: EngineFinding | Mapping[str, Any]) -> tuple[str, str | None, str | None, str]:
    if isinstance(finding, EngineFinding):
        return (
            finding.status.value,
            finding.violation.invariant_id,
            finding.violation.operation_id,
            finding.fingerprint,
        )
    return (
        str(finding.get("status")),
        finding.get("invariant_id"),
        finding.get("operation_id"),
        str(finding.get("fingerprint", "")),
    )


def score_findings(findings: Iterable[EngineFinding | Mapping[str, Any]], truth: GroundTruth) -> BenchScore:
    """Score claims against planted defects (one defect may be exposed by several rules)."""
    claims = 0
    matched = 0
    found: set[str] = set()
    false_positives: list[dict[str, Any]] = []
    for finding in findings:
        status, invariant_id, operation_id, fp = _claim_fields(finding)
        if status not in {s.value for s in CLAIM_STATUSES}:
            continue
        claims += 1
        hits = [d.defect_id for d in truth.defects if d.matches(invariant_id=invariant_id, operation_id=operation_id)]
        if hits:
            matched += 1
            found.update(hits)
        else:
            false_positives.append({"fingerprint": fp, "invariant_id": invariant_id, "operation_id": operation_id})
    total = len(truth.defects)
    recall = len(found) / total
    precision = matched / claims if claims else None
    f1 = (2 * precision * recall / (precision + recall)) if precision and recall else None
    return BenchScore(
        precision=precision,
        recall=recall,
        f1=f1,
        claims=claims,
        matched_claims=matched,
        found=sorted(found),
        missed=sorted(d.defect_id for d in truth.defects if d.defect_id not in found),
        false_positives=false_positives,
    )


def bench_spec(app: LoadedApp, *, seed: int = 20260420, budget: DiscoveryBudget | None = None) -> DiscoverySpec:
    """The default benchmark campaign: all manifest roles, API + store observation, four strategies."""
    return DiscoverySpec(
        project_id="bench",
        source_ref=f"demo:{app.manifest.name}",
        actor_profiles=list(app.manifest.roles),
        allowed_capabilities=[DiscoveryCapability.REST_CONTRACT, DiscoveryCapability.STORE_OBSERVATION],
        strategies=list(BENCH_STRATEGIES),
        budget=budget or DiscoveryBudget(max_episodes=8, max_actions=400, max_wall_seconds=1800),
        seed=seed,
    )


@dataclass
class BenchReport:
    demo: str
    score: BenchScore
    result: CampaignResult
    recorder: MemoryRecorder

    def summary(self) -> dict[str, Any]:
        return {
            "demo": self.demo,
            "stop_reason": self.result.stop_reason,
            "episodes": self.result.episodes_done,
            "actions": self.result.actions_done,
            "elapsed_seconds": round(self.result.elapsed_seconds, 2),
            "findings": [
                {
                    "fingerprint": f.fingerprint,
                    "status": f.status.value,
                    "invariant_id": f.violation.invariant_id,
                    "operation_id": f.violation.operation_id,
                    "occurrences": f.occurrence_count,
                    "triage": f.triage.get("outcome"),
                }
                for f in self.result.findings
            ],
            "score": self.score.as_dict(),
            "unsupported": self.result.unsupported,
        }


SandboxFactory = Callable[[LoadedApp, str], Sandbox | Awaitable[Sandbox]]


async def run_campaign(
    app: LoadedApp,
    spec: DiscoverySpec,
    sandbox: Sandbox,
    *,
    invariants: Iterable[InvariantSpec] | None = None,
    campaign_id: str | None = None,
    config: EngineConfig | None = None,
    recorder: MemoryRecorder | None = None,
) -> tuple[CampaignResult, MemoryRecorder]:
    recorder = recorder or MemoryRecorder()
    store_enabled = DiscoveryCapability.STORE_OBSERVATION in spec.allowed_capabilities
    invariant_set = InvariantSet.build(
        list(invariants) if invariants is not None else list(app.declared_invariants),
        app.model,
        app.dataset_schema,
        store_enabled=store_enabled,
    )
    engine = DiscoveryEngine(
        campaign_id=campaign_id or new_id(),
        model=app.model,
        spec=spec,
        invariants=invariant_set,
        sandbox=sandbox,
        recorder=recorder,
        config=config,
    )
    result = await engine.run()
    return result, recorder


def docker_sandbox_factory(
    runner: Any, *, policy: ProjectPolicy | None = None, allow_build_egress: bool = True
) -> SandboxFactory:
    """Sandbox factory on a ``bugclone_runner.DockerRunner`` (the demo is copied to a private dir)."""

    def make(app: LoadedApp, campaign_id: str) -> Sandbox:
        workdir = Path(tempfile.mkdtemp(prefix="bc-discovery-bench-"))
        snapshot = workdir / app.manifest.name
        shutil.copytree(app.root, snapshot, ignore=shutil.ignore_patterns(".git", "__pycache__", ".venv"))
        return DockerSandbox(
            runner=runner,
            app=app,
            project_id="bench",
            campaign_id=campaign_id,
            policy=policy or ProjectPolicy(),
            snapshot_dir=snapshot,
            allow_build_egress=allow_build_egress,
            remove_on_close=[workdir],
        )

    return make


async def run_bench(
    demo_root: Path,
    truth: GroundTruth,
    *,
    sandbox_factory: SandboxFactory,
    spec: DiscoverySpec | None = None,
    config: EngineConfig | None = None,
) -> BenchReport:
    """Run one benchmark campaign on ``demo_root`` and score it against ``truth``.

    The demo's declared invariants are used as approved by the benchmark operator; the campaign is
    never told which defects are planted.
    """
    app = load_app(Path(demo_root))
    campaign_id = new_id()
    made = sandbox_factory(app, campaign_id)
    sandbox = await made if isinstance(made, Awaitable) else made
    result, recorder = await run_campaign(app, spec or bench_spec(app), sandbox, campaign_id=campaign_id, config=config)
    return BenchReport(
        demo=app.manifest.name, score=score_findings(result.findings, truth), result=result, recorder=recorder
    )
