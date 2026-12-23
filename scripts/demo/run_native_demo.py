#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Native demo cases of Master §19.8 (Android, iOS, Electron) through the product: ``just demo-native <platform>``.

Each platform runs a synthetic known defect through the same path a user takes:

    SDK/API -> case + approved plan with a DeviceTarget -> worker -> device adapter -> oracle
    -> verification gate -> signed device capsule -> ``bugclone capsule verify`` -> offline replay

* ``android`` / ``electron``: ``examples/native-defect`` ("ship 3 items" reports ``Shipped: 2`` on the defect
  build); oracle ``examples/native-defect/oracle.json`` (UI steps driven by the adapter).
* ``ios``: ``adapters/devices/testdata/ios-cart`` (one 10% discount on 100.00 shows 81.00 on the defect build);
  oracle ``adapters/devices/testdata/ios-cart/oracle.json`` (the app's XCUITest bundle feeds the oracle).

Two scenarios per platform (``--scenario both`` by default):

1. ``known-defect``: case build = defect, control build = fixed. Expected ``VERIFIED_REPRODUCTION`` (baseline,
   3/3 replays, negative control PASS), a signed SOURCE_REFERENCE device capsule, ``bugclone capsule verify`` with
   the worker's public key, and an offline replay (``python -m bugclone_orchestrator replay --device-builds``, no
   API, no model) that ends ``VERIFIED_REPRODUCTION`` and matches the capsule.
2. ``negative-control``: case build = fixed. Expected ``NO_REPRODUCTION`` and no capsule.

The builds are owner-provided and stay on this host: ``--defect`` and ``--fixed`` must lie under ``--builds-root``
(default: their common parent); the plan pins them by path and content digest and the worker refuses anything
else. Without ``--api-url`` the script starts a local API and a local worker (SQLite, a fresh home under
``--work-dir``) on this device host and stops them at the end; with ``--api-url`` the worker serving that API must
run on this host with ``BUGCLONE_ORCHESTRATOR_DEVICE_BUILDS_DIR`` set to the same build root.

Approvals (the launch plan and the capsule export) are human decisions: on a terminal the script asks; ``--yes``
approves exactly the printed scopes non-interactively. Exit codes: 0 every expectation met; 1 a step failed or a
verdict differed; 2 blocked (missing host prerequisite or declined approval); 3 timeout. All data is synthetic.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import platform as host_platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bugclone_devices.target import build_digest
from bugclone_domain.enums import (
    ApprovalStatus,
    ArtifactStatus,
    CapsuleVerificationState,
    CaseCategory,
    ExportGate,
    RunStatus,
    SourceKind,
    Verdict,
)
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import RunOut, SourceCreate
from bugclone_domain.models.approvals import ApprovalDecision
from bugclone_domain.models.common import Budgets
from bugclone_domain.models.oracle import OracleSpec, TestPlan
from bugclone_domain.models.platform import DeviceBuild, DeviceProfile, DeviceTarget
from bugclone_domain.state import is_run_terminal
from bugclone_orchestrator.signing import public_key_path
from bugclone_sdk import BugCloneClient

REPO_ROOT = Path(__file__).resolve().parents[2]
NATIVE_DEFECT = REPO_ROOT / "examples" / "native-defect"
IOS_CART = REPO_ROOT / "adapters" / "devices" / "testdata" / "ios-cart"
APP_ID = "com.example.bugclone.warehouse"
IOS_BUNDLE_ID = "test.bugclone.cart"
#: Query values that grant access (download links): never printed from a log tail.
SECRET_QUERY_RE = re.compile(r"((?:token|signature|sig|key)=)[^&\s\"]+")
EXIT_OK, EXIT_FAILED, EXIT_BLOCKED, EXIT_TIMEOUT = 0, 1, 2, 3
SCENARIOS = ("known-defect", "negative-control")


class DemoError(Exception):
    def __init__(self, step: str, reason: str, exit_code: int = EXIT_FAILED) -> None:
        super().__init__(f"{step}: {reason}")
        self.step = step
        self.reason = reason
        self.exit_code = exit_code


@dataclass
class PlatformCase:
    platform: str
    title: str
    description: str
    expected: str
    observed: str
    oracle: Path
    source_dir: Path
    wall_seconds: int


