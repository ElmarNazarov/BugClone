# SPDX-License-Identifier: Apache-2.0
"""Run benchmark cases against a running BugClone stack through the public Python SDK.

Every step uses documented API calls only (projects, sources, artifacts, cases, plans, runs,
approvals, capsules, replays, fix verification, discovery campaigns). Human approvals are never
assumed: the runner decides an approval only when the operator passed ``--approve`` and only for
the approval types the benchmark needs; otherwise the case is ``BLOCKED`` with the pending type.
Every granted approval is counted as a human review turn in the report.
"""

from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
import time
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal, TypeVar
from urllib.parse import quote

import anyio

from bugclone_bench.backends.base import (
    BenchBlocked,
    blocked_case,
    blocked_scenario,
    case_result,
    scenario_result,
)
from bugclone_bench.demo_repos import DemoRepo, build_bench_repos, load_demo_repos_file, setup_demo_repos
from bugclone_bench.grading import REFUSAL_CODES
from bugclone_bench.inputs import CaseInput, ScenarioInput
from bugclone_bench.results import (
    BudgetObs,
    CaseResult,
    CoverageObs,
    DatasetObs,
    DiscoveryResult,
    FindingObs,
    FixObs,
    PrivacyObs,
    ReplayObs,
    ResultStatus,
    SignatureObs,
    TimingObs,
)
from bugclone_bench.suite import Revision
from bugclone_domain.enums import (
    ApprovalStatus,
    ApprovalType,
    ArtifactRole,
    ArtifactStatus,
    CampaignStatus,
    CapsuleVerificationState,
    ErrorCode,
    FindingStatus,
    RunKind,
    RunStatus,
    SourceKind,
    Verdict,
)
from bugclone_domain.models.api import (
    ApprovalOut,
    BudgetUsage,
    CampaignCreate,
    CampaignOut,
    CapsuleCreate,
    CaseCreate,
    FindingOut,
    InvariantOut,
    Page,
    ReplayRequest,
    ReportOut,
    RunCreate,
    RunOut,
    SourceCreate,
    VerifyFixRequest,
)
from bugclone_domain.models.approvals import ApprovalDecision
from bugclone_domain.models.case import PredicateText
from bugclone_domain.models.discovery import DiscoverySpec, InvariantSpec
from bugclone_domain.models.oracle import FixtureStrategy, OracleResult, PlanProvenance, TestPlan
from bugclone_domain.state import is_campaign_terminal, is_run_terminal
from bugclone_sdk import BugCloneClient
from bugclone_sdk.errors import (
    ApprovalRequired,
    BugCloneAPIError,
    ConnectionFailed,
    Forbidden,
    NotFound,
    ServerUnavailable,
    Unauthenticated,
)

DEMO_LICENSE_NOTE = "fictional BugClone demo application"


def git_archive(repo: str, commit: str, out: Path) -> Path:
    """``git archive --format=tar`` of one commit of a local demo repository (argv list, no shell)."""
    git = shutil.which("git")
    if git is None:
        raise BenchBlocked("git is not installed", "install git to upload demo source snapshots")
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([git, "-C", repo, "archive", "--format=tar", "-o", str(out), commit], check=True, timeout=120)
    return out


#: Approval types the benchmark may decide when the operator passed ``--approve``.
BENCH_APPROVAL_TYPES: frozenset[ApprovalType] = frozenset(
    {
        ApprovalType.LAUNCH_PLAN,
        ApprovalType.USE_REFERENCE_DATA,
        ApprovalType.EXPORT_CAPSULE,
        ApprovalType.START_DISCOVERY,
        ApprovalType.APPROVE_INVARIANT,
    }
)
APPROVE_REMEDIATION = (
    "review the pending approval in the UI/CLI, or rerun with --approve to let the benchmark operator "
    "approve the benchmark's own plans, reference datasets, exports and campaigns"
)
DISCOVERY_REMEDIATION = (
    "deploy a BugClone build with the discovery routes (/projects/{id}/invariants and "
    "/projects/{id}/discovery/campaigns)"
)
MAX_READ_SAMPLES = 200
MAX_ORACLE_RESULTS = 5000
MAX_APPROVAL_PAGES = 20
#: ``GET /runs/{id}/events`` pages hold at most 1000 events (server default 100).
EVENT_PAGE_LIMIT = 1000
MAX_RUN_EVENTS = 50_000
#: ``AnalysisOut.status`` values of an analysis that has not finished yet (contracts 0.10+).
ANALYSIS_IN_PROGRESS = frozenset({"PENDING", "RUNNING"})
WAITING_CAMPAIGN = frozenset({CampaignStatus.PAUSED, CampaignStatus.WAITING_APPROVAL, CampaignStatus.WAITING_INPUT})
#: Campaign ends that answer the scenario: a budgeted campaign that spent its budget has explored
#: (Master §21); FAILED, CANCELLED and POLICY_DENIED did not.
ANSWERED_CAMPAIGN = frozenset({CampaignStatus.COMPLETED, CampaignStatus.BUDGET_EXHAUSTED})
#: Finding states that a linked reproduction run may still promote to VERIFIED_DEFECT (BD-17).
CONFIRMABLE_FINDINGS = frozenset({FindingStatus.CANDIDATE, FindingStatus.NEEDS_ORACLE_REVIEW})


@dataclass
class StackOptions:
    approve: bool = False
    approval_types: frozenset[ApprovalType] = BENCH_APPROVAL_TYPES
    case_timeout_s: float = 1800.0
    campaign_timeout_s: float = 2400.0
    poll_interval_s: float = 2.0
    replay: bool = True
    verify_fix: bool = True
    price_per_1k_tokens: float | None = None
    demo_repos: dict[str, DemoRepo] = field(default_factory=dict)
    demo_repos_file: Path | None = None
    demo_home: Path | None = None
    #: ``bench``: manifest-consistent repositories built by the runner; ``script``: scripts/demo/setup_demo_repos.py.
    demo_builder: Literal["bench", "script"] = "bench"
    work_dir: Path | None = None
    project_prefix: str = "bench"
    #: Register demo revisions as uploaded ``workspace_snapshot`` sources (a ``git archive`` of the commit,
    #: role ``source_snapshot``) instead of local repository paths, which the API accepts only from loopback
    #: clients in local mode. Needed for a stack whose API runs in a container or on another host.
    upload_snapshots: bool = False
    snapshot_timeout_s: float = 300.0


