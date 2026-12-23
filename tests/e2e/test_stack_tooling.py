# SPDX-License-Identifier: Apache-2.0
"""Unit tests of the stack and demo tooling (``scripts/dev/stack.py``, ``scripts/demo/run_demo.py``).

No Docker and no API: the compose argv and environment are checked as data, and the demo's approval
handling runs against an in-memory fake of the SDK client. The end-to-end behaviour is covered by
``test_stack_e2e.py``.
"""

from __future__ import annotations

import asyncio
import importlib
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml

from bugclone_domain.enums import ApprovalStatus, ApprovalType, RunStatus
from bugclone_domain.models.api import AnalysisOut, ApprovalOut
from bugclone_domain.models.approvals import ApprovalDecision, ApprovalScope
from bugclone_sdk import BugCloneAPIError

REPO_ROOT = Path(__file__).resolve().parents[2]


# ----------------------------------------------------------------------------------- fakes
def _approval(approval_id: str, kind: ApprovalType, status: ApprovalStatus = ApprovalStatus.PENDING) -> ApprovalOut:
    scope = ApprovalScope(
        approval_type=kind,
        project_id="prj-1",
        spec_hash="sha256:" + "a" * 64,
        action=kind.value.lower(),
        materials=["plan-1"],
        destinations=["local-sandbox"],
        expected_effect="run the reviewed plan",
    )
    now = datetime.now(UTC)
    return ApprovalOut(
        id=approval_id,
        project_id="prj-1",
        approval_type=kind,
        scope=scope,
        scope_hash=scope.scope_hash(),
        status=status,
        requested_by="system",
        created_at=now,
        expires_at=now + timedelta(hours=1),
    )


class FakeClient:
    """The few SDK calls the approval and run loops use."""

    def __init__(self, approvals: dict[str, ApprovalOut], runs: list[Any] | None = None) -> None:
        self.approvals = approvals
        self.decisions: list[tuple[str, ApprovalDecision]] = []
        self.runs = list(runs or [])

    async def get_approval(self, approval_id: str) -> ApprovalOut:
        return self.approvals[approval_id]

    async def decide_approval(self, approval_id: str, decision: ApprovalDecision) -> ApprovalOut:
        self.decisions.append((approval_id, decision))
        status = ApprovalStatus.APPROVED if decision.decision == "approve" else ApprovalStatus.REJECTED
        decided = self.approvals[approval_id].model_copy(update={"status": status, "approved_by": "usr-operator"})
        self.approvals[approval_id] = decided
        return decided

    async def wait_for_run(self, run_id: str, *, timeout: float, stop_on: Any) -> Any:  # noqa: ASYNC109 (SDK signature)
        while self.runs:
            run = self.runs.pop(0)
            if run.status in (RunStatus.COMPLETED, RunStatus.FAILED) or stop_on(run):
                return run
        raise TimeoutError


def _run(status: RunStatus, pending: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id="run-000000000001",
        status=status,
        pending_approval_id=pending,
        waiting_reason=None,
        progress=SimpleNamespace(stage=None),
    )


def _demo(demo_mod: ModuleType, client: FakeClient, **options: Any) -> tuple[Any, list[str]]:
    lines: list[str] = []
    opts = demo_mod.DemoOptions(**{"interactive": False, **options})
    return demo_mod.Demo(client, opts, demo_mod.DemoSummary(api_url="http://127.0.0.1:1"), lines.append), lines


# ----------------------------------------------------------------------------------- demo
@pytest.mark.req("FR-48", "T-21")
def test_operator_approval_prints_the_scope_and_binds_the_reviewed_hash(
    scripts: tuple[ModuleType, ModuleType],
) -> None:
    _, demo_mod = scripts
    approval = _approval("apr-1", ApprovalType.LAUNCH_PLAN)
    client = FakeClient({"apr-1": approval})
    demo, lines = _demo(demo_mod, client, approve_all=True)
    asyncio.run(demo.review_and_approve("apr-1", "approve plan"))
    assert [(i, d.decision, d.reviewed_scope_hash) for i, d in client.decisions] == [
        ("apr-1", "approve", approval.scope_hash)
    ]
    text = "\n".join(lines)
    for fragment in ("LAUNCH_PLAN", "launch_plan", approval.scope.spec_hash, "plan-1", "local-sandbox"):
        assert fragment in text
    assert approval.scope_hash in text and "--yes" in text
    record = demo.s.approvals[0]
    assert (record.approval_type, record.scope_hash, record.decided_by) == (
        "LAUNCH_PLAN",
        approval.scope_hash,
        "usr-operator",
    )