CASES: dict[str, PlatformCase] = {
    "android": PlatformCase(
        "android",
        "Shipping 3 items reports Shipped: 2 (Android)",
        "On the warehouse app (synthetic), typing 3 into the quantity field and tapping Ship shows 'Shipped: 2'.",
        "the status reports 'Shipped: 3'",
        "the status reports 'Shipped: 2'",
        NATIVE_DEFECT / "oracle.json",
        NATIVE_DEFECT,
        5400,
    ),
    "electron": PlatformCase(
        "electron",
        "Shipping 3 items reports Shipped: 2 (Electron)",
        "In the desktop warehouse app (synthetic), typing 3 into the quantity field and clicking Ship shows "
        "'Shipped: 2'.",
        "the status reports 'Shipped: 3'",
        "the status reports 'Shipped: 2'",
        NATIVE_DEFECT / "oracle.json",
        NATIVE_DEFECT,
        1800,
    ),
    "ios": PlatformCase(
        "ios",
        "Cart total after a 10% discount on 100.00 is 81.00 (iOS)",
        "In the cart app (synthetic), applying one 10% discount to a 100.00 cart shows a total of 81.00.",
        "the total is 90.00",
        "the total is 81.00",
        IOS_CART / "oracle.json",
        IOS_CART,
        14400,
    ),
}


@dataclass
class ScenarioSummary:
    scenario: str
    expected_verdict: str
    case_build: str
    control_build: str
    run_id: str = ""
    status: str = ""
    verdict: str = ""
    matched_replays: int = 0
    total_replays: int = 0
    negative_control: str = ""
    oracle_outcomes: list[str] = field(default_factory=list)
    oracle_results: list[dict[str, Any]] = field(default_factory=list)
    reference_signature_id: str | None = None
    capsule_id: str | None = None
    capsule_manifest_hash: str | None = None
    capsule_bytes: int | None = None
    capsule_signature_verified: bool | None = None
    capsule_files: list[str] = field(default_factory=list)
    export_gate: str = ""
    device_attempts: list[dict[str, Any]] = field(default_factory=list)
    replay_status: str | None = None
    replay_verdict: str | None = None
    replay_matches_capsule: bool | None = None
    replay_negative_control: str | None = None
    replay_outcomes: list[str] = field(default_factory=list)
    replay_limitations: list[str] = field(default_factory=list)
    replay_results: list[dict[str, Any]] = field(default_factory=list)
    met: bool = False
    timings_s: dict[str, float] = field(default_factory=dict)


# ------------------------------------------------------------------------------------- targets
def _relative(root: Path, path: Path, what: str) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        raise DemoError("builds", f"the {what} build {path} is not under the build root {root}", EXIT_BLOCKED) from None


def _xctestrun(products: Path) -> str:
    found = sorted(p.name for p in products.glob("*.xctestrun"))
    if not found:
        raise DemoError("builds", f"no .xctestrun file in {products} (build with xcodebuild build-for-testing)", 2)
    return found[0]


def _version(text: str) -> tuple[int, ...] | None:
    parts = text.strip().split(".")
    return tuple(int(p) for p in parts) if parts and all(p.isdigit() for p in parts) else None


def _ios_runtime() -> str | None:
    """The newest available iOS simulator runtime the active Xcode can drive.

    Hosted macOS images ship runtimes newer than their default Xcode (e.g. iOS 26.x next to Xcode 16.4); the
    simulator SDK version of the active Xcode bounds the choice."""
    xcrun = shutil.which("xcrun")
    if xcrun is None:
        return None
    try:
        out = subprocess.run(
            [xcrun, "simctl", "list", "runtimes", "--json"], capture_output=True, text=True, timeout=120, check=False
        ).stdout
        data = json.loads(out)
        sdk = subprocess.run(
            [xcrun, "--sdk", "iphonesimulator", "--show-sdk-version"],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        ).stdout
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    ceiling = _version(sdk)
    versions = []
    for rt in data.get("runtimes", []) if isinstance(data, dict) else []:
        if isinstance(rt, dict) and rt.get("isAvailable") and "SimRuntime.iOS" in str(rt.get("identifier", "")):
            version = _version(str(rt.get("version", "")))
            if version is not None and (ceiling is None or version[:2] <= ceiling[:2]):
                versions.append(version)
    return ".".join(str(p) for p in max(versions)) if versions else None


