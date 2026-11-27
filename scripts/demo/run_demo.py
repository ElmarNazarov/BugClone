#!/usr/bin/env python3
"""Full-stack demo: the Demo Order System from a bug report to a verified fix (``just demo``).

Drives the RUNNING stack (``just up``) through ``bugclone_sdk`` and the command line tools only:

1. connect (``/readyz``, ``/me``) with ``BUGCLONE_API_URL`` and ``BUGCLONE_TOKEN`` or
   ``{BUGCLONE_HOME}/token``;
2. build the two-commit demo repository (``setup_demo_repos.py``) and ``git archive`` the bugged and
   the fixed commit;
3. create a project, upload both snapshots (``source_snapshot``) and register them as
   ``workspace_snapshot`` sources;
4. create the over-shipment case and attach a synthetic log as evidence;
5. analyze the case and print observations, hypotheses, missing inputs and the proposed plan;
6. approve the plan as the human operator (the approval scope and its hash are printed first);
7. run to a verdict, reviewing every approval the run asks for (for example dependency egress
   for the demo image build); the run must end ``COMPLETED`` / ``VERIFIED_REPRODUCTION``;
8. request the capsule export, approve it, download the ``.bcz`` and verify it with
   ``bugclone capsule verify`` against the manifest hash recorded by the API (and the stack's
   signing key when ``--public-key`` / ``--stack-project`` is given);
9. replay the capsule offline with ``python -m bugclone_orchestrator replay`` (no API, no LLM);
10. verify the fix against the patched commit (``POST /capsules/{id}/verify-fix``);
11. print a summary (verdicts, minimal dataset size, capsule, timings).

Approvals are human decisions. On a terminal the script asks before each one; ``--yes`` approves
them non-interactively, which is the operator's explicit decision to approve exactly the scopes the
script prints. Without a terminal and without ``--yes`` it stops at the first approval.

Exit codes: 0 every step succeeded; 1 a step failed or a verdict was not the expected one; 2 blocked
(missing prerequisite, declined approval, missing input); 3 timeout. The failing step and the exact
reason are printed on stderr. Only synthetic demo data is used; tokens are never printed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

from bugclone_domain.enums import (
    ApprovalStatus,
    ApprovalType,
    ArtifactStatus,
    CapsuleVerificationState,
    FixVerdict,
    RunStatus,
    SourceKind,
    Verdict,
)
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import AnalysisOut, ApprovalOut, RunOut, SourceCreate, VerifyFixRequest
from bugclone_domain.models.approvals import ApprovalDecision
from bugclone_domain.models.oracle import TestPlan
from bugclone_domain.state import is_run_terminal
from bugclone_sdk import BugCloneAPIError, BugCloneClient

REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO = "demo-order-system"
SETUP_SCRIPT = REPO_ROOT / "scripts" / "demo" / "setup_demo_repos.py"
APPROVED_ORACLE = REPO_ROOT / "examples" / DEMO / "oracle.yaml"
CAPSULE_PUBLIC_KEY = "/var/lib/bugclone/keys/capsule-ed25519.pub.pem"
DEFAULT_ENGINE_IMAGE = "bugclone/engine:dev"

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BLOCKED = 2
EXIT_TIMEOUT = 3

CASE_TITLE = "Shipping an open order ships more than was ordered"
CASE_DESCRIPTION = (
    "Order 1042 was ordered 15 units and 12 were already shipped. POST /orders/1042/ship with "
    "quantity: 6 succeeded and GET /orders/1042 now shows Shipped 18 / Ordered 15. "
    "Shipped must never exceed ordered."
)
CASE_EXPECTED = "shipped <= ordered"
CASE_OBSERVED = "Shipped 18 / Ordered 15"
# Synthetic evidence: what a support engineer would paste from the service log.
EVIDENCE_LOG = (
    "2026-01-07T10:15:02Z INFO order-service request POST /orders/1042/ship quantity=6 status=201\n"
    "2026-01-07T10:15:03Z INFO order-service request GET /orders/1042 status=200 ordered=15 shipped=18\n"
    "2026-01-07T10:15:03Z WARN order-service order 1042 shipped quantity exceeds ordered quantity\n"
)


class DemoError(Exception):
    """A demo step could not complete; ``exit_code`` distinguishes failed / blocked / timeout."""

    def __init__(self, step: str, reason: str, exit_code: int = EXIT_FAILED) -> None:
        super().__init__(f"{step}: {reason}")
        self.step = step
        self.reason = reason
        self.exit_code = exit_code


@dataclass
class DemoOptions:
    api_url: str | None = None
    home: Path | None = None
    work_dir: Path | None = None
    approve_all: bool = False
    plan: str = "auto"  # auto | analysis | approved-oracle
    public_key: Path | None = None
    stack_project: str | None = None
    timeout_s: float = 3600.0
    offline_replay: bool = True
    verify_fix: bool = True
    interactive: bool | None = None  # None: ask when stdin is a terminal


@dataclass
class ApprovalRecord:
    approval_id: str
    approval_type: str
    scope_hash: str
    action: str
    decided_by: str


@dataclass
class DemoSummary:
    api_url: str
    project_id: str = ""
    case_id: str = ""
    run_id: str = ""
    bugged_commit: str = ""
    fixed_commit: str = ""
    plan_id: str = ""
    plan_source: str = ""
    run_status: str = ""
    verdict: str = ""
    matched_replays: int = 0
    total_replays: int = 0
    negative_control: str = ""
    dataset_status: str = ""
    baseline_rows: int | None = None
    final_rows: int | None = None
    final_bytes: int | None = None
    reduction_ratio: float | None = None
    capsule_id: str = ""
    capsule_manifest_hash: str = ""
    capsule_path: str = ""
    capsule_bytes: int = 0
    capsule_signature_verified: bool | None = None
    offline_replay_verdict: str = ""
    offline_replay_matches_capsule: bool | None = None
    offline_negative_control: str = ""
    fix_run_id: str = ""
    fix_verdict: str = ""
    approvals: list[ApprovalRecord] = field(default_factory=list)
    timings_s: dict[str, float] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


Printer = Callable[[str], None]


def _default_print(text: str) -> None:
    print(text, flush=True)


# ------------------------------------------------------------------------------------- helpers
def _run_tool(argv: Sequence[str], *, step: str, env: dict[str, str] | None = None, timeout: float = 600) -> str:
    try:
        proc = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        raise DemoError(step, f"{Path(argv[0]).name} is not installed", EXIT_BLOCKED) from None
    except subprocess.TimeoutExpired:
        raise DemoError(step, f"{Path(argv[0]).name} did not finish within {int(timeout)} s", EXIT_TIMEOUT) from None
    if proc.returncode != 0:
        tail = " | ".join((proc.stderr or proc.stdout).strip().splitlines()[-6:])
        raise DemoError(step, f"{Path(argv[0]).name} exited with {proc.returncode}: {tail}")
    return proc.stdout


def _json_tool(argv: Sequence[str], *, step: str, env: dict[str, str] | None = None, timeout: float = 600) -> Any:
    """Run a tool whose last stdout line (or whole stdout) is JSON; non-zero exits are returned too."""
    try:
        proc = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        raise DemoError(step, f"{Path(argv[0]).name} is not installed", EXIT_BLOCKED) from None
    except subprocess.TimeoutExpired:
        raise DemoError(step, f"{Path(argv[0]).name} did not finish within {int(timeout)} s", EXIT_TIMEOUT) from None
    text = proc.stdout.strip()
    try:
        data = json.loads(text)
    except ValueError:
        try:
            data = json.loads(text.splitlines()[-1]) if text else None
        except (ValueError, IndexError):
            data = None
    if not isinstance(data, dict):
        tail = " | ".join((proc.stderr or proc.stdout).strip().splitlines()[-6:])
        raise DemoError(step, f"{Path(argv[0]).name} exited with {proc.returncode} without a JSON result: {tail}")
    data["_exit_code"] = proc.returncode
    return data


def _git_archive(repo: Path, commit: str, out: Path) -> Path:
    git = shutil.which("git")
    if git is None:
        raise DemoError("snapshot", "git is required but was not found on PATH", EXIT_BLOCKED)
    _run_tool([git, "-C", str(repo), "archive", "--format=tar", "-o", str(out), commit], step="snapshot")
    return out


def _extract(tar_path: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=False)
    with tarfile.open(tar_path, mode="r:") as tar:
        tar.extractall(dest, filter="data")
    return dest


def _make_writable_and_retry(func: Callable[..., object], path: str, _exc: BaseException) -> None:
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)  # read-only files cannot be deleted on Windows
    func(path)


def _remove_tree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onexc=_make_writable_and_retry)


def _engine_env() -> dict[str, str]:
    env = dict(os.environ)
    if not env.get("BUGCLONE_ENGINE_BIN") and not env.get("BUGCLONE_ENGINE_IMAGE"):
        env["BUGCLONE_ENGINE_IMAGE"] = DEFAULT_ENGINE_IMAGE
    return env


def _fetch_stack_public_key(project: str, dest: Path) -> Path:
    """Read the capsule signing public key from the stack's worker (the operator's trust anchor)."""
    docker = shutil.which("docker")
    if docker is None:
        raise DemoError("capsule", "docker is required for --stack-project", EXIT_BLOCKED)
    compose = REPO_ROOT / "infrastructure" / "compose" / "compose.local.yaml"
    pem = _run_tool(
        [
            docker,
            "compose",
            "--project-name",
            project,
            "-f",
            str(compose),
            "exec",
            "-T",
            "worker",
            "cat",
            CAPSULE_PUBLIC_KEY,
        ],
        step="capsule",
        timeout=60,
    )
    if "BEGIN PUBLIC KEY" not in pem:
        raise DemoError("capsule", "the stack worker has no capsule signing public key")
    dest.write_text(pem, encoding="utf-8", newline="\n")
    return dest


def _cli_env() -> dict[str, str]:
    env = dict(os.environ)
    env.setdefault("NO_COLOR", "1")
    return env


# ------------------------------------------------------------------------------------- demo
class Demo:
    def __init__(self, client: BugCloneClient, options: DemoOptions, summary: DemoSummary, out: Printer) -> None:
        self.c = client
        self.o = options
        self.s = summary
        self.out = out
        self.deadline = time.monotonic() + options.timeout_s
        self.egress_approved = False

    # ---------------------------------------------------------------- timing / output
    def remaining(self, step: str) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise DemoError(step, f"overall demo timeout of {int(self.o.timeout_s)} s exceeded", EXIT_TIMEOUT)
        return left

    async def timed(self, name: str, coro: Any) -> Any:
        self.out(f"==> {name}")
        started = time.monotonic()
        try:
            return await coro
        finally:
            self.s.timings_s[name] = round(time.monotonic() - started, 2)
            self.out(f"    ({self.s.timings_s[name]:.1f} s)")

    # ---------------------------------------------------------------- approvals
    def _interactive(self) -> bool:
        if self.o.interactive is not None:
            return self.o.interactive
        return sys.stdin.isatty()

    async def review_and_approve(self, approval_id: str, step: str) -> ApprovalOut:
        approval = await self.c.get_approval(approval_id)
        scope = approval.scope
        self.out(f"    approval requested: {approval.approval_type.value} ({approval.id})")
        self.out(f"      action:          {scope.action}")
        if scope.expected_effect:
            self.out(f"      expected effect: {scope.expected_effect}")
        self.out(f"      approved object: {scope.spec_hash}")
        if scope.materials:
            self.out(f"      materials:       {', '.join(scope.materials[:10])}")
        if scope.destinations:
            self.out(f"      destinations:    {', '.join(scope.destinations[:10])}")
        if approval.reason:
            self.out(f"      reason:          {approval.reason}")
        self.out(f"      scope hash:      {approval.scope_hash}")
        self.out(f"      expires at:      {approval.expires_at.isoformat()}")
        if approval.status == ApprovalStatus.APPROVED:
            self.out("      already approved")
            return approval
        if approval.status != ApprovalStatus.PENDING:
            raise DemoError(step, f"approval {approval.id} is {approval.status.value}", EXIT_BLOCKED)
        if self.o.approve_all:
            self.out("      decision:        APPROVE (operator approval given with --yes for exactly this scope)")
        elif self._interactive():
            answer = await asyncio.to_thread(input, "      Approve this scope as the operator? [y/N] ")
            if answer.strip().lower() not in ("y", "yes"):
                await self.c.decide_approval(
                    approval.id,
                    ApprovalDecision(
                        decision="reject", reviewed_scope_hash=approval.scope_hash, comment="declined in run_demo.py"
                    ),
                )
                raise DemoError(step, f"the operator declined {approval.approval_type.value}", EXIT_BLOCKED)
        else:
            raise DemoError(
                step,
                f"{approval.approval_type.value} approval {approval.id} needs a human decision: run on a terminal, "
                "pass --yes to approve the printed scopes, or approve it in the web UI and rerun",
                EXIT_BLOCKED,
            )
        decided = await self.c.decide_approval(
            approval.id,
            ApprovalDecision(
                decision="approve",
                reviewed_scope_hash=approval.scope_hash,
                comment="approved by the operator running scripts/demo/run_demo.py",
            ),
        )
        if decided.status != ApprovalStatus.APPROVED:
            raise DemoError(step, f"approval {approval.id} is {decided.status.value} after the decision")
        self.s.approvals.append(
            ApprovalRecord(
                approval_id=approval.id,
                approval_type=approval.approval_type.value,
                scope_hash=approval.scope_hash,
                action=scope.action,
                decided_by=decided.approved_by or "",
            )
        )
        if approval.approval_type == ApprovalType.ENABLE_DEPENDENCY_EGRESS:
            self.egress_approved = True
        return decided

    # ---------------------------------------------------------------- runs
    async def drive_run(self, run_id: str, step: str) -> RunOut:
        """Follow a run to a terminal state, reviewing each approval it waits for."""
        last: list[str] = []
        decided: set[str] = set()  # approvals already reviewed; the worker resumes the run shortly after

        def stop(run: RunOut) -> bool:
            stage = run.progress.stage.value if run.progress.stage else "-"
            marker = f"{run.status.value}/{stage}"
            if not last or last[-1] != marker:
                last.append(marker)
                self.out(f"    run {run.id[-12:]}: {run.status.value} (stage {stage})")
            if run.status == RunStatus.WAITING_INPUT:
                return True
            pending = run.pending_approval_id
            return run.status == RunStatus.WAITING_APPROVAL and bool(pending) and pending not in decided

        while True:
            try:
                run = await self.c.wait_for_run(run_id, timeout=self.remaining(step), stop_on=stop)
            except TimeoutError:
                raise DemoError(step, f"run {run_id} did not finish before the demo timeout", EXIT_TIMEOUT) from None
            if is_run_terminal(run.status):
                return run
            if run.status == RunStatus.WAITING_INPUT:
                raise DemoError(step, f"run {run_id} waits for input: {run.waiting_reason or 'no reason given'}", 2)
            if run.status == RunStatus.WAITING_APPROVAL and run.pending_approval_id:
                await self.review_and_approve(run.pending_approval_id, step)
                decided.add(run.pending_approval_id)

    async def explain(self, run: RunOut) -> str:
        parts = [f"status {run.status.value}", f"verdict {run.verdict.value if run.verdict else 'none'}"]
        if run.waiting_reason:
            parts.append(f"waiting: {run.waiting_reason}")
        try:
            report = await self.c.get_report(run.id)
            if report.summary:
                parts.append(f"summary: {report.summary}")
            parts.extend(f"limitation: {item}" for item in report.limitations[:5])
            parts.extend(f"reason: {item}" for item in report.verification.reasons[:5])
        except BugCloneAPIError as exc:
            parts.append(f"report unavailable ({exc})")
        return "; ".join(parts)

    # ---------------------------------------------------------------- steps
    async def connect(self) -> None:
        ready = await self.c.readyz()
        if not ready.ready:
            raise DemoError("connect", f"the API is not ready: {ready.model_dump(mode='json')}", EXIT_BLOCKED)
        me = await self.c.me()
        if me.kind.value != "user" and not me.is_bootstrap_admin:
            raise DemoError("connect", "the token does not belong to a human principal (approvals need one)", 2)
        self.out(f"    connected to {self.s.api_url} as {me.display_name or me.id} ({me.kind.value})")

    def prepare_sources(self, work: Path, home: Path) -> tuple[Path, Path]:
        out = _run_tool(
            [sys.executable, str(SETUP_SCRIPT), "--home", str(home), "--demo", DEMO], step="demo repository"
        )
        info = json.loads(out)[DEMO]
        repo = Path(info["path"])
        self.s.bugged_commit, self.s.fixed_commit = info["bugged_sha"], info["fixed_sha"]
        bugged = _git_archive(repo, self.s.bugged_commit, work / "bugged.tar")
        fixed = _git_archive(repo, self.s.fixed_commit, work / "fixed.tar")
        self.out(f"    bugged commit {self.s.bugged_commit}, fixed commit {self.s.fixed_commit}")
        return bugged, fixed

    async def upload_source(self, project_id: str, tar_path: Path, commit: str) -> str:
        artifact = await self.c.upload_artifact(
            project_id, tar_path, role="source_snapshot", media_type="application/x-tar"
        )
        while artifact.status == ArtifactStatus.QUARANTINED:
            self.remaining("upload")
            await asyncio.sleep(1)
            artifact = await self.c.get_artifact(artifact.id)
        if artifact.status not in (ArtifactStatus.VALIDATED, ArtifactStatus.PUBLISHED):
            raise DemoError("upload", f"snapshot {tar_path.name} was {artifact.status.value}")
        source = await self.c.create_source(
            project_id,
            SourceCreate(kind=SourceKind.WORKSPACE_SNAPSHOT, snapshot_artifact_id=artifact.id, commit=commit),
        )
        self.out(f"    {tar_path.name}: artifact {artifact.id}, source {source.id}")
        return str(source.id)

    async def create_case(self, project_id: str, source_id: str, work: Path) -> str:
        case = await self.c.create_case(
            project_id, CASE_TITLE, CASE_EXPECTED, CASE_OBSERVED, source_id, description=CASE_DESCRIPTION
        )
        log = work / "order-service.log"
        log.write_text(EVIDENCE_LOG, encoding="utf-8", newline="\n")
        evidence = await self.c.upload_artifact(project_id, log, role="log", media_type="text/plain")
        while evidence.status == ArtifactStatus.QUARANTINED:
            self.remaining("case")
            await asyncio.sleep(1)
            evidence = await self.c.get_artifact(evidence.id)
        await self.c.attach_artifact(case.id, evidence.id, "log")
        self.out(f"    case {case.id} with evidence {evidence.id} ({evidence.status.value})")
        return str(case.id)

    async def analyze(self, case_id: str) -> AnalysisOut:
        analysis = await self.c.analyze_case(case_id)
        while analysis.plan is None and any("pending" in w for w in analysis.warnings):
            self.remaining("analyze")
            await asyncio.sleep(1)
            analysis = await self.c.get_analysis(case_id)
        self.out(f"    verdict hint: {analysis.verdict_hint}")
        for obs in analysis.observations[:8]:
            self.out(f"    observation [{obs.fact_kind.value}] {obs.text_sanitized[:140]}")
        for hyp in analysis.hypotheses[:5]:
            self.out(f"    hypothesis: {hyp.statement[:160]}")
        for item in analysis.missing_inputs:
            self.out(f"    missing input ({item.field}): {item.question}")
        return analysis

    def _describe_plan(self, plan: TestPlan) -> None:
        oracle = plan.oracle
        self.out(f"    plan {plan.plan_id} (planner: {plan.provenance.planner})")
        self.out(f"      oracle {oracle.oracle_id}: {oracle.description or ''}".rstrip())
        for name, req in oracle.requests.items():
            self.out(f"      request {name}: {req.method} {req.path}")
        for check in oracle.expected:
            self.out(f"      expected check {check.id}: {check.description or check.kind}")
        self.out(f"      reference failure: {oracle.reference_failure.predicate}")
        self.out(
            f"      fixture: {plan.fixture_strategy.data_mode}, root tables {plan.fixture_strategy.root_tables}; "
            f"repetitions {oracle.repetitions}"
        )

    async def choose_plan(self, case_id: str, analysis: AnalysisOut) -> tuple[str, str]:
        """Return ``(plan_id, approval_id)`` of the plan that will run (printed before approval)."""
        use_analysis = self.o.plan in ("auto", "analysis") and analysis.plan is not None
        if use_analysis and analysis.plan_approval_id:
            assert analysis.plan is not None
            self.s.plan_source = "analysis"
            self._describe_plan(analysis.plan)
            return analysis.plan.plan_id, analysis.plan_approval_id
        if self.o.plan == "analysis":
            raise DemoError("plan", "the analysis proposed no runnable plan (see the missing inputs above)", 2)
        oracle = yaml.safe_load(APPROVED_ORACLE.read_text(encoding="utf-8"))
        plan = TestPlan.model_validate(
            {
                "plan_id": f"demo-overshipment-{new_id()[-8:]}",
                "case_id": case_id,
                "oracle": oracle,
                "fixture_strategy": {"data_mode": "synthetic_only", "root_tables": ["public.orders"]},
                "provenance": {"planner": "human"},
            }
        )
        self.out(f"    using the approved demo oracle {APPROVED_ORACLE.relative_to(REPO_ROOT).as_posix()}")
        self._describe_plan(plan)
        submitted = await self.c.submit_plan(case_id, plan)
        if submitted.plan is None or not submitted.plan_approval_id:
            raise DemoError("plan", "the API did not register the submitted plan for approval")
        self.s.plan_source = "approved-oracle"
        return submitted.plan.plan_id, submitted.plan_approval_id

    async def reproduce(self, case_id: str, plan_id: str) -> RunOut:
        run = await self.c.start_run(case_id, plan_id=plan_id, data_mode="synthetic_only")
        self.s.run_id = run.id
        run = await self.drive_run(run.id, "reproduce")
        self.s.run_status = run.status.value
        self.s.verdict = run.verdict.value if run.verdict else ""
        if run.status != RunStatus.COMPLETED or run.verdict != Verdict.VERIFIED_REPRODUCTION:
            raise DemoError("reproduce", await self.explain(run))
        report = await self.c.get_report(run.id)
        v = report.verification
        self.s.matched_replays, self.s.total_replays, self.s.negative_control = (
            v.matched_replays,
            v.total_replays,
            v.negative_control,
        )
        datasets = await self.c.get_run_datasets(run.id)
        d = datasets.report
        self.s.dataset_status, self.s.baseline_rows, self.s.final_rows = d.status, d.baseline_rows, d.final_rows
        self.s.final_bytes, self.s.reduction_ratio = d.final_bytes, d.reduction_ratio
        self.out(
            f"    VERIFIED_REPRODUCTION: {v.matched_replays}/{v.total_replays} matched replays, "
            f"negative control {v.negative_control}"
        )
        self.out(f"    minimal dataset: {d.final_rows} rows (baseline {d.baseline_rows}), status {d.status}")
        return run

    async def export_capsule(self, run: RunOut, work: Path) -> Path:
        capsule_id = run.capsule_id
        if capsule_id is None:
            capsule_id = (await self.c.request_capsule(run.id)).id
        capsule = await self.c.wait_for_capsule(capsule_id, timeout=self.remaining("capsule"))
        if capsule.revoked or capsule.verification_state == CapsuleVerificationState.BLOCKED:
            raise DemoError("capsule", f"capsule {capsule.id} is {capsule.verification_state.value}")
        self.s.capsule_id, self.s.capsule_manifest_hash = capsule.id, capsule.manifest_hash or ""
        self.out(f"    capsule {capsule.id} ({capsule.variant.value}), manifest {capsule.manifest_hash}")
        if capsule.pending_approval_id:
            approval = await self.c.get_approval(capsule.pending_approval_id)
            if approval.status == ApprovalStatus.PENDING:
                await self.review_and_approve(approval.id, "capsule")
            elif approval.status != ApprovalStatus.APPROVED:
                raise DemoError("capsule", f"the export approval is {approval.status.value}", EXIT_BLOCKED)
        while not capsule.artifact_id:
            self.remaining("capsule")
            await asyncio.sleep(2)
            capsule = await self.c.get_capsule(capsule.id)
        dest = work / f"capsule-{capsule.id[-12:]}.bcz"
        await self.c.download_artifact_to(capsule.artifact_id, dest, overwrite=True)
        self.s.capsule_path, self.s.capsule_bytes = str(dest), dest.stat().st_size
        self.out(f"    downloaded {dest.name} ({self.s.capsule_bytes} bytes)")
        return dest

    def public_key(self, work: Path) -> Path | None:
        if self.o.public_key is not None:
            return self.o.public_key
        if self.o.stack_project:
            return _fetch_stack_public_key(self.o.stack_project, work / "capsule-signing.pub.pem")
        return None

    def verify_capsule_file(self, bcz: Path, public_key: Path | None) -> None:
        argv = [sys.executable, "-m", "bugclone_cli", "capsule", "verify", str(bcz), "--json"]
        argv += ["--manifest-hash", self.s.capsule_manifest_hash]
        if public_key is not None:
            argv += ["--public-key", str(public_key), "--require-signature"]
        report = _json_tool(argv, step="capsule verify", env=_cli_env(), timeout=300)
        if report["_exit_code"] != 0 or not report.get("valid", False):
            codes = sorted(
                {
                    str(i.get("code"))
                    for i in report.get("issues", [])
                    if isinstance(i, dict) and i.get("severity") == "error"
                }
            )
            raise DemoError("capsule verify", f"bugclone capsule verify rejected the capsule ({', '.join(codes)})")
        self.s.capsule_signature_verified = report.get("signature_verified")
        state = "verified" if self.s.capsule_signature_verified else "not checked (no public key given)"
        self.out(f"    integrity and manifest hash OK; signature {state}")

    def offline_replay(self, bcz: Path, bugged_dir: Path, home: Path, public_key: Path | None) -> None:
        argv = [
            sys.executable,
            "-m",
            "bugclone_orchestrator",
            "replay",
            str(bcz),
            "--source",
            str(bugged_dir),
            "--home",
            str(home),
            "--json",
        ]
        if public_key is not None:
            argv += ["--public-key", str(public_key), "--require-signature"]
        if self.egress_approved:
            # The operator approved dependency egress for the demo image build of this run above.
            argv.append("--allow-dependency-egress")
            self.out("    image build may download dependencies (approved by the operator for this demo)")
        result = _json_tool(argv, step="offline replay", env=_engine_env(), timeout=self.remaining("offline replay"))
        verdict = str(result.get("verdict") or "")
        negative = result.get("negative_control") or {}
        self.s.offline_replay_verdict = verdict
        self.s.offline_replay_matches_capsule = result.get("matches_capsule")
        self.s.offline_negative_control = str(negative.get("outcome") or "") if isinstance(negative, dict) else ""
        if result.get("status") != "COMPLETED" or verdict != Verdict.VERIFIED_REPRODUCTION.value:
            details = [str(result.get(k)) for k in ("error_code", "message", "remediation") if result.get(k)]
            details += [str(r) for r in (result.get("reasons") or [])[:5]]
            code = EXIT_BLOCKED if result.get("blocked") else EXIT_FAILED
            raise DemoError(
                "offline replay",
                f"status {result.get('status')}, verdict {verdict or 'none'}: "
                + ("; ".join(details) or "no reason given"),
                code,
            )
        if not result.get("matches_capsule"):
            raise DemoError("offline replay", "the replayed failure signature does not match the capsule")
        self.out(f"    offline replay: {verdict}, matches capsule, negative control {self.s.offline_negative_control}")

    async def verify_fix(self, capsule_id: str, fixed_source_id: str) -> None:
        run = await self.c.verify_fix(capsule_id, VerifyFixRequest(source_id=fixed_source_id, idempotency_key=new_id()))
        self.s.fix_run_id = run.id
        run = await self.drive_run(run.id, "verify fix")
        self.s.fix_verdict = run.fix_verdict.value
        if run.status != RunStatus.COMPLETED or run.fix_verdict != FixVerdict.VERIFIED_ON_PATCH:
            raise DemoError("verify fix", f"fix verdict {run.fix_verdict.value}; " + await self.explain(run))
        self.out(f"    fix verdict on {self.s.fixed_commit[:12]}: {run.fix_verdict.value}")


async def run_demo(options: DemoOptions, out: Printer = _default_print) -> DemoSummary:
    """Run the whole flow; raises :class:`DemoError` with the failing step and reason."""
    home = (options.home or Path(os.environ.get("BUGCLONE_HOME") or Path.home() / ".bugclone")).expanduser()
    summary = DemoSummary(api_url="")
    cleanup_work = options.work_dir is None
    work = options.work_dir or Path(tempfile.mkdtemp(prefix="bcdemo-"))
    work.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    try:
        try:
            client = BugCloneClient(options.api_url, home=home)
        except BugCloneAPIError as exc:
            raise DemoError("connect", str(exc), EXIT_BLOCKED) from None
        summary.api_url = client.base_url
        async with client:
            demo = Demo(client, options, summary, out)
            try:
                await demo.timed("connect", demo.connect())
                bugged_tar, fixed_tar = await demo.timed(
                    "prepare demo sources", asyncio.to_thread(demo.prepare_sources, work, home)
                )
                project = await demo.timed(
                    "create project", client.create_project(name=f"Demo Order System {new_id()[-6:]}")
                )
                summary.project_id = project.id
                bugged_id = await demo.timed(
                    "upload bugged snapshot", demo.upload_source(project.id, bugged_tar, summary.bugged_commit)
                )
                fixed_id = await demo.timed(
                    "upload fixed snapshot", demo.upload_source(project.id, fixed_tar, summary.fixed_commit)
                )
                summary.case_id = await demo.timed("create case", demo.create_case(project.id, bugged_id, work))
                analysis = await demo.timed("analyze", demo.analyze(summary.case_id))
                plan_id, approval_id = await demo.timed("choose plan", demo.choose_plan(summary.case_id, analysis))
                summary.plan_id = plan_id
                await demo.timed("approve plan", demo.review_and_approve(approval_id, "approve plan"))
                run = await demo.timed("reproduce", demo.reproduce(summary.case_id, plan_id))
                bcz = await demo.timed("export capsule", demo.export_capsule(run, work))
                public_key = demo.public_key(work)
                await demo.timed("verify capsule", asyncio.to_thread(demo.verify_capsule_file, bcz, public_key))
                if options.offline_replay:
                    bugged_dir = _extract(bugged_tar, work / "src-bugged")
                    await demo.timed(
                        "offline replay",
                        asyncio.to_thread(demo.offline_replay, bcz, bugged_dir, work / "replay-home", public_key),
                    )
                if options.verify_fix:
                    await demo.timed("verify fix", demo.verify_fix(summary.capsule_id, fixed_id))
            except BugCloneAPIError as exc:
                step = list(summary.timings_s)[-1] if summary.timings_s else "connect"
                code = EXIT_BLOCKED if exc.status_code in (401, 403) else EXIT_FAILED
                raise DemoError(step, str(exc), code) from None
    finally:
        summary.timings_s["total"] = round(time.monotonic() - started, 2)
        if cleanup_work and not summary.capsule_path:
            _remove_tree(work)
    return summary


def format_summary(summary: DemoSummary) -> str:
    lines = [
        "",
        "BugClone demo summary (Demo Order System, synthetic data)",
        f"  project / case / run   {summary.project_id} / {summary.case_id} / {summary.run_id}",
        f"  plan                   {summary.plan_id} ({summary.plan_source})",
        f"  verdict                {summary.verdict} ({summary.run_status})",
        f"  verification           {summary.matched_replays}/{summary.total_replays} matched replays, "
        f"negative control {summary.negative_control}",
        f"  minimal dataset        {summary.final_rows} rows, {summary.final_bytes} bytes "
        f"(baseline {summary.baseline_rows} rows; {summary.dataset_status})",
        f"  capsule                {summary.capsule_id} {summary.capsule_manifest_hash}",
        f"                         {summary.capsule_path} ({summary.capsule_bytes} bytes; signature "
        f"{'verified' if summary.capsule_signature_verified else 'not checked'})",
        f"  offline replay         {summary.offline_replay_verdict or 'skipped'} "
        f"(negative control {summary.offline_negative_control or '-'})",
        f"  fix verification       {summary.fix_verdict or 'skipped'} on {summary.fixed_commit[:12]}",
        "  approvals              " + (", ".join(f"{a.approval_type}" for a in summary.approvals) or "none"),
        "  timings (s)            " + ", ".join(f"{name} {seconds:.1f}" for name, seconds in summary.timings_s.items()),
    ]
    return "\n".join(lines)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--api-url", help="API origin (default BUGCLONE_API_URL or http://127.0.0.1:7460)")
    parser.add_argument("--home", type=Path, help="BugClone home with the token (default BUGCLONE_HOME)")
    parser.add_argument("--work-dir", type=Path, help="where snapshots, the capsule and replay files go")
    parser.add_argument("--yes", action="store_true", help="approve every printed approval scope as the operator")
    parser.add_argument("--plan", choices=["auto", "analysis", "approved-oracle"], default="auto")
    key = parser.add_mutually_exclusive_group()
    key.add_argument("--public-key", type=Path, help="capsule signing public key (PEM) to require a valid signature")
    key.add_argument("--stack-project", help="read the signing public key from this compose project's worker")
    parser.add_argument("--timeout", type=float, default=3600.0, help="overall time limit in seconds")
    parser.add_argument("--skip-offline-replay", action="store_true")
    parser.add_argument("--skip-verify-fix", action="store_true")
    parser.add_argument("--summary-json", type=Path, help="also write the summary as JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    args = _parser().parse_args(argv)
    options = DemoOptions(
        api_url=args.api_url,
        home=args.home,
        work_dir=args.work_dir,
        approve_all=args.yes,
        plan=args.plan,
        public_key=args.public_key,
        stack_project=args.stack_project,
        timeout_s=args.timeout,
        offline_replay=not args.skip_offline_replay,
        verify_fix=not args.skip_verify_fix,
    )
    try:
        summary = asyncio.run(run_demo(options))
    except DemoError as exc:
        label = {EXIT_BLOCKED: "BLOCKED", EXIT_TIMEOUT: "TIMEOUT"}.get(exc.exit_code, "FAILED")
        print(f"{label} at step '{exc.step}': {exc.reason}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        print("FAILED: interrupted", file=sys.stderr)
        return EXIT_FAILED
    print(format_summary(summary))
    if args.summary_json:
        args.summary_json.write_text(json.dumps(summary.as_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