@pytest.mark.req("FR-48")
def test_a_failed_run_is_explained_with_the_reasons_of_its_retries(scripts: tuple[ModuleType, ModuleType]) -> None:
    _, demo_mod = scripts

    def event(state: RunStatus, reason: str | None) -> SimpleNamespace:
        return SimpleNamespace(state=state, payload={"to": state.value, "reason": reason})

    class FailedRunClient(FakeClient):
        async def get_report(self, run_id: str) -> SimpleNamespace:
            return SimpleNamespace(summary="", limitations=[], verification=SimpleNamespace(reasons=[]))

        async def list_oracle_results(self, run_id: str, *, limit: int) -> SimpleNamespace:
            return SimpleNamespace(items=[])

        async def list_run_events(self, run_id: str, *, limit: int) -> SimpleNamespace:
            return SimpleNamespace(
                items=[
                    event(RunStatus.VERIFYING, "verifying the minimal reproduction"),
                    event(RunStatus.RETRYING, "the fixture did not load"),
                    event(RunStatus.RETRYING, "the fixture did not load"),
                    event(RunStatus.FAILED, "gave up"),
                    event(RunStatus.FAILED, None),
                ]
            )

    demo, _ = _demo(demo_mod, FailedRunClient({}))
    run = _run(RunStatus.FAILED)
    run.verdict = None
    text = asyncio.run(demo.explain(run))
    assert text.endswith("RETRYING: the fixture did not load; FAILED: gave up")
    assert "verifying the minimal reproduction" not in text


@pytest.mark.req("FR-48", "T-21")
def test_without_a_terminal_or_yes_the_demo_blocks_instead_of_approving(
    scripts: tuple[ModuleType, ModuleType],
) -> None:
    _, demo_mod = scripts
    client = FakeClient({"apr-1": _approval("apr-1", ApprovalType.EXPORT_CAPSULE)})
    demo, _ = _demo(demo_mod, client)
    with pytest.raises(demo_mod.DemoError) as err:
        asyncio.run(demo.review_and_approve("apr-1", "capsule"))
    assert err.value.exit_code == demo_mod.EXIT_BLOCKED
    assert "needs a human decision" in err.value.reason and "--yes" in err.value.reason
    assert client.decisions == []