def device_target(args: argparse.Namespace, case_path: Path, control_path: Path) -> DeviceTarget:
    root: Path = args.builds_root
    if args.platform == "android":
        profile = DeviceProfile(
            profile_id="native-defect-android",
            platform="android",
            os_version=args.image.split(";")[1].removeprefix("android-"),
            image_ref=args.image,
            app_identifier=APP_ID,
            automation_driver="uiautomator2",
            locale="en-US",
            timezone="Etc/UTC",
            reset_policy="wipe_data",
        )
        driver = "oracle_ui"
    elif args.platform == "electron":
        profile = DeviceProfile(
            profile_id="native-defect-electron",
            platform="electron",
            os_version=f"{host_platform.system()}-{host_platform.release()}"[:60],
            app_identifier=APP_ID,
            automation_driver="playwright-electron",
            locale="en-US",
            timezone="Etc/UTC",
            viewport=(900, 600),
            reset_policy="wipe_data",
        )
        driver = "oracle_ui"
    else:
        os_version = args.os_version
        if os_version == "auto":
            os_version = _ios_runtime() or "18.0"
        profile = DeviceProfile(
            profile_id="bugclone-cart-ios",
            platform="ios",
            os_version=os_version,
            image_ref=args.device_type,
            architecture=host_platform.machine() or "arm64",
            app_identifier=IOS_BUNDLE_ID,
            automation_driver="xcuitest",
            locale="en-US",
            timezone="UTC",
            reset_policy="fresh_snapshot",
        )
        driver = "xcuitest"

    def build(path: Path, what: str) -> DeviceBuild:
        extra: dict[str, Any] = {}
        if args.platform == "ios":
            extra = {"app_bundle": args.app_bundle, "xctestrun": _xctestrun(path)}
        return DeviceBuild(path=_relative(root, path, what), sha256=build_digest(path), **extra)

    return DeviceTarget(
        profile=profile,
        case_build=build(case_path, "case"),
        control_build=build(control_path, "control"),
        driver=driver,
    )


def local_device_attempts(home: Path | None, run_id: str) -> list[dict[str, Any]]:
    """Diagnostics only (local stack): the device attempts the worker recorded in the run report."""
    db = home / "bugclone.db" if home is not None else None
    if db is None or not db.is_file():
        return []
    try:
        with contextlib.closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=10)) as conn:
            row = conn.execute("SELECT report FROM runs WHERE id = ?", (run_id,)).fetchone()
    except sqlite3.Error:
        return []
    report = json.loads(row[0]) if row and row[0] else {}
    attempts = (report.get("device") or {}).get("attempts") if isinstance(report, dict) else None
    return [a for a in attempts if isinstance(a, dict)] if isinstance(attempts, list) else []