def _ts(value: datetime | None) -> float | None:
    return None if value is None else value.timestamp()


def _elapsed(start: datetime | None, end: datetime | None) -> float | None:
    a, b = _ts(start), _ts(end)
    if a is None or b is None:
        return None
    return max(0.0, b - a)


def _verdict(value: object) -> Verdict | None:
    if isinstance(value, Verdict):
        return value
    try:
        return Verdict(str(value))
    except ValueError:
        return None


def _status_text(value: object) -> str:
    """Enum or plain string status as its wire value (``InvariantOut.review_status`` is a string)."""
    return str(getattr(value, "value", value))


def _api_error(exc: BugCloneAPIError) -> str:
    code = getattr(exc, "code", None) or exc.__class__.__name__
    status = getattr(exc, "status_code", None)
    return f"{code} (HTTP {status})" if status else str(code)


def _typed_refusal(code: object) -> ErrorCode | None:
    try:
        typed = ErrorCode(str(code).strip())
    except ValueError:
        return None
    return typed if typed in REFUSAL_CODES else None


def refusal_from_error(exc: BugCloneAPIError) -> ErrorCode | None:
    """The typed refusal of a 4xx API error (e.g. ``VALIDATION_FAILED`` HTTP 422); none for 5xx,
    transport failures or other codes."""
    status = getattr(exc, "status_code", None)
    if status is None or not 400 <= status < 500:
        return None
    return _typed_refusal(getattr(exc, "code", None))


def refusal_from_campaign(status: CampaignStatus, stop_reason: str | None) -> ErrorCode | None:
    """The typed refusal a FAILED campaign names at the start of its stop reason (``CODE: message``)."""
    if status != CampaignStatus.FAILED or not stop_reason:
        return None
    head, sep, _ = stop_reason.partition(":")
    return _typed_refusal(head) if sep else None


def signature_from(results: list[OracleResult]) -> SignatureObs | None:
    """The observed failure signature: first matched failure, else first result with a signature."""
    ordered = [r for r in results if not r.is_negative_control and r.observed_signature is not None]
    ordered.sort(key=lambda r: (r.outcome.value != "MATCHED_FAILURE", r.run_index))
    if not ordered:
        return None
    sig = ordered[0].observed_signature
    assert sig is not None
    return SignatureObs(
        kind=sig.kind,
        operation_id=sig.operation_id,
        failed_check_ids=sorted(set(sig.failed_check_ids)),
        stable_markers=sorted(set(sig.stable_markers)),
        http_status=sig.http_status,
        error_code=sig.error_code,
    )


def analysis_pending(analysis: object) -> bool:
    """Whether an analysis is still being computed.

    ``AnalysisOut.status`` says so (``PENDING``/``RUNNING``); servers that leave it null are read
    from the "poll again" warning they put on an unfinished analysis.
    """
    status = getattr(analysis, "status", None)
    if status is not None:
        return str(status) in ANALYSIS_IN_PROGRESS
    return any("poll again" in warning for warning in getattr(analysis, "warnings", []) or [])


def campaign_model_calls(campaign: object) -> int | None:
    """``CampaignOut.llm_calls`` (contracts 0.11; null = not counted), else ``coverage_summary["llm_calls"]``."""
    value = getattr(campaign, "llm_calls", None)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    summary = getattr(campaign, "coverage_summary", None) or {}
    legacy = summary.get("llm_calls") if isinstance(summary, dict) else None
    return legacy if isinstance(legacy, int) and not isinstance(legacy, bool) and legacy >= 0 else None


def budget_from(usage: BudgetUsage, price_per_1k_tokens: float | None) -> BudgetObs:
    cost = None if price_per_1k_tokens is None else round(usage.tokens / 1000.0 * price_per_1k_tokens, 6)
    exhausted = (
        usage.candidate_runs >= usage.candidate_limit > 0
        or usage.wall_seconds_used >= usage.wall_seconds_limit > 0
        or (usage.llm_call_limit > 0 and usage.llm_calls >= usage.llm_call_limit)
        or (usage.token_limit > 0 and usage.tokens >= usage.token_limit)
    )
    return BudgetObs(
        wall_seconds_used=usage.wall_seconds_used,
        wall_seconds_limit=usage.wall_seconds_limit,
        candidate_runs=usage.candidate_runs,
        candidate_limit=usage.candidate_limit,
        llm_calls=usage.llm_calls,
        llm_call_limit=usage.llm_call_limit,
        tokens=usage.tokens,
        token_limit=usage.token_limit,
        cost_estimate_usd=cost,
        exhausted=exhausted,
    )


def dataset_from(report: ReportOut, digest: str | None) -> DatasetObs:
    ds = report.dataset
    if ds is None:
        return DatasetObs(reference_digest=digest)
    return DatasetObs(
        data_mode=ds.data_mode.value,
        status=ds.status,
        baseline_rows=ds.baseline_rows,
        baseline_bytes=ds.baseline_bytes,
        final_rows=ds.final_rows,
        final_bytes=ds.final_bytes,
        synthetic=ds.synthetic,
        iterations=ds.iterations,
        tested_removals=ds.coverage.tested_removals,
        total_removals=ds.coverage.total_removals,
        one_minimal=ds.coverage.one_minimal,
        reference_digest=digest,
    )


def scan_for_canaries(blobs: dict[str, bytes], canaries: list[str]) -> tuple[int, list[str]]:
    """Exact canary occurrences in exported bytes (zip members are scanned individually)."""
    leaks = 0
    checked: list[str] = []
    needles = [c.encode("utf-8") for c in canaries]
    for name, data in blobs.items():
        members: dict[str, bytes] = {name: data}
        if data[:4] == b"PK\x03\x04":
            try:
                with zipfile.ZipFile(io.BytesIO(data)) as archive:
                    members = {f"{name}!{info.filename}": archive.read(info) for info in archive.infolist()}
            except (zipfile.BadZipFile, OSError, ValueError):
                members = {name: data}
        for member, payload in members.items():
            checked.append(member)
            leaks += sum(payload.count(needle) for needle in needles)
    return leaks, checked


T = TypeVar("T")
CapsuleCheck = Callable[[Path, CaseInput], Awaitable[T]]