@pytest.mark.req("FR-48", "T-21")
def test_a_declined_approval_is_rejected_and_blocks(
    scripts: tuple[ModuleType, ModuleType], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, demo_mod = scripts
    client = FakeClient({"apr-1": _approval("apr-1", ApprovalType.ENABLE_DEPENDENCY_EGRESS)})
    demo, _ = _demo(demo_mod, client, interactive=True)
    monkeypatch.setattr("builtins.input", lambda _prompt: "n")
    with pytest.raises(demo_mod.DemoError) as err:
        asyncio.run(demo.review_and_approve("apr-1", "reproduce"))
    assert err.value.exit_code == demo_mod.EXIT_BLOCKED
    assert [d.decision for _, d in client.decisions] == ["reject"]
    assert demo.egress_approved is False


@pytest.mark.req("FR-48", "T-21")
def test_expired_or_rejected_approvals_are_never_decided(scripts: tuple[ModuleType, ModuleType]) -> None:
    _, demo_mod = scripts
    client = FakeClient({"apr-1": _approval("apr-1", ApprovalType.LAUNCH_PLAN, ApprovalStatus.EXPIRED)})
    demo, _ = _demo(demo_mod, client, approve_all=True)
    with pytest.raises(demo_mod.DemoError) as err:
        asyncio.run(demo.review_and_approve("apr-1", "approve plan"))
    assert err.value.exit_code == demo_mod.EXIT_BLOCKED and "EXPIRED" in err.value.reason
    assert client.decisions == []


@pytest.mark.req("FR-48")
def test_run_loop_decides_each_approval_once_and_returns_the_terminal_run(
    scripts: tuple[ModuleType, ModuleType],
) -> None:
    _, demo_mod = scripts
    runs = [
        _run(RunStatus.PROVISIONING),
        _run(RunStatus.WAITING_APPROVAL, "apr-egress"),
        _run(RunStatus.WAITING_APPROVAL, "apr-egress"),  # the worker has not resumed yet
        _run(RunStatus.VERIFYING),
        _run(RunStatus.COMPLETED),
    ]
    client = FakeClient({"apr-egress": _approval("apr-egress", ApprovalType.ENABLE_DEPENDENCY_EGRESS)}, runs)
    demo, _ = _demo(demo_mod, client, approve_all=True)
    run = asyncio.run(demo.drive_run("run-000000000001", "reproduce"))
    assert run.status is RunStatus.COMPLETED
    assert [i for i, _ in client.decisions] == ["apr-egress"]
    assert demo.egress_approved is True


@pytest.mark.req("FR-48")
def test_run_waiting_for_input_is_blocked_with_the_reason(scripts: tuple[ModuleType, ModuleType]) -> None:
    _, demo_mod = scripts
    waiting = _run(RunStatus.WAITING_INPUT)
    waiting.waiting_reason = "which order id?"
    demo, _ = _demo(demo_mod, FakeClient({}, [waiting]), approve_all=True)
    with pytest.raises(demo_mod.DemoError) as err:
        asyncio.run(demo.drive_run("run-000000000001", "reproduce"))
    assert err.value.exit_code == demo_mod.EXIT_BLOCKED and "which order id?" in err.value.reason


@pytest.mark.req("FR-48")
@pytest.mark.parametrize(("code", "label"), [(2, "BLOCKED"), (1, "FAILED"), (3, "TIMEOUT")])
def test_main_reports_the_step_and_reason_with_typed_exit_codes(
    scripts: tuple[ModuleType, ModuleType],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    code: int,
    label: str,
) -> None:
    _, demo_mod = scripts

    async def failing(_options: Any) -> Any:
        raise demo_mod.DemoError("reproduce", "status FAILED, verdict none", code)

    monkeypatch.setattr(demo_mod, "run_demo", failing)
    assert demo_mod.main(["--yes"]) == code
    assert f"{label} at step 'reproduce': status FAILED, verdict none" in capsys.readouterr().err


@pytest.mark.req("FR-48")
def test_relative_work_dir_and_summary_path_are_resolved_before_the_demo_runs(
    scripts: tuple[ModuleType, ModuleType], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _, demo_mod = scripts
    seen: list[Any] = []

    async def fake(options: Any) -> Any:
        seen.append(options)
        return demo_mod.DemoSummary(api_url="http://127.0.0.1:1", verdict="VERIFIED_REPRODUCTION")

    monkeypatch.setattr(demo_mod, "run_demo", fake)
    monkeypatch.chdir(tmp_path)
    assert demo_mod.main(["--yes", "--work-dir", "out/work", "--summary-json", "out/new/summary.json"]) == 0
    # git archive runs in the demo repository, so a relative work directory must not reach it
    assert seen[0].work_dir == (tmp_path / "out" / "work").resolve()
    summary = (tmp_path / "out" / "new" / "summary.json").read_text(encoding="utf-8")
    assert '"verdict": "VERIFIED_REPRODUCTION"' in summary


@pytest.mark.req("FR-48")
def test_summary_names_verdicts_dataset_capsule_and_timings(scripts: tuple[ModuleType, ModuleType]) -> None:
    _, demo_mod = scripts
    summary = demo_mod.DemoSummary(
        api_url="http://127.0.0.1:1",
        verdict="VERIFIED_REPRODUCTION",
        run_status="COMPLETED",
        baseline_rows=1054,
        final_rows=5,
        final_bytes=569,
        dataset_status="one_minimal",
        fix_verdict="VERIFIED_ON_PATCH",
        fixed_commit="91ca1049345c2853aa797926667621fcc190741b",
        timings_s={"reproduce": 46.1, "total": 117.0},
    )
    text = demo_mod.format_summary(summary)
    for fragment in ("VERIFIED_REPRODUCTION", "5 rows, 569 bytes", "baseline 1054 rows", "VERIFIED_ON_PATCH"):
        assert fragment in text
    assert "reproduce 46.1" in text and "total 117.0" in text
    assert summary.as_dict()["final_rows"] == 5


# ----------------------------------------------------------------------------------- stack
@pytest.mark.req("FR-48", "NFR-13")
def test_stack_argv_and_environment_isolate_a_test_project(scripts: tuple[ModuleType, ModuleType]) -> None:
    stack_mod, _ = scripts
    stack = stack_mod.Stack(
        docker="docker", root=REPO_ROOT, project="bctest-stack-x1", ephemeral_ports=True, worker_id="bctest-stack-x1"
    )
    argv = stack.compose("ps")
    assert argv[:4] == ["docker", "compose", "--project-name", "bctest-stack-x1"]
    assert argv[-1] == "ps" and argv.count("-f") == 1
    env = stack.env({"PATH": "x", "BUGCLONE_API_PORT": "7460"})
    assert env["BUGCLONE_WORKER_ID"] == "bctest-stack-x1"
    for var in ("BUGCLONE_API_PORT", "BUGCLONE_WEB_PORT", "BUGCLONE_MCP_PORT", "BUGCLONE_PROMETHEUS_PORT"):
        assert env[var] == ""  # compose publishes 127.0.0.1::<port>, an ephemeral host port
    overlay = stack_mod.Stack(docker="docker", root=REPO_ROOT, observability=True)
    assert [p.name for p in overlay.files()] == ["compose.local.yaml", "compose.observability.yaml"]
    assert overlay.env({})["BUGCLONE_WORKER_ID"] == "local-worker"


@pytest.mark.req("FR-48")
def test_stack_up_is_blocked_without_images_or_grafana_password(
    scripts: tuple[ModuleType, ModuleType], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stack_mod, _ = scripts
    stack = stack_mod.Stack(docker="docker", root=REPO_ROOT, project="bctest-stack-x2")
    monkeypatch.setattr(stack_mod, "missing_images", lambda _stack: ["bugclone/worker:dev"])
    with pytest.raises(stack_mod.StackError) as err:
        stack_mod.up(stack, home=tmp_path)
    assert err.value.blocked and "just build-images" in str(err.value)
    monkeypatch.setattr(stack_mod, "missing_images", lambda _stack: [])
    monkeypatch.delenv("GF_ADMIN_PASSWORD", raising=False)
    overlay = stack_mod.Stack(docker="docker", root=REPO_ROOT, project="bctest-stack-x2", observability=True)
    with pytest.raises(stack_mod.StackError) as err:
        stack_mod.up(overlay, home=tmp_path)
    assert err.value.blocked and "GF_ADMIN_PASSWORD" in str(err.value)


@pytest.mark.req("FR-48", "NFR-16")
def test_token_file_is_written_privately_and_atomically(scripts: tuple[ModuleType, ModuleType], tmp_path: Path) -> None:
    stack_mod, _ = scripts
    target = tmp_path / "home" / "token"
    stack_mod.write_private(target, "first\n")
    stack_mod.write_private(target, "second\n")
    assert target.read_text(encoding="utf-8") == "second\n"
    assert sorted(p.name for p in target.parent.iterdir()) == ["token"]


class ConflictingClient(FakeClient):
    """``start_run`` answers ``409`` ``failures`` times, then accepts the request."""

    def __init__(self, failures: int, code: str = "VERSION_CONFLICT") -> None:
        super().__init__({})
        self.failures = failures
        self.code = code
        self.keys: list[str | None] = []

    async def start_run(self, case_id: str, **kwargs: Any) -> SimpleNamespace:
        self.keys.append(kwargs.get("idempotency_key"))
        if len(self.keys) <= self.failures:
            raise BugCloneAPIError("resource was modified concurrently", status_code=409, code=self.code)
        return _run(RunStatus.QUEUED)


@pytest.mark.req("FR-48")
def test_start_run_retries_a_rolled_back_conflict_with_the_same_idempotency_key(
    scripts: tuple[ModuleType, ModuleType], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, demo_mod = scripts
    monkeypatch.setattr(demo_mod, "CONFLICT_BACKOFF_S", 0.0)
    client = ConflictingClient(failures=2)
    demo, lines = _demo(demo_mod, client)
    run = asyncio.run(demo.start_run("case-1", "plan-1"))
    assert run.status is RunStatus.QUEUED
    assert len(client.keys) == 3 and len(set(client.keys)) == 1 and client.keys[0]
    assert sum("concurrent change" in line for line in lines) == 2

    stubborn = ConflictingClient(failures=99)
    demo, _ = _demo(demo_mod, stubborn)
    with pytest.raises(BugCloneAPIError):
        asyncio.run(demo.start_run("case-1", "plan-1"))
    assert len(stubborn.keys) == demo_mod.CONFLICT_ATTEMPTS

    other = ConflictingClient(failures=1, code="IDEMPOTENCY_CONFLICT")
    demo, _ = _demo(demo_mod, other)
    with pytest.raises(BugCloneAPIError):
        asyncio.run(demo.start_run("case-1", "plan-1"))
    assert len(other.keys) == 1, "a different request under the same key is never retried"


@pytest.mark.req("FR-48", "NFR-01", "NFR-25")
def test_small_profile_and_metrics_token_are_wired_into_the_stack(
    scripts: tuple[ModuleType, ModuleType], tmp_path: Path
) -> None:
    stack_mod, _ = scripts
    small = stack_mod.Stack(docker="docker", root=REPO_ROOT, project="bctest-stack-x3", small=True)
    assert [p.name for p in small.files()] == ["compose.local.yaml", "compose.small.yaml"]
    token_file = stack_mod.metrics_token_path(tmp_path, "bctest-stack-x3")
    stack_mod.ensure_metrics_token(token_file)
    first = token_file.read_text(encoding="utf-8")
    stack_mod.ensure_metrics_token(token_file)
    assert token_file.read_text(encoding="utf-8") == first, "an existing scrape token is kept"
    observed = stack_mod.Stack(
        docker="docker",
        root=REPO_ROOT,
        project="bctest-stack-x3",
        observability=True,
        metrics_token_file=token_file,
    )
    env = observed.env({})
    assert env["BUGCLONE_METRICS_TOKEN"] == first.strip() and len(first.strip()) >= 32
    assert "BUGCLONE_METRICS_TOKEN" not in small.env({}), "the token is only handed out with the overlay"
    small_yaml = (REPO_ROOT / "infrastructure" / "compose" / "compose.small.yaml").read_text(encoding="utf-8")
    assert "BUGCLONE_SMALL_CPUSET:-0-3" in small_yaml


@pytest.mark.req("FR-48", "NFR-13")
def test_worker_gets_the_group_of_the_docker_socket(
    scripts: tuple[ModuleType, ModuleType], monkeypatch: pytest.MonkeyPatch
) -> None:
    stack_mod, _ = scripts
    stack = stack_mod.Stack(docker="docker", root=REPO_ROOT, project="bctest-stack-x4")
    monkeypatch.setattr(stack_mod, "docker_socket_gid", lambda: 998)
    assert stack.env({})["BUGCLONE_DOCKER_GID"] == "998"
    assert stack.env({"BUGCLONE_DOCKER_GID": "123"})["BUGCLONE_DOCKER_GID"] == "123", "an explicit value wins"
    monkeypatch.setattr(stack_mod, "docker_socket_gid", lambda: None)
    assert "BUGCLONE_DOCKER_GID" not in stack.env({}), "without a local socket the compose default applies"


@pytest.mark.req("FR-44", "NFR-25")
def test_the_metrics_token_file_stays_private_and_is_not_mounted(
    scripts: tuple[ModuleType, ModuleType], tmp_path: Path
) -> None:
    stack_mod, _ = scripts
    token_file = stack_mod.ensure_metrics_token(stack_mod.metrics_token_path(tmp_path, "bctest-stack-x5"))
    if os.name == "posix":
        assert token_file.stat().st_mode & 0o777 == 0o600
    overlay = REPO_ROOT / "infrastructure" / "compose" / "compose.observability.yaml"
    prometheus = yaml.safe_load(overlay.read_text(encoding="utf-8"))["services"]["prometheus"]
    assert not any("secrets" in str(volume) for volume in prometheus["volumes"]), (
        "another user cannot read a 0600 mount"
    )
    assert prometheus["environment"] == {"BUGCLONE_METRICS_TOKEN": "${BUGCLONE_METRICS_TOKEN:-}"}
    assert prometheus["tmpfs"] == ["/etc/prometheus/secrets:size=64k,mode=0700,uid=65534,gid=65534"]
    assert "umask 077" in prometheus["entrypoint"][2]


@pytest.mark.req("FR-48", "NFR-01")
def test_small_profile_parses_docker_stats_units(scripts: tuple[ModuleType, ModuleType]) -> None:
    small_profile = importlib.import_module("small_profile")
    assert small_profile.parse_bytes("512MiB") == 512 * 1024**2
    assert small_profile.parse_bytes("1.5GiB") == int(1.5 * 1024**3)
    assert small_profile.parse_bytes("900kB") == 900_000
    assert small_profile.parse_cpu("398.50%") == pytest.approx(3.985)
    with pytest.raises(ValueError):
        small_profile.parse_bytes("--")


@pytest.mark.req("T-30", "FR-48")
def test_install_smoke_follows_the_marked_steps_of_the_getting_started_guide(
    scripts: tuple[ModuleType, ModuleType],
) -> None:
    install_smoke = importlib.import_module("install_smoke")
    guide = (REPO_ROOT / "docs" / "getting-started.md").read_text(encoding="utf-8")
    steps = install_smoke.parse_guide(guide)
    assert steps == {
        "install": ["uv sync --all-packages", "just build-images"],
        "up": ["just up"],
        "demo": ["just demo --yes"],
        "down": ["just down --volumes"],
    }
    with pytest.raises(install_smoke.SmokeError, match="shell syntax"):
        install_smoke.parse_guide(guide.replace("just up\n", "just up | tee up.log\n", 1))
    with pytest.raises(install_smoke.SmokeError, match="no install-smoke block"):
        install_smoke.parse_guide(guide.replace("<!-- install-smoke: demo -->", ""))


class AnalysingClient(FakeClient):
    """``analyze_case``/``get_analysis`` walk through ``statuses``; ``submit_plan`` may answer ``409`` first."""

    def __init__(self, statuses: list[str], plan_failures: int = 0) -> None:
        super().__init__({})
        self.statuses = list(statuses)
        self.polls = 0
        self.plan_failures = plan_failures
        self.plan_keys: list[str | None] = []

    def _next(self, case_id: str) -> AnalysisOut:
        self.polls += 1
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        warnings = [f"analysis {status.lower()}; poll again for results"] if status in ("PENDING", "RUNNING") else []
        return AnalysisOut(case_id=case_id, status=status, warnings=warnings)  # type: ignore[arg-type]

    async def analyze_case(self, case_id: str) -> AnalysisOut:
        return self._next(case_id)

    async def get_analysis(self, case_id: str) -> AnalysisOut:
        return self._next(case_id)

    async def submit_plan(self, case_id: str, plan: Any, *, idempotency_key: str | None = None) -> AnalysisOut:
        self.plan_keys.append(idempotency_key)
        if len(self.plan_keys) <= self.plan_failures:
            raise BugCloneAPIError("resource was modified concurrently", status_code=409, code="VERSION_CONFLICT")
        return AnalysisOut(case_id=case_id, status="DONE", plan=plan, plan_approval_id="apr-plan")


@pytest.mark.req("FR-48")
def test_the_demo_waits_for_a_running_analysis_before_choosing_a_plan(
    scripts: tuple[ModuleType, ModuleType], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The CI failure: the analysis answered RUNNING and the demo submitted its plan straight away."""
    _, demo_mod = scripts
    monkeypatch.setattr(demo_mod, "ANALYSIS_POLL_S", 0.0)
    client = AnalysingClient(["PENDING", "RUNNING", "RUNNING", "DONE"])
    demo, _ = _demo(demo_mod, client)
    analysis = asyncio.run(demo.analyze("case-1"))
    assert analysis.status == "DONE" and client.polls == 4

    legacy = AnalysisOut(case_id="case-1", warnings=["analysis running; poll again for results"])
    assert demo_mod.analysis_open(legacy), "an API without status still reports the running analysis"
    assert not demo_mod.analysis_open(AnalysisOut(case_id="case-1", status="FAILED"))


@pytest.mark.req("FR-48", "FR-19")
def test_plan_submission_retries_a_rolled_back_conflict_with_the_same_idempotency_key(
    scripts: tuple[ModuleType, ModuleType], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, demo_mod = scripts
    monkeypatch.setattr(demo_mod, "CONFLICT_BACKOFF_S", 0.0)
    client = AnalysingClient(["DONE"], plan_failures=2)
    demo, lines = _demo(demo_mod, client, case="demo-api")
    plan_id, approval_id = asyncio.run(demo.choose_plan("case-1", AnalysisOut(case_id="case-1", status="DONE")))
    assert plan_id.startswith("demo-api-approved-") and approval_id == "apr-plan"
    assert len(client.plan_keys) == 3 and len(set(client.plan_keys)) == 1 and client.plan_keys[0]
    assert sum("concurrent change to the plan submission" in line for line in lines) == 2