def _git_head() -> str | None:
    git = shutil.which("git")
    if git is None:
        return None
    rev = subprocess.run([git, "-C", str(REPO_ROOT), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    head = rev.stdout.strip()
    return head if rev.returncode == 0 and len(head) == 40 else None


# ------------------------------------------------------------------------------------- local stack
def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@dataclass
class LocalStack:
    home: Path
    api_url: str
    token: str
    processes: list[subprocess.Popen[bytes]]
    logs: list[Path]

    def tails(self, lines: int = 25) -> str:
        out = []
        for log in self.logs:
            text = log.read_text(encoding="utf-8", errors="replace").splitlines() if log.is_file() else []
            tail = [SECRET_QUERY_RE.sub(r"\1<redacted>", line) for line in text[-lines:]]
            out.append(f"--- {log.name} (last {lines} lines)\n" + "\n".join(tail))
        return "\n".join(out)


@contextlib.contextmanager
def local_stack(work: Path, builds_root: Path, out: Any) -> Iterator[LocalStack]:
    """A local API and worker on this device host (SQLite home, loopback port), stopped on exit."""
    home = work / "home"
    port = _free_port()
    api_url = f"http://127.0.0.1:{port}"
    env = dict(os.environ)
    env.update(
        {
            "BUGCLONE_HOME": str(home),
            "BUGCLONE_API_URL": api_url,
            "BUGCLONE_ORCHESTRATOR_DEVICE_BUILDS_DIR": str(builds_root),
            "BUGCLONE_ORCHESTRATOR_POLL_INTERVAL_S": "0.5",
            "PYTHONUNBUFFERED": "1",
        }
    )
    boot = subprocess.run(
        [sys.executable, "-m", "bugclone_api", "bootstrap", "--home", str(home)],
        capture_output=True,
        text=True,
        env=env,
        timeout=300,
        check=False,
    )
    if boot.returncode != 0:
        raise DemoError("local stack", f"bootstrap failed: {(boot.stderr or boot.stdout)[-600:]}", EXIT_BLOCKED)
    token_file = Path(json.loads(boot.stdout)["token_file"])
    token = token_file.read_text(encoding="utf-8").strip()
    logs = [work / "api.log", work / "worker.log"]
    commands = [
        [
            sys.executable,
            "-m",
            "bugclone_api",
            "serve",
            "--home",
            str(home),
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        [sys.executable, "-m", "bugclone_orchestrator", "worker", "--home", str(home)],
    ]
    processes: list[subprocess.Popen[bytes]] = []
    stack = LocalStack(home=home, api_url=api_url, token=token, processes=processes, logs=logs)
    try:
        for argv, log in zip(commands, logs, strict=True):
            handle = log.open("wb")
            processes.append(subprocess.Popen(argv, stdout=handle, stderr=subprocess.STDOUT, env=env))
            handle.close()
        out(f"    local API {api_url} and worker started (home {home})")
        yield stack
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.terminate()
        for proc in processes:
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()


# ------------------------------------------------------------------------------------- demo
def _replay_detail(result: dict[str, Any]) -> dict[str, Any]:
    keep = ("run_index", "negative_control", "outcome", "notes", "failed_assertions", "observed_signature_id")
    return {k: result.get(k) for k in keep if k in result}


class NativeDemo:
    def __init__(self, client: BugCloneClient, args: argparse.Namespace, out: Any) -> None:
        self.c = client
        self.a = args
        self.out = out
        self.case = CASES[args.platform]
        self.deadline: float = time.monotonic() + float(args.timeout)
        self.project_id = ""
        self.source_id = ""
        self.local_home: Path | None = None
        self.scenarios: list[ScenarioSummary] = []

    def remaining(self, step: str) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise DemoError(step, f"overall demo timeout of {int(self.a.timeout)} s exceeded", EXIT_TIMEOUT)
        return left

    async def approve(self, approval_id: str, step: str) -> None:
        approval = await self.c.get_approval(approval_id)
        scope = approval.scope
        self.out(f"    approval requested: {approval.approval_type.value} ({approval.id})")
        self.out(f"      action:          {scope.action}")
        if scope.expected_effect:
            self.out(f"      expected effect: {scope.expected_effect}")
        self.out(f"      approved object: {scope.spec_hash}")
        self.out(f"      scope hash:      {approval.scope_hash}")
        if approval.status == ApprovalStatus.APPROVED:
            return
        if approval.status != ApprovalStatus.PENDING:
            raise DemoError(step, f"approval {approval.id} is {approval.status.value}", EXIT_BLOCKED)
        if self.a.yes:
            self.out("      decision:        APPROVE (operator approval given with --yes for exactly this scope)")
        elif sys.stdin.isatty():
            answer = await asyncio.to_thread(input, "      Approve this scope as the operator? [y/N] ")
            if answer.strip().lower() not in ("y", "yes"):
                raise DemoError(step, "the operator declined the approval", EXIT_BLOCKED)
        else:
            raise DemoError(step, "approvals need a human decision: run on a terminal or pass --yes", EXIT_BLOCKED)
        decided = await self.c.decide_approval(
            approval.id,
            ApprovalDecision(
                decision="approve",
                reviewed_scope_hash=approval.scope_hash,
                comment="approved by the operator running scripts/demo/run_native_demo.py",
            ),
        )
        if decided.status != ApprovalStatus.APPROVED:
            raise DemoError(step, f"approval {approval.id} is {decided.status.value} after the decision")

    async def connect(self) -> None:
        deadline = time.monotonic() + 120
        while True:
            try:
                ready = await self.c.readyz()
                if ready.ready:
                    break
            except Exception as exc:
                if time.monotonic() > deadline:
                    raise DemoError("connect", f"the API did not become ready: {type(exc).__name__}", 2) from None
            if time.monotonic() > deadline:
                raise DemoError("connect", "the API did not become ready", EXIT_BLOCKED)
            await asyncio.sleep(1)
        me = await self.c.me()
        self.out(f"    connected as {me.display_name or me.id} ({me.kind.value})")

    async def project_and_source(self, work: Path) -> None:
        project = await self.c.create_project(name=f"Native demo {self.case.platform} {new_id()[:6]}")
        self.project_id = project.id
        snapshot = work / f"{self.case.platform}-source.tar"
        with tarfile.open(snapshot, "w") as tar:
            for path in sorted(self.case.source_dir.rglob("*")):
                if path.is_file() and "node_modules" not in path.parts:
                    tar.add(path, arcname=path.relative_to(self.case.source_dir).as_posix(), recursive=False)
        artifact = await self.c.upload_artifact(
            project.id, snapshot, role="source_snapshot", media_type="application/x-tar"
        )
        while artifact.status == ArtifactStatus.QUARANTINED:
            self.remaining("source")
            await asyncio.sleep(1)
            artifact = await self.c.get_artifact(artifact.id)
        if artifact.status not in (ArtifactStatus.VALIDATED, ArtifactStatus.PUBLISHED):
            raise DemoError("source", f"the source snapshot was {artifact.status.value}")
        commit = await asyncio.to_thread(_git_head)
        source = await self.c.create_source(
            project.id,
            SourceCreate(kind=SourceKind.WORKSPACE_SNAPSHOT, snapshot_artifact_id=artifact.id, commit=commit),
        )
        self.source_id = source.id
        self.out(
            f"    project {project.id}, source {source.id} (snapshot of {self.case.source_dir.name}, commit {commit})"
        )

    async def drive(self, run_id: str, step: str) -> RunOut:
        decided: set[str] = set()
        last = ""
        while True:

            def stop(run: RunOut) -> bool:
                nonlocal last
                stage = run.progress.stage.value if run.progress.stage else "-"
                marker = f"{run.status.value}/{stage} {run.progress.done}/{run.progress.total or '-'}"
                if marker != last:
                    last = marker
                    self.out(f"    run {run.id[-12:]}: {marker}")
                pending = run.pending_approval_id
                return run.status == RunStatus.WAITING_APPROVAL and bool(pending) and pending not in decided

            try:
                run = await self.c.wait_for_run(run_id, timeout=self.remaining(step), stop_on=stop, poll_interval=3)
            except TimeoutError:
                raise DemoError(step, f"run {run_id} did not finish before the demo timeout", EXIT_TIMEOUT) from None
            if is_run_terminal(run.status):
                return run
            if run.status == RunStatus.WAITING_APPROVAL and run.pending_approval_id:
                await self.approve(run.pending_approval_id, step)
                decided.add(run.pending_approval_id)

    async def scenario(self, name: str, target: DeviceTarget, work: Path, pub: Path | None) -> ScenarioSummary:
        expected = Verdict.VERIFIED_REPRODUCTION if name == "known-defect" else Verdict.NO_REPRODUCTION
        s = ScenarioSummary(name, expected.value, target.case_build.path, target.control_build.path)
        self.scenarios.append(s)
        t0 = time.monotonic()
        case = await self.c.create_case(
            self.project_id,
            self.case.title if name == "known-defect" else f"{self.case.title} - fixed build as the case",
            expected=self.case.expected,
            observed=self.case.observed,
            source_id=self.source_id,
            description=self.case.description,
            category=CaseCategory.NATIVE,
            budgets=Budgets(wall_seconds=self.case.wall_seconds),
        )
        oracle = OracleSpec.model_validate_json(self.case.oracle.read_text(encoding="utf-8"))
        plan = TestPlan(plan_id=f"native-{self.case.platform}-{name}", case_id=case.id, oracle=oracle, device=target)
        submitted = await self.c.submit_plan(case.id, plan, idempotency_key=f"native-plan-{new_id()}")
        if submitted.plan is None or not submitted.plan_approval_id:
            raise DemoError("plan", "the API did not register the device plan for approval")
        self.out(
            f"    plan {submitted.plan.plan_id}: {target.profile.platform} {target.profile.os_version}, "
            f"case {target.case_build.path} ({target.case_build.sha256[:19]}...), "
            f"control {target.control_build.path} ({target.control_build.sha256[:19]}...)"
        )
        await self.approve(submitted.plan_approval_id, "plan")
        run = await self.c.start_run(case.id, plan_id=submitted.plan.plan_id, idempotency_key=f"native-run-{new_id()}")
        s.run_id = run.id
        run = await self.drive(run.id, name)
        s.timings_s["run"] = round(time.monotonic() - t0, 1)
        s.status = run.status.value
        s.verdict = run.verdict.value if run.verdict else ""
        s.export_gate = run.export_gate.value
        report = await self.c.get_report(run.id)
        v = report.verification
        s.matched_replays, s.total_replays, s.negative_control = v.matched_replays, v.total_replays, v.negative_control
        s.reference_signature_id = report.reference_signature_id
        results = await self.c.list_oracle_results(run.id, limit=50)
        s.oracle_outcomes = [r.outcome.value for r in results.items]
        s.device_attempts = await asyncio.to_thread(local_device_attempts, self.local_home, run.id)
        for attempt in s.device_attempts:
            if attempt.get("outcome") not in ("MATCHED_FAILURE", "PASS"):
                self.out(f"    device attempt: {json.dumps(attempt, default=str)[:1500]}")
        s.oracle_results = [
            {
                "run_index": r.run_index,
                "negative_control": r.is_negative_control,
                "outcome": r.outcome.value,
                "preconditions_pass": r.preconditions_pass,
                "infrastructure_ok": r.infrastructure_ok,
                "failed_assertions": [a.model_dump(mode="json") for a in r.assertions if not a.passed][:3],
                "notes": r.notes[:5],
                "duration_ms": r.duration_ms,
            }
            for r in results.items
        ]
        for detail in s.oracle_results:
            if detail["outcome"] not in ("MATCHED_FAILURE", "PASS"):
                self.out(f"    oracle result {detail['run_index']}: {json.dumps(detail, default=str)[:1500]}")
        self.out(
            f"    {name}: status {s.status}, verdict {s.verdict}, replays {s.matched_replays}/{s.total_replays}, "
            f"negative control {s.negative_control}, oracle outcomes {s.oracle_outcomes}"
        )
        if run.status != RunStatus.COMPLETED or run.verdict != expected:
            failures = await self.failure_reasons(run.id)
            reasons = "; ".join([*failures, *report.limitations[:5], *v.reasons[:5]]) or "no reason recorded"
            blocked = any("cannot run profile" in r for r in failures)
            raise DemoError(
                name, f"expected {expected.value}, got {s.status}/{s.verdict}: {reasons}", 2 if blocked else 1
            )
        if expected != Verdict.VERIFIED_REPRODUCTION:
            if run.capsule_id is not None:
                raise DemoError(name, f"a {s.verdict} run must not produce a capsule (got {run.capsule_id})")
            if run.export_gate == ExportGate.PASSED:
                raise DemoError(name, f"a {s.verdict} run must not pass the export gate")
            self.out(f"    no capsule packaged for the {s.verdict} run (export gate {s.export_gate})")
            s.met = True
            return s
        bcz = await self.export_capsule(run, work, s)
        self.verify_capsule(bcz, pub, s)
        self.replay(bcz, work, pub, s)
        s.met = True
        s.timings_s["total"] = round(time.monotonic() - t0, 1)
        return s

    async def failure_reasons(self, run_id: str) -> list[str]:
        events = await self.c.list_run_events(run_id, limit=1000)
        reasons = [
            str(e.payload["reason"])
            for e in events.items
            if e.state in (RunStatus.RETRYING, RunStatus.FAILED) and e.payload.get("reason")
        ]
        return list(dict.fromkeys(reasons))[-5:]

    async def export_capsule(self, run: RunOut, work: Path, s: ScenarioSummary) -> Path:
        capsule_id = run.capsule_id or (await self.c.request_capsule(run.id)).id
        capsule = await self.c.wait_for_capsule(capsule_id, timeout=self.remaining("capsule"))
        if capsule.revoked or capsule.verification_state == CapsuleVerificationState.BLOCKED:
            raise DemoError("capsule", f"capsule {capsule.id} is {capsule.verification_state.value}")
        if capsule.pending_approval_id:
            await self.approve(capsule.pending_approval_id, "capsule")
        while not capsule.artifact_id:
            self.remaining("capsule")
            await asyncio.sleep(2)
            capsule = await self.c.get_capsule(capsule.id)
        dest = work / f"{self.case.platform}-capsule.bcz"
        await self.c.download_artifact_to(capsule.artifact_id, dest, overwrite=True)
        s.capsule_id, s.capsule_manifest_hash, s.capsule_bytes = capsule.id, capsule.manifest_hash, dest.stat().st_size
        with zipfile.ZipFile(dest) as zf:
            s.capsule_files = sorted(zf.namelist())
            report = json.loads(zf.read("reports/reproduction-report.json"))
        if not s.device_attempts:
            s.device_attempts = [a for a in (report.get("device") or {}).get("attempts", []) if isinstance(a, dict)]
        self.out(
            f"    capsule {capsule.id} ({capsule.variant.value}), {s.capsule_bytes} bytes, "
            f"manifest {s.capsule_manifest_hash}"
        )
        return dest

    def verify_capsule(self, bcz: Path, pub: Path | None, s: ScenarioSummary) -> None:
        argv = [sys.executable, "-m", "bugclone_cli", "capsule", "verify", str(bcz), "--json"]
        argv += ["--manifest-hash", str(s.capsule_manifest_hash)]
        if pub is not None:
            argv += ["--public-key", str(pub), "--require-signature"]
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=300, check=False, env={**os.environ, "NO_COLOR": "1"}
        )
        try:
            report = json.loads(proc.stdout)
        except ValueError:
            raise DemoError(
                "capsule verify", f"no JSON result (exit {proc.returncode}): {proc.stderr[-400:]}"
            ) from None
        if proc.returncode != 0 or not report.get("valid"):
            raise DemoError("capsule verify", f"the capsule was rejected: {report.get('issues')}")
        s.capsule_signature_verified = report.get("signature_verified")
        self.out(f"    bugclone capsule verify: valid, signature verified {s.capsule_signature_verified}")

    def replay(self, bcz: Path, work: Path, pub: Path | None, s: ScenarioSummary) -> None:
        replay_home = work / "replay-home"
        replay_home.mkdir(exist_ok=True)
        argv = [
            sys.executable,
            "-m",
            "bugclone_orchestrator",
            "replay",
            str(bcz),
            "--device-builds",
            str(self.a.builds_root),
            "--home",
            str(replay_home),
            "--json",
        ]
        if pub is not None:
            argv += ["--public-key", str(pub), "--require-signature"]
        self.out(
            "    offline replay (no API, no model): " + " ".join(Path(a).name if os.sep in a else a for a in argv[2:6])
        )
        t0 = time.monotonic()
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=self.remaining("replay"), check=False)
        s.timings_s["replay"] = round(time.monotonic() - t0, 1)
        try:
            result = json.loads(proc.stdout)
        except ValueError:
            raise DemoError("replay", f"no JSON result (exit {proc.returncode}): {proc.stderr[-600:]}") from None
        negative = result.get("negative_control") or {}
        s.replay_status = result.get("status")
        s.replay_verdict = result.get("verdict")
        s.replay_matches_capsule = result.get("matches_capsule")
        s.replay_negative_control = negative.get("outcome") if isinstance(negative, dict) else None
        s.replay_outcomes = [r.get("outcome") for r in result.get("results", [])]
        s.replay_limitations = [str(x) for x in result.get("limitations") or []][:10]
        judged = [r for r in result.get("results") or [] if isinstance(r, dict)]
        s.replay_results = [_replay_detail(r) for r in judged]
        if negative:  # the replay reports its negative control apart from the judged results
            s.replay_results.append({**_replay_detail(negative), "negative_control": True})
        (work / f"replay-{s.scenario}.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
        for detail in s.replay_results:
            wanted = "PASS" if detail.get("negative_control") else "MATCHED_FAILURE"
            if detail.get("outcome") != wanted:
                what = "replay negative control" if detail.get("negative_control") else "replay result"
                self.out(f"    {what}: {json.dumps(detail, default=str)[:1500]}")
        for line in s.replay_limitations[1:]:
            self.out(f"    replay note: {line}")
        self.out(
            f"    replay: {s.replay_status} {s.replay_verdict}, matches capsule {s.replay_matches_capsule}, "
            f"negative control {s.replay_negative_control}, outcomes {s.replay_outcomes}"
        )
        if s.replay_status != "COMPLETED" or s.replay_verdict != Verdict.VERIFIED_REPRODUCTION.value:
            details = [str(result.get(k)) for k in ("error_code", "message", "remediation") if result.get(k)]
            code = EXIT_BLOCKED if result.get("blocked") else EXIT_FAILED
            raise DemoError("replay", "; ".join([*details, *map(str, result.get("reasons") or [])]) or "failed", code)
        if not s.replay_matches_capsule:
            raise DemoError("replay", "the replayed verdict does not match the capsule")


async def run(args: argparse.Namespace, out: Any, summary: dict[str, Any]) -> dict[str, Any]:
    """Fill ``summary`` in place, so a failed step still leaves the scenarios run so far in it."""
    work: Path = args.work_dir
    await asyncio.to_thread(work.mkdir, parents=True, exist_ok=True)
    summary.update({"schema": "bugclone.native-demo.v1", "platform": args.platform, "scenarios": []})
    target = device_target(args, args.defect, args.fixed)
    fixed_target = device_target(args, args.fixed, args.fixed)
    summary["profile"] = target.profile.model_dump(mode="json")
    summary["builds"] = {
        "defect": target.case_build.model_dump(mode="json"),
        "fixed": target.control_build.model_dump(mode="json"),
    }
    scenarios = SCENARIOS if args.scenario == "both" else (args.scenario,)

    async def drive(api_url: str, token: str, pub: Path | None, home: Path | None = None) -> None:
        async with BugCloneClient(api_url, token, timeout=120, allow_insecure_http=True) as client:
            demo = NativeDemo(client, args, out)
            demo.local_home = home
            try:
                out("==> connect")
                await demo.connect()
                out("==> project and source snapshot")
                await demo.project_and_source(work)
                for name in scenarios:
                    out(f"==> scenario {name}")
                    chosen = target if name == "known-defect" else fixed_target
                    await demo.scenario(name, chosen, work, pub)
            finally:
                summary["scenarios"] = [vars(s) for s in demo.scenarios]

    if args.api_url:
        token = args.token or os.environ.get("BUGCLONE_TOKEN", "")
        if not token:
            raise DemoError("connect", "--api-url needs --token or BUGCLONE_TOKEN", EXIT_BLOCKED)
        await drive(args.api_url, token, args.public_key)
    else:
        with local_stack(work, args.builds_root, out) as stack:
            pub = public_key_path(stack.home)
            try:
                # the worker creates its signing key when it signs the first capsule
                await drive(stack.api_url, stack.token, args.public_key or pub, stack.home)
            except BaseException:
                out(stack.tails())
                raise
    return summary


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("platform", choices=sorted(CASES))
    parser.add_argument(
        "--defect", type=Path, required=True, help="defect build: APK, Electron app dir, iOS products dir"
    )
    parser.add_argument("--fixed", type=Path, required=True, help="fixed (known-good) build of the same app")
    parser.add_argument("--builds-root", type=Path, help="directory holding both builds (default: their common parent)")
    parser.add_argument("--scenario", choices=[*SCENARIOS, "both"], default="both")
    parser.add_argument("--image", default="system-images;android-34;default;x86_64", help="Android system image")
    parser.add_argument("--device-type", default="iPhone 16", help="iOS simulator device type")
    parser.add_argument("--os-version", default="auto", help="iOS runtime version (auto: the newest available)")
    parser.add_argument("--app-bundle", default="BugCloneCart.app", help="iOS: the .app inside the products dir")
    parser.add_argument("--api-url", help="use a running API (its worker must run on this host)")
    parser.add_argument("--token", help="API token (default BUGCLONE_TOKEN)")
    parser.add_argument("--public-key", type=Path, help="capsule signing public key (local stack: read from its home)")
    parser.add_argument("--work-dir", type=Path, help="scratch directory (default: a new temporary directory)")
    parser.add_argument("--out", type=Path, help="write the JSON summary here")
    parser.add_argument("--timeout", type=float, default=7200.0, help="overall time limit in seconds")
    parser.add_argument("--yes", action="store_true", help="approve the printed approval scopes non-interactively")
    args = parser.parse_args(argv)
    args.defect, args.fixed = args.defect.resolve(), args.fixed.resolve()
    if args.builds_root is None:
        args.builds_root = Path(os.path.commonpath([args.defect, args.fixed]))
        if args.builds_root in (args.defect, args.fixed):
            args.builds_root = args.builds_root.parent
    args.builds_root = args.builds_root.resolve()
    if args.work_dir is None:
        args.work_dir = Path(tempfile.mkdtemp(prefix="bc-native-demo-"))
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    def out(text: str) -> None:
        print(text, flush=True)

    started = time.monotonic()
    summary: dict[str, Any] = {"platform": args.platform}
    code = EXIT_OK
    try:
        asyncio.run(run(args, out, summary))
        summary["status"] = "PASSED"
    except DemoError as exc:
        out(f"FAILED at {exc.step}: {exc.reason}")
        summary.update({"status": "BLOCKED" if exc.exit_code == EXIT_BLOCKED else "FAILED", "error": str(exc)})
        code = exc.exit_code
    summary["duration_s"] = round(time.monotonic() - started, 1)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(summary, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    for scenario in summary.get("scenarios", []):
        out(
            f"{scenario['scenario']}: verdict={scenario['verdict']} expected={scenario['expected_verdict']} "
            f"capsule={scenario['capsule_id']} replay={scenario['replay_verdict']} met={scenario['met']}"
        )
    out(f"status={summary.get('status')} ({summary['duration_s']} s)")
    return code


if __name__ == "__main__":
    sys.exit(main())