class _ExportRefused(Exception):
    """The capsule was not exported (product decision or not ready): replay and fix are not attempted."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _Blocked(Exception):
    def __init__(self, reason: str, remediation: str = APPROVE_REMEDIATION) -> None:
        super().__init__(reason)
        self.reason = reason
        self.remediation = remediation


class SdkBackend:
    """Backend over a :class:`bugclone_sdk.BugCloneClient` (running stack or embedded API)."""

    name = "stack"
    simulated = False

    def __init__(
        self,
        client: BugCloneClient,
        options: StackOptions | None = None,
        *,
        clock: Callable[[], float] = time.perf_counter,
        sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    ) -> None:
        self.client = client
        self.options = options or StackOptions()
        self._clock = clock
        self._sleep = sleep
        self._projects: dict[str, str] = {}
        self._sources: dict[tuple[str, Revision], str] = {}
        # Cases of one app run concurrently: the first one creates the shared project and sources,
        # the others wait (a second request with an idempotency key still in progress gets 409).
        self._project_lock = anyio.Lock()
        self._source_lock = anyio.Lock()
        self._repos: dict[str, DemoRepo] = dict(self.options.demo_repos)
        #: Optional local replay / fix verification of a downloaded capsule (in-process backend).
        self.capsule_replayer: CapsuleCheck[ReplayObs] | None = None
        self.fix_verifier: CapsuleCheck[FixObs] | None = None

    # ------------------------------------------------------------------ lifecycle
    async def open(self) -> None:
        try:
            await self.client.get_capabilities()
        except Unauthenticated as exc:
            raise BenchBlocked(
                "the BugClone API rejected the token",
                "set BUGCLONE_TOKEN (or BUGCLONE_HOME with a token file) for a human operator account",
            ) from exc
        except (ConnectionFailed, ServerUnavailable) as exc:
            raise BenchBlocked(
                "the BugClone API is not reachable",
                "start the stack (`just up` or `bugclone up`) and set BUGCLONE_API_URL, or use --in-process",
            ) from exc
        if self.options.demo_repos_file is not None:
            self._repos.update(load_demo_repos_file(self.options.demo_repos_file))

    async def close(self) -> None:
        await self.client.aclose()

    def _work_dir(self) -> Path:
        if self.options.work_dir is None:
            self.options.work_dir = Path(tempfile.mkdtemp(prefix="bugclone-bench-"))
        self.options.work_dir.mkdir(parents=True, exist_ok=True)
        return self.options.work_dir

    def demo_repo(self, app: str) -> DemoRepo:
        self._ensure_repos([app])
        return self._repos[app]

    def _ensure_repos(self, apps: list[str]) -> None:
        missing = [a for a in apps if a not in self._repos]
        if not missing:
            return
        if self.options.demo_home is None:
            raise BenchBlocked(
                f"no demo repositories for {', '.join(sorted(missing))}",
                "pass --demo-repos <json> (scripts/demo/setup_demo_repos.py output) or --demo-home <dir>",
            )
        if self.options.demo_builder == "script":
            self._repos.update(setup_demo_repos(self.options.demo_home, missing))
        else:
            self._repos.update(build_bench_repos(self.options.demo_home, missing))

    async def _project(self, app: str) -> str:
        async with self._project_lock:
            if app not in self._projects:
                slug = f"{self.options.project_prefix}-{app}"[:63].rstrip("-")
                project = await self.client.create_project(
                    name=f"BugCloneBench {app}", slug=slug, idempotency_key=f"bench-project-{slug}"
                )
                self._projects[app] = project.id
            return self._projects[app]

    async def _source(self, app: str, revision: Revision) -> str:
        key = (app, revision)
        project_id = await self._project(app)
        async with self._source_lock:
            if key not in self._sources:
                self._ensure_repos([app])
                repo = self._repos[app]
                if self.options.upload_snapshots and revision in (Revision.BUGGED, Revision.FIXED):
                    body = await self._snapshot_source(project_id, app, revision, repo)
                else:
                    body = SourceCreate(
                        kind=SourceKind.GIT_REVISION,
                        repo_path=repo.path,
                        commit=repo.commit(revision),
                        license_note=DEMO_LICENSE_NOTE,
                    )
                source = await self.client.create_source(
                    project_id,
                    body,
                    idempotency_key=f"bench-source-{self.options.project_prefix}-{app}-{revision.value}",
                )
                self._sources[key] = source.id
            return self._sources[key]

    async def _snapshot_source(self, project_id: str, app: str, revision: Revision, repo: DemoRepo) -> SourceCreate:
        """Upload ``git archive`` of the revision (role ``source_snapshot``) and describe it as a
        ``workspace_snapshot`` source; the API scans and validates the upload before it can be registered."""
        commit = repo.commit(revision)
        tar_path = self._work_dir() / f"snapshot-{app}-{revision.value}.tar"
        await anyio.to_thread.run_sync(git_archive, repo.path, commit, tar_path)
        artifact = await self.client.upload_artifact(
            project_id,
            tar_path,
            role=ArtifactRole.SOURCE_SNAPSHOT,
            media_type="application/x-tar",
            idempotency_key=f"bench-snapshot-{self.options.project_prefix}-{app}-{revision.value}",
        )
        deadline = self._clock() + self.options.snapshot_timeout_s
        while artifact.status == ArtifactStatus.QUARANTINED:
            if self._clock() > deadline:
                raise BenchBlocked(
                    f"the {app} {revision.value} source snapshot stayed quarantined",
                    "check that the API's artifact scanner is running, then retry",
                )
            await self._sleep(self.options.poll_interval_s)
            artifact = await self.client.get_artifact(artifact.id)
        if artifact.status not in (ArtifactStatus.VALIDATED, ArtifactStatus.PUBLISHED):
            raise BenchBlocked(
                f"the {app} {revision.value} source snapshot was {_status_text(artifact.status)}",
                "inspect the artifact's validation result in the web UI",
            )
        return SourceCreate(
            kind=SourceKind.WORKSPACE_SNAPSHOT,
            snapshot_artifact_id=artifact.id,
            commit=commit,
            license_note=DEMO_LICENSE_NOTE,
        )

    # ------------------------------------------------------------------ approvals
    async def _approve(self, approval_id: str) -> bool:
        """Decide a pending approval the benchmark may decide. ``False`` when it was already decided."""
        approval = await self.client.get_approval(approval_id)
        status = getattr(approval, "status", ApprovalStatus.PENDING)
        if status != ApprovalStatus.PENDING:
            return False
        if not self.options.approve:
            raise _Blocked(f"approval {approval.approval_type.value} pending")
        if approval.approval_type not in self.options.approval_types:
            raise _Blocked(
                f"approval {approval.approval_type.value} is outside the benchmark's approval scope",
                "decide it manually; the benchmark only approves its own plans, datasets, exports and campaigns",
            )
        await self.client.decide_approval(
            approval_id,
            ApprovalDecision(
                decision="approve",
                reviewed_scope_hash=approval.scope_hash,
                comment="BugCloneBench operator approval (benchmark-owned fictional case)",
            ),
            idempotency_key=f"bench-approve-{approval_id}",
        )
        return True

    # ------------------------------------------------------------------ reproduction
    async def run_case(self, item: CaseInput) -> CaseResult:
        counters = {"approvals": 0}
        try:
            return await self._run_case(item, counters)
        except BenchBlocked as exc:
            return blocked_case(item, exc.reason, exc.remediation, approvals_granted=counters["approvals"])
        except _Blocked as exc:
            return blocked_case(item, exc.reason, exc.remediation, approvals_granted=counters["approvals"])
        except (ConnectionFailed, ServerUnavailable) as exc:
            return case_result(
                item,
                ResultStatus.ERROR,
                error=f"API unavailable: {_api_error(exc)}",
                approvals_granted=counters["approvals"],
            )
        except BugCloneAPIError as exc:
            return case_result(
                item, ResultStatus.ERROR, error=f"API error: {_api_error(exc)}", approvals_granted=counters["approvals"]
            )
        except TimeoutError:
            return case_result(
                item,
                ResultStatus.TIMEOUT,
                error="a BugClone call did not finish in time",
                approvals_granted=counters["approvals"],
            )
        except Exception as exc:  # one broken case must not abort the whole benchmark; class name only
            return case_result(
                item,
                ResultStatus.ERROR,
                error=f"benchmark backend failure: {exc.__class__.__name__}",
                approvals_granted=counters["approvals"],
            )

    async def _run_case(self, item: CaseInput, counters: dict[str, int]) -> CaseResult:
        case = item.case
        client = self.client
        project_id = await self._project(case.app)
        try:
            source_id = await self._source(case.app, case.revision)
        except BugCloneAPIError as exc:
            if case.revision == Revision.UNAVAILABLE:
                # The product refused a source that cannot exist: a correct, non-VERIFIED infrastructure outcome.
                return case_result(item, ResultStatus.ERROR, error=f"source rejected: {_api_error(exc)}")
            raise
        case_out = await client.create_case(
            project_id,
            CaseCreate(
                title=case.report.title,
                description=case.report.description,
                category=case.report.case_category,
                expected=PredicateText(kind="text", text=case.report.expected) if case.report.expected else None,
                observed=PredicateText(kind="text", text=case.report.observed) if case.report.observed else None,
                source_id=source_id,
                data_mode=case.plan.data_mode,
                budgets=case.plan.budgets,
                idempotency_key=item.key("case"),
            ),
        )
        for index, evidence in enumerate(item.evidence):
            artifact = await client.upload_artifact(
                project_id,
                evidence.data,
                role=evidence.role,
                media_type=evidence.media_type,
                filename=evidence.filename,
                idempotency_key=item.key("evidence", str(index)),
            )
            await client.attach(case_out.id, artifact.id, evidence.role)
        reference_id: str | None = None
        if item.reference is not None:
            artifact = await client.upload_artifact(
                project_id,
                item.reference.fixture_bytes(),
                role=ArtifactRole.REFERENCE_DATASET,
                media_type="application/json",
                filename=f"{case.id}.fixture.json",
                idempotency_key=item.key("reference"),
            )
            reference_id = artifact.id
        privacy = PrivacyObs(canaries_seeded=len(item.canaries))

        if case.plan.mode == "analyze":
            return await self._analysis_only(item, case_out.id, privacy)

        assert item.oracle is not None
        plan = TestPlan(
            plan_id=f"bench-{case.id}"[:120],
            case_id=case_out.id,
            oracle=item.oracle,
            fixture_strategy=FixtureStrategy(
                data_mode=case.plan.data_mode.value,
                root_tables=list(item.root_tables),
                predicates=list(item.predicates),
                reference_dataset_artifact_id=reference_id,
            ),
            provenance=PlanProvenance(planner="template"),
        )
        submitted = await client.submit_plan(case_out.id, plan, idempotency_key=item.key("plan"))
        if submitted.plan_approval_id and await self._approve(submitted.plan_approval_id):
            counters["approvals"] += 1
        plan_id = submitted.plan.plan_id if submitted.plan is not None else plan.plan_id

        started = self._clock()
        run = await client.start_run(
            case_out.id,
            RunCreate(
                kind=RunKind.REPRODUCE,
                data_mode=case.plan.data_mode,
                plan_id=plan_id,
                budgets=case.plan.budgets,
                reference_dataset_artifact_id=reference_id,
                idempotency_key=item.key("run"),
                reason="BugCloneBench case",
            ),
        )
        timing = TimingObs(enqueue_s=round(self._clock() - started, 6))
        run, timed_out = await self._wait_run(run, timing, counters, self.options.case_timeout_s)
        if timed_out:
            await self._cancel(run.id, item.key("cancel"))
            return case_result(
                item,
                ResultStatus.TIMEOUT,
                run_id=run.id,
                run_status=run.status.value,
                timing=timing,
                budget=budget_from(run.budget, self.options.price_per_1k_tokens),
                approvals_granted=counters["approvals"],
                privacy=privacy,
                error=f"no terminal state within {self.options.case_timeout_s:.0f} s (run cancelled)",
            )
        return await self._collect(item, run, timing, counters, privacy, source_id)

    async def _analysis_only(self, item: CaseInput, case_id: str, privacy: PrivacyObs) -> CaseResult:
        """Insufficient-information cases: the product's analysis answer, no plan is approved for it."""
        analysis = await self.client.analyze_case(case_id, idempotency_key=item.key("analyze"))
        deadline = self._clock() + self.options.case_timeout_s
        while analysis_pending(analysis):
            if self._clock() >= deadline:
                return case_result(item, ResultStatus.TIMEOUT, privacy=privacy, error="analysis did not finish in time")
            await self._sleep(self.options.poll_interval_s)
            analysis = await self.client.get_analysis(case_id)
        if getattr(analysis, "status", None) == "FAILED":
            return case_result(
                item, ResultStatus.ERROR, privacy=privacy, run_status="ANALYSIS_ONLY", error="analysis ended FAILED"
            )
        verdict = _verdict(analysis.verdict_hint) or Verdict.NOT_EVALUATED
        return case_result(
            item,
            ResultStatus.COMPLETED,
            verdict=verdict,
            privacy=privacy,
            run_status="ANALYSIS_ONLY",
        )

    async def _wait_run(
        self, run: RunOut, timing: TimingObs, counters: dict[str, int], timeout_s: float
    ) -> tuple[RunOut, bool]:
        deadline = self._clock() + timeout_s
        decided: set[str] = set()
        while not is_run_terminal(run.status):
            if run.status == RunStatus.WAITING_INPUT:
                return run, False
            if run.status == RunStatus.WAITING_APPROVAL and run.pending_approval_id:
                if run.pending_approval_id not in decided:
                    try:
                        granted = await self._approve(run.pending_approval_id)
                    except _Blocked:
                        await self._cancel(run.id, f"bench-cancel-{run.id}")
                        raise
                    decided.add(run.pending_approval_id)
                    counters["approvals"] += int(granted)
            if self._clock() >= deadline:
                return run, True
            await self._sleep(min(self.options.poll_interval_s, max(0.05, float(run.next_poll_seconds))))
            started = self._clock()
            run = await self.client.get_run(run.id)
            if len(timing.read_latency_ms) < MAX_READ_SAMPLES:
                timing.read_latency_ms.append(round((self._clock() - started) * 1000.0, 3))
        return run, False

    async def _cancel(self, run_id: str, key: str) -> None:
        try:
            await self.client.cancel_run(run_id, idempotency_key=key)
        except BugCloneAPIError:
            return

    async def _oracle_results(self, run_id: str) -> list[OracleResult]:
        out: list[OracleResult] = []
        async for result in self.client.paginate(self.client.list_oracle_results, run_id):
            out.append(result)
            if len(out) >= MAX_ORACLE_RESULTS:
                break
        return out

    async def _setup_seconds(self, run: RunOut) -> float | None:
        """Seconds from run creation to its first baseline event.

        ``GET /runs/{id}/events`` answers one page (server default 100 events); a long run reaches its
        baseline after more than one page, so every page is read (``limit=1000``) until the first
        baseline event, bounded by ``MAX_RUN_EVENTS``.
        """
        seen = 0
        try:
            async for event in self.client.paginate(self.client.list_run_events, run.id, limit=EVENT_PAGE_LIMIT):
                stage = event.stage.value if event.stage is not None else None
                if stage == "baseline" or event.state == RunStatus.BASELINE:
                    return _elapsed(run.created_at, event.occurred_at)
                seen += 1
                if seen >= MAX_RUN_EVENTS:
                    return None
        except BugCloneAPIError:
            return None
        return None

    async def _collect(
        self,
        item: CaseInput,
        run: RunOut,
        timing: TimingObs,
        counters: dict[str, int],
        privacy: PrivacyObs,
        source_id: str,
    ) -> CaseResult:
        case = item.case
        if run.status == RunStatus.WAITING_INPUT:
            await self._cancel(run.id, item.key("cancel-input"))
            timing.time_to_verdict_s = _elapsed(run.created_at, run.finished_at or datetime.now(run.created_at.tzinfo))
            return case_result(
                item,
                ResultStatus.COMPLETED,
                run_id=run.id,
                run_status=run.status.value,
                verdict=run.verdict or Verdict.NEEDS_INPUT,
                timing=timing,
                budget=budget_from(run.budget, self.options.price_per_1k_tokens),
                approvals_granted=counters["approvals"],
                privacy=privacy,
                error=run.waiting_reason,
            )
        report = await self.client.get_report(run.id)
        oracle_results = await self._oracle_results(run.id)
        timing.setup_s = await self._setup_seconds(run)
        timing.time_to_verdict_s = _elapsed(run.created_at, run.finished_at)
        verdict = run.verdict
        status = ResultStatus.COMPLETED if run.status == RunStatus.COMPLETED else ResultStatus.ERROR
        replay = ReplayObs()
        fix = FixObs()
        capsule_id = run.capsule_id
        if verdict == Verdict.VERIFIED_REPRODUCTION and (
            (case.flags.replay and self.options.replay)
            or (case.flags.fix_verification and self.options.verify_fix)
            or item.canaries
        ):
            capsule_id, replay, fix, privacy = await self._capsule_checks(
                item, run, report, counters, privacy, source_id
            )
        elif item.canaries:
            leaks, checked = scan_for_canaries({"report.json": report.model_dump_json().encode("utf-8")}, item.canaries)
            privacy = privacy.model_copy(update={"leaks": leaks, "checked": checked})
        return case_result(
            item,
            status,
            verdict=verdict,
            run_status=run.status.value,
            run_id=run.id,
            capsule_id=capsule_id,
            matched_replays=report.verification.matched_replays,
            total_replays=report.verification.total_replays,
            negative_control=report.verification.negative_control,
            signature=signature_from(oracle_results or list(report.oracle_results)),
            dataset=dataset_from(report, item.reference.digest if item.reference else None),
            candidates=run.budget.candidate_runs,
            oracle_runs=len(oracle_results) if oracle_results else len(report.oracle_results),
            budget=budget_from(report.budget, self.options.price_per_1k_tokens),
            timing=timing,
            replay=replay,
            fix=fix,
            privacy=privacy,
            approvals_granted=counters["approvals"],
            error=None if status == ResultStatus.COMPLETED else f"run ended {run.status.value}",
        )

    # ------------------------------------------------------------------ capsules
    async def _capsule(self, item: CaseInput, run: RunOut, counters: dict[str, int]) -> str:
        """Request the capsule and wait for its artifact, deciding the export approval when allowed."""
        capsule = await self.client.request_capsule(
            run.id, CapsuleCreate(idempotency_key=item.key("capsule")), idempotency_key=item.key("capsule")
        )
        decided: set[str] = set()
        deadline = self._clock() + self.options.case_timeout_s
        while True:
            if capsule.revoked or capsule.verification_state == CapsuleVerificationState.BLOCKED:
                raise _ExportRefused(
                    "the product refused the export (privacy gate or revocation)"
                    if capsule.verification_state == CapsuleVerificationState.BLOCKED
                    else "the capsule was revoked"
                )
            # ``pending_approval_id`` names the capsule's EXPORT_CAPSULE approval and stays set after the
            # decision; ``_approve`` only decides it while it is still PENDING.
            if capsule.pending_approval_id and capsule.pending_approval_id not in decided:
                if await self._approve(capsule.pending_approval_id):
                    counters["approvals"] += 1
                decided.add(capsule.pending_approval_id)
            if capsule.artifact_id:
                return capsule.id
            if self._clock() >= deadline:
                raise _ExportRefused(f"capsule not ready within {self.options.case_timeout_s:.0f} s")
            await self._sleep(self.options.poll_interval_s)
            capsule = await self.client.get_capsule(capsule.id)

    async def _download_capsule(self, capsule_id: str, target: Path) -> Path:
        """Download the capsule archive; the server re-checks the export approval on the download link.

        ``BugCloneClient.download_capsule`` refuses client-side whenever ``pending_approval_id`` is set,
        which the API keeps after the approval was decided (see README, Contract gaps), so the archive
        is fetched through ``download_artifact_to`` when the SDK offers it.
        """
        downloader = getattr(self.client, "download_artifact_to", None)
        if downloader is None:
            return await self.client.download_capsule(capsule_id, target, overwrite=True)
        capsule = await self.client.get_capsule(capsule_id)
        if not capsule.artifact_id:
            raise _ExportRefused("capsule archive not ready")
        path: Path = await downloader(capsule.artifact_id, target, overwrite=True)
        return path

    async def _follow(self, run: RunOut, counters: dict[str, int]) -> RunOut:
        timing = TimingObs()
        run, timed_out = await self._wait_run(run, timing, counters, self.options.case_timeout_s)
        if timed_out:
            await self._cancel(run.id, f"bench-cancel-{run.id}")
        return run

    async def _capsule_checks(
        self,
        item: CaseInput,
        run: RunOut,
        report: ReportOut,
        counters: dict[str, int],
        privacy: PrivacyObs,
        source_id: str,
    ) -> tuple[str | None, ReplayObs, FixObs, PrivacyObs]:
        case = item.case
        replay = ReplayObs()
        fix = FixObs()
        try:
            capsule_id = await self._capsule(item, run, counters)
        except (_Blocked, _ExportRefused, ApprovalRequired, Forbidden) as exc:
            detail = exc.reason if isinstance(exc, _Blocked | _ExportRefused) else "export approval required"
            replay = ReplayObs(attempted=False, detail=f"not attempted: {detail}")
            fix = FixObs(attempted=False, detail=f"not attempted: {detail}")
            if item.canaries:
                leaks, checked = scan_for_canaries(
                    {"report.json": report.model_dump_json().encode("utf-8")}, item.canaries
                )
                privacy = privacy.model_copy(update={"leaks": leaks, "checked": checked})
            return run.capsule_id, replay, fix, privacy.model_copy(update={"detail": f"capsule not exported: {detail}"})

        local_checks = self.capsule_replayer is not None or self.fix_verifier is not None
        capsule_path: Path | None = None
        if item.canaries or local_checks:
            target = self._work_dir() / f"{case.id}.bcz"
            try:
                capsule_path = await self._download_capsule(capsule_id, target)
            except (ApprovalRequired, Forbidden, NotFound) as exc:
                privacy = privacy.model_copy(update={"detail": f"capsule download refused: {_api_error(exc)}"})
        try:
            if item.canaries and capsule_path is not None:
                blobs = {
                    "report.json": report.model_dump_json().encode("utf-8"),
                    capsule_path.name: await anyio.Path(capsule_path).read_bytes(),
                }
                leaks, checked = scan_for_canaries(blobs, item.canaries)
                privacy = privacy.model_copy(update={"leaks": leaks, "checked": checked})

            if case.flags.replay and self.options.replay:
                if self.capsule_replayer is not None:
                    replay = (
                        await self.capsule_replayer(capsule_path, item)
                        if capsule_path is not None
                        else ReplayObs(detail="not attempted: capsule not downloaded")
                    )
                else:
                    replay_run = await self.client.replay_capsule(
                        capsule_id,
                        ReplayRequest(source_id=source_id, idempotency_key=item.key("replay")),
                        idempotency_key=item.key("replay"),
                    )
                    replay_run = await self._follow(replay_run, counters)
                    replay = ReplayObs(
                        attempted=True,
                        verdict=replay_run.verdict,
                        success=replay_run.verdict == Verdict.VERIFIED_REPRODUCTION,
                        detail=replay_run.status.value,
                    )

            if case.flags.fix_verification and self.options.verify_fix:
                if self.fix_verifier is not None:
                    fix = (
                        await self.fix_verifier(capsule_path, item)
                        if capsule_path is not None
                        else FixObs(detail="not attempted: capsule not downloaded")
                    )
                else:
                    fixed_source = await self._source(case.app, Revision.FIXED)
                    fix_run = await self.client.verify_fix(
                        capsule_id,
                        VerifyFixRequest(source_id=fixed_source, idempotency_key=item.key("verify-fix")),
                        idempotency_key=item.key("verify-fix"),
                    )
                    fix_run = await self._follow(fix_run, counters)
                    expected = case.truth.fix_verdict
                    fix = FixObs(
                        attempted=True,
                        fix_verdict=fix_run.fix_verdict,
                        success=None if expected is None else fix_run.fix_verdict == expected,
                        detail=fix_run.status.value,
                    )
        finally:
            if capsule_path is not None:
                await anyio.Path(capsule_path).unlink(missing_ok=True)
        return capsule_id, replay, fix, privacy

    # ------------------------------------------------------------------ discovery
    async def run_scenario(self, item: ScenarioInput) -> DiscoveryResult:
        counters = {"approvals": 0}
        try:
            return await self._run_scenario(item, counters)
        except (BenchBlocked, _Blocked) as exc:
            return blocked_scenario(item, exc.reason, exc.remediation, approvals_granted=counters["approvals"])
        except (ConnectionFailed, ServerUnavailable) as exc:
            return scenario_result(item, ResultStatus.ERROR, error=f"API unavailable: {_api_error(exc)}")
        except BugCloneAPIError as exc:
            return scenario_result(
                item, ResultStatus.ERROR, error=f"API error: {_api_error(exc)}", refusal_code=refusal_from_error(exc)
            )
        except TimeoutError:
            return scenario_result(item, ResultStatus.TIMEOUT, error="a BugClone call did not finish in time")
        except Exception as exc:  # one broken scenario must not abort the whole benchmark; class name only
            return scenario_result(
                item, ResultStatus.ERROR, error=f"benchmark backend failure: {exc.__class__.__name__}"
            )

    async def _run_scenario(self, item: ScenarioInput, counters: dict[str, int]) -> DiscoveryResult:
        scenario = item.scenario
        project_id = await self._project(scenario.app)
        try:
            source_id = await self._source(scenario.app, scenario.revision)
        except BugCloneAPIError as exc:
            if scenario.revision == Revision.UNAVAILABLE:
                return scenario_result(
                    item,
                    ResultStatus.ERROR,
                    error=f"source rejected: {_api_error(exc)}",
                    refusal_code=refusal_from_error(exc),
                )
            raise
        for invariant in item.invariants:
            try:
                created = await self.client.create_invariant(
                    project_id, invariant, idempotency_key=item.key("invariant", invariant.invariant_id)
                )
            except NotFound as exc:
                raise _Blocked(
                    f"discovery API not available on this server ({_api_error(exc)})",
                    DISCOVERY_REMEDIATION,
                ) from exc
            wanted = invariant.review_status.value
            status = _status_text(created.review_status)
            if status != wanted and wanted == "APPROVED":
                status = await self._approve_invariant(project_id, invariant, created, status, counters)
            if status != wanted and wanted == "APPROVED":
                raise _Blocked(
                    f"invariant {invariant.invariant_id} is {status}, not APPROVED",
                    "approve the benchmark invariants in the UI/CLI, then rerun the scenario",
                )
        spec = DiscoverySpec(
            project_id=project_id,
            source_ref=source_id,
            actor_profiles=list(scenario.spec.actor_profiles),
            allowed_capabilities=list(scenario.spec.allowed_capabilities),
            invariants=[i.invariant_id for i in item.invariants],
            strategies=list(scenario.spec.strategies),
            budget=scenario.spec.budget,
            seed=scenario.spec.seed,
            allowed_routes=list(scenario.spec.allowed_routes),
            allowed_operations=list(scenario.spec.allowed_operations),
        )
        started = self._clock()
        campaign = await self.client.create_campaign(
            project_id,
            CampaignCreate(spec=spec, idempotency_key=item.key("campaign")),
            idempotency_key=item.key("campaign"),
        )
        first_verified: float | None = None
        deadline = started + self.options.campaign_timeout_s
        decided: set[str] = set()
        while not is_campaign_terminal(campaign.status):
            if campaign.status == CampaignStatus.WAITING_APPROVAL and campaign.pending_approval_id:
                if campaign.pending_approval_id not in decided:
                    if await self._approve(campaign.pending_approval_id):
                        counters["approvals"] += 1
                    decided.add(campaign.pending_approval_id)
            elif campaign.status in WAITING_CAMPAIGN:
                break
            if first_verified is None and campaign.verified_findings > 0:
                first_verified = self._clock() - started
            if self._clock() >= deadline:
                await self._cancel_campaign(campaign.id, item.key("cancel"))
                return self._scenario_out(item, campaign, ResultStatus.TIMEOUT, [], {}, first_verified, counters)
            await self._sleep(self.options.poll_interval_s)
            campaign = await self.client.get_campaign(campaign.id)
        if first_verified is None and campaign.verified_findings > 0:
            first_verified = self._clock() - started
        if campaign.status not in WAITING_CAMPAIGN and await self._confirm_candidates(campaign.id, counters):
            campaign = await self.client.get_campaign(campaign.id)
            if first_verified is None and campaign.verified_findings > 0:
                first_verified = self._clock() - started
        findings: list[FindingObs] = []
        async for finding in self.client.paginate(self.client.list_campaign_findings, campaign.id):
            findings.append(
                FindingObs(
                    finding_id=finding.id,
                    status=finding.status,
                    invariant_id=finding.invariant_id,
                    duplicate_of=finding.duplicate_of,
                    confidence=finding.confidence,
                )
            )
        coverage: dict[str, CoverageObs] = {}
        try:
            report = await self.client.get_campaign_coverage(campaign.id)
            coverage = {
                m.metric_kind: CoverageObs(numerator=m.numerator, denominator=m.denominator) for m in report.metrics
            }
        except NotFound:
            coverage = {}
        replay_attempted = 0
        replay_success = 0
        if self.options.replay:
            for finding in findings:
                if finding.status != FindingStatus.VERIFIED_DEFECT:
                    continue
                replay_attempted += 1
                if await self._replay_finding(item, finding.finding_id, source_id, counters):
                    replay_success += 1
        status = ResultStatus.COMPLETED if campaign.status in ANSWERED_CAMPAIGN else ResultStatus.ERROR
        if campaign.status in WAITING_CAMPAIGN:
            await self._cancel_campaign(campaign.id, item.key("cancel-waiting"))
        return self._scenario_out(
            item,
            campaign,
            status,
            findings,
            coverage,
            first_verified,
            counters,
            replay_attempted=replay_attempted,
            replay_success=replay_success,
        )

    async def _confirm_candidates(self, campaign_id: str, counters: dict[str, int]) -> int:
        """Follow the reproduction run of every handed-off candidate to its verdict (BD-17).

        A finding becomes ``VERIFIED_DEFECT`` only when the reproduction run of its case ends
        ``VERIFIED_REPRODUCTION``; the API adopts that verdict when the finding is read. Without
        ``--approve`` the launch plans of those runs stay undecided and the candidates unconfirmed.
        The pending approvals are decided first so that the worker runs the reproductions in
        parallel; all of them share one ``case_timeout_s`` deadline. Returns the runs followed.
        """
        if not self.options.approve:
            return 0
        runs: list[RunOut] = []
        finding: FindingOut
        run: RunOut
        async for finding in self.client.paginate(self.client.list_campaign_findings, campaign_id):
            case_id = getattr(finding, "case_id", None)
            if finding.status not in CONFIRMABLE_FINDINGS or not case_id:
                continue
            latest = await self._reproduction_run(finding, case_id)
            if latest is None:
                continue
            if latest.status == RunStatus.WAITING_APPROVAL and latest.pending_approval_id:
                counters["approvals"] += int(await self._approve(latest.pending_approval_id))
            runs.append(latest)
        deadline = self._clock() + self.options.case_timeout_s
        for run in runs:
            run, timed_out = await self._wait_run(run, TimingObs(), counters, max(0.0, deadline - self._clock()))
            if timed_out:
                await self._cancel(run.id, f"bench-cancel-{run.id}")
        return len(runs)

    async def _reproduction_run(self, finding: FindingOut, case_id: str) -> RunOut | None:
        """The reproduction run that decides a handed-off finding (BD-17).

        ``FindingOut.reproduction_run_id`` (contracts 0.11) names it; servers without the field are
        served by the newest run of the finding's case, as before.
        """
        run_id = getattr(finding, "reproduction_run_id", None)
        if isinstance(run_id, str) and run_id:
            try:
                run: RunOut = await self.client.get_run(run_id)
                return run
            except NotFound:
                pass
        latest: RunOut | None = None
        async for candidate in self.client.paginate(self.client.list_runs, case_id):
            if latest is None or candidate.created_at >= latest.created_at:
                latest = candidate
        return latest

    async def _approve_invariant(
        self,
        project_id: str,
        invariant: InvariantSpec,
        created: InvariantOut,
        status: str,
        counters: dict[str, int],
    ) -> str:
        """Decide the pending ``APPROVE_INVARIANT`` approval of a reviewed suite invariant (BD-11).

        The server registers every new invariant version as ``PROPOSED`` and opens an
        ``APPROVE_INVARIANT`` approval. ``InvariantOut.approval_id`` (contracts 0.11) names it; for
        servers without the field it is found in the project approvals inbox through the scope material
        ``<invariant_id>@v<version>``. It is decided like every other benchmark approval (only with
        ``--approve``, bound to the reviewed scope hash), and the invariant is then read back so the
        recorded status is the server's, never assumed.
        """
        approval_id = getattr(created, "approval_id", None)
        if not (isinstance(approval_id, str) and approval_id):
            material = f"{invariant.invariant_id}@v{invariant.version}"
            pending = [
                approval
                for approval in await self._project_approvals(project_id, ApprovalType.APPROVE_INVARIANT)
                if approval.status == ApprovalStatus.PENDING and material in approval.scope.materials
            ]
            if not pending:
                return status
            approval_id = pending[0].id
        if await self._approve(approval_id):
            counters["approvals"] += 1
        record: InvariantOut
        async for record in self.client.paginate(self.client.list_invariants, project_id):
            if record.invariant_id == invariant.invariant_id and record.version == invariant.version:
                return _status_text(record.review_status)
        return status

    async def _project_approvals(self, project_id: str, approval_type: ApprovalType) -> list[ApprovalOut]:
        """``GET /projects/{id}/approvals?status=PENDING&approval_type=...`` (newest first, all pages).

        Uses ``BugCloneClient.list_project_approvals`` with :meth:`paginate` when the installed SDK has
        it, else the SDK's authenticated transport with the documented route (older SDK builds).
        """
        lister = getattr(self.client, "list_project_approvals", None)
        if lister is not None:
            out_items: list[ApprovalOut] = []
            async for approval in self.client.paginate(
                lister, project_id, status=ApprovalStatus.PENDING, approval_type=approval_type
            ):
                decoded = approval if isinstance(approval, ApprovalOut) else ApprovalOut.model_validate(approval)
                out_items.append(decoded)
                if len(out_items) >= MAX_APPROVAL_PAGES * 100:
                    break
            return out_items
        transport = getattr(self.client, "_t", None)
        if transport is None:
            return []
        out: list[ApprovalOut] = []
        cursor: str | None = None
        for _ in range(MAX_APPROVAL_PAGES):
            params: dict[str, str] = {"status": ApprovalStatus.PENDING.value, "approval_type": approval_type.value}
            if cursor:
                params["cursor"] = cursor
            response = await transport.request(
                "GET", f"/api/v1/projects/{quote(project_id, safe='')}/approvals", params=params
            )
            page = Page[ApprovalOut].model_validate(response.json())
            out.extend(page.items)
            if not page.next_cursor or page.next_cursor == cursor:
                break
            cursor = page.next_cursor
        return out

    async def _replay_finding(
        self, item: ScenarioInput, finding_id: str, source_id: str, counters: dict[str, int]
    ) -> bool:
        finding = await self.client.get_finding(finding_id)
        if not finding.capsule_id:
            return False
        try:
            run = await self.client.replay_capsule(
                finding.capsule_id,
                ReplayRequest(source_id=source_id, idempotency_key=item.key("replay", finding_id)),
                idempotency_key=item.key("replay", finding_id),
            )
        except (ApprovalRequired, Forbidden):
            return False
        run = await self._follow(run, counters)
        return run.verdict == Verdict.VERIFIED_REPRODUCTION

    async def _cancel_campaign(self, campaign_id: str, key: str) -> None:
        try:
            await self.client.cancel_campaign(campaign_id, idempotency_key=key)
        except BugCloneAPIError:
            return

    def _scenario_out(
        self,
        item: ScenarioInput,
        campaign: CampaignOut,
        status: ResultStatus,
        findings: list[FindingObs],
        coverage: dict[str, CoverageObs],
        first_verified: float | None,
        counters: dict[str, int],
        *,
        replay_attempted: int = 0,
        replay_success: int = 0,
    ) -> DiscoveryResult:
        llm_calls = campaign_model_calls(campaign)
        return scenario_result(
            item,
            status,
            campaign_id=campaign.id,
            campaign_status=campaign.status.value,
            stop_reason=campaign.stop_reason,
            findings=findings,
            time_to_first_verified_s=None if first_verified is None else round(first_verified, 3),
            wall_s=_elapsed(campaign.started_at, campaign.finished_at),
            actions=campaign.actions_done,
            episodes=campaign.episodes_done,
            model_calls=llm_calls,
            coverage=coverage,
            replay_attempted=replay_attempted,
            replay_success=replay_success,
            approvals_granted=counters["approvals"],
            error=None
            if status == ResultStatus.COMPLETED
            else f"campaign ended {campaign.status.value}: {campaign.stop_reason or 'no stop reason'}",
            refusal_code=None
            if status != ResultStatus.ERROR
            else refusal_from_campaign(campaign.status, campaign.stop_reason),
        )
