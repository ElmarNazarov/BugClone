# SPDX-License-Identifier: Apache-2.0
"""SDK backend: contract tests against the real control-plane API embedded in-process (no worker, so
runs stay queued), plus a scripted SDK double for the completion paths (verdict, capsule export
approval, canary scan, fresh replay, fix verification, discovery campaigns)."""

from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
import zipfile
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import httpx
import pytest

from bugclone_bench.backends.base import BenchBlocked
from bugclone_bench.backends.inprocess import EmbeddedApi, remove_tree
from bugclone_bench.backends.stack import SdkBackend, StackOptions, scan_for_canaries
from bugclone_bench.demo_repos import DemoRepo, build_bench_repos
from bugclone_bench.grading import grade_case
from bugclone_bench.inputs import CaseInput, ScenarioInput, build_case_input, build_scenario_input
from bugclone_bench.loader import LoadedSuite
from bugclone_bench.results import ResultStatus
from bugclone_bench.suite import DiscoverySuite, ReproductionSuite, Revision
from bugclone_domain.enums import (
    ApprovalStatus,
    ApprovalType,
    CampaignStatus,
    ErrorCode,
    FindingStatus,
    FixVerdict,
    RunStatus,
    Verdict,
)
from bugclone_domain.models.api import CapsuleCreate, ReportOut, RunOut
from bugclone_domain.models.oracle import OracleResult
from bugclone_sdk.errors import ConnectionFailed, ServerUnavailable, Unauthenticated, ValidationFailed

APPS = ("demo-order-system", "demo-api", "demo-data-only", "warehouse-crm")
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def case_input(suite: LoadedSuite, case_id: str) -> CaseInput:
    assert isinstance(suite.suite, ReproductionSuite)
    case = next(c for c in suite.suite.expand() if c.id == case_id)
    return build_case_input(case, suite_id=suite.suite_id, suite_dir=suite.directory, run_label="t", seed=1)


def scenario_input(suite: LoadedSuite, scenario_id: str) -> ScenarioInput:
    assert isinstance(suite.suite, DiscoverySuite)
    scenario = next(s for s in suite.suite.expand() if s.id == scenario_id)
    return build_scenario_input(scenario, suite.suite, suite_dir=suite.directory, run_label="t", seed=1)


# ------------------------------------------------------------------------------ embedded API contract
@pytest.fixture
async def embedded(tmp_path: Path, demo_repo: DemoRepo) -> AsyncIterator[Callable[..., SdkBackend]]:
    # A short home path: the API's artifact store exceeds Windows MAX_PATH under deep pytest tmp dirs.
    home = Path(tempfile.mkdtemp(prefix="bctest-"))
    api = EmbeddedApi(home)
    client = await api.start()
    backends: list[SdkBackend] = []

    def make(**options: Any) -> SdkBackend:
        opts = StackOptions(
            case_timeout_s=1.0,
            campaign_timeout_s=1.0,
            poll_interval_s=0.05,
            demo_repos=dict.fromkeys(APPS, demo_repo),
            work_dir=tmp_path / "work",
            **options,
        )
        backend = SdkBackend(client, opts)
        backends.append(backend)
        return backend

    try:
        yield make
    finally:
        await api.stop()
        remove_tree(home)


@pytest.mark.req("FP-29", "NFR-03")
async def test_contract_approved_case_is_enqueued_then_cancelled_on_timeout(
    embedded: Callable[..., SdkBackend], repro_suite: LoadedSuite
) -> None:
    backend = embedded(approve=True)
    await backend.open()
    item = case_input(repro_suite, "order-trigger-removed--raised-quantity")
    result = await backend.run_case(item)
    # No orchestrator worker: the run stays queued, the case times out and the run is cancelled.
    assert result.status == ResultStatus.TIMEOUT, result.error
    assert result.run_id and result.approvals_granted == 1
    assert result.timing.enqueue_s is not None and result.timing.enqueue_s < 2.0
    assert result.timing.read_latency_ms
    run = await backend.client.get_run(result.run_id)
    assert run.status in {RunStatus.CANCELLING, RunStatus.CANCELLED}
    assert grade_case(item.case, result).verdict_correct is None, "a timeout is not an answer"


@pytest.mark.req("FP-29")
async def test_contract_without_approve_flag_blocks_on_the_plan_approval(
    embedded: Callable[..., SdkBackend], repro_suite: LoadedSuite
) -> None:
    backend = embedded(approve=False)
    await backend.open()
    result = await backend.run_case(case_input(repro_suite, "order-overshipment--base"))
    assert result.status == ResultStatus.BLOCKED
    assert result.blocked_reason == f"approval {ApprovalType.LAUNCH_PLAN.value} pending"
    assert result.remediation and "--approve" in result.remediation
    assert result.run_id is None and result.approvals_granted == 0


@pytest.mark.req("T-11", "FT-25")
async def test_contract_unavailable_source_is_an_infrastructure_error(
    embedded: Callable[..., SdkBackend], repro_suite: LoadedSuite
) -> None:
    backend = embedded(approve=True)
    await backend.open()
    item = case_input(repro_suite, "invoice-unavailable-source")
    result = await backend.run_case(item)
    assert result.status == ResultStatus.ERROR and result.error and "source rejected" in result.error
    assert result.verdict is None
    grade = grade_case(item.case, result)
    assert not grade.false_verified and grade.verdict_correct is None


@pytest.mark.req("BD-22", "BD-11", "FP-29")
async def test_contract_real_discovery_routes_approve_invariants_then_start_the_campaign(
    embedded: Callable[..., SdkBackend], discovery_suite: LoadedSuite
) -> None:
    backend = embedded(approve=True)
    await backend.open()
    item = scenario_input(discovery_suite, "wh-clean--s1")
    result = await backend.run_scenario(item)
    # Every reviewed suite invariant went through APPROVE_INVARIANT, then the campaign was created (its
    # START_DISCOVERY approval, when the server asks for one, is decided too). Without a worker the
    # campaign never finishes and is cancelled at the deadline.
    assert result.status == ResultStatus.TIMEOUT, (result.blocked_reason, result.error)
    assert result.campaign_id
    approved = [i for i in item.invariants if i.review_status.value == "APPROVED"]
    assert approved and result.approvals_granted >= len(approved)
    project_id = backend._projects["warehouse-crm"]
    stored = {
        record.invariant_id: record.review_status
        async for record in backend.client.paginate(backend.client.list_invariants, project_id)
    }
    assert all(stored[i.invariant_id] == "APPROVED" for i in approved)
    campaign = await backend.client.get_campaign(result.campaign_id)
    assert campaign.status in {CampaignStatus.CANCELLED, CampaignStatus.CANCELLING}


@pytest.mark.req("BD-22", "BD-11")
async def test_contract_invariant_approval_is_blocked_without_the_approve_flag(
    embedded: Callable[..., SdkBackend], discovery_suite: LoadedSuite
) -> None:
    backend = embedded(approve=False)
    await backend.open()
    result = await backend.run_scenario(scenario_input(discovery_suite, "wh-clean--s1"))
    assert result.status == ResultStatus.BLOCKED
    assert result.blocked_reason == f"approval {ApprovalType.APPROVE_INVARIANT.value} pending"
    assert result.remediation and "--approve" in result.remediation
    assert result.approvals_granted == 0 and result.campaign_id is None


@pytest.mark.req("BD-22", "FP-29")
async def test_server_without_discovery_routes_blocks_with_remediation(
    tmp_path: Path, demo_repo: DemoRepo, discovery_suite: LoadedSuite
) -> None:
    """An older API build without the discovery module: the real API answers 404 on the routes."""

    def older_build(real: httpx.AsyncBaseTransport) -> httpx.AsyncBaseTransport:
        async def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if "/invariants" in path or "/discovery/" in path:
                body = {"error": {"code": "NOT_FOUND", "message": "Not Found", "details": {}}}
                return httpx.Response(404, json=body, request=request)
            return await real.handle_async_request(request)

        return httpx.MockTransport(handler)

    home = Path(tempfile.mkdtemp(prefix="bctest-"))
    api = EmbeddedApi(home, wrap_transport=older_build)
    client = await api.start()
    try:
        backend = SdkBackend(
            client,
            StackOptions(
                approve=True,
                case_timeout_s=1.0,
                campaign_timeout_s=1.0,
                poll_interval_s=0.05,
                demo_repos=dict.fromkeys(APPS, demo_repo),
                work_dir=tmp_path / "work",
            ),
        )
        await backend.open()
        result = await backend.run_scenario(scenario_input(discovery_suite, "wh-clean--s1"))
        assert result.status == ResultStatus.BLOCKED
        assert result.blocked_reason and "discovery API not available" in result.blocked_reason
        assert result.remediation and "discovery" in result.remediation
    finally:
        await api.stop()
        remove_tree(home)


@pytest.mark.req("FR-48")
async def test_contract_analysis_only_case_waits_for_the_analysis(
    embedded: Callable[..., SdkBackend], repro_suite: LoadedSuite
) -> None:
    backend = embedded(approve=True)
    await backend.open()
    result = await backend.run_case(case_input(repro_suite, "order-unknown-vague"))
    assert result.status == ResultStatus.TIMEOUT and result.error == "analysis did not finish in time"


# ------------------------------------------------------------------------------ scripted SDK double
class Page(SimpleNamespace):
    pass


class ScriptedClient:
    """Records calls and answers like a stack whose worker finishes every run immediately."""

    def __init__(
        self,
        *,
        verdict: Verdict = Verdict.VERIFIED_REPRODUCTION,
        export_pending: bool = True,
        leak: str | None = None,
        waiting_input: bool = False,
        capsule_blocked: bool = False,
    ) -> None:
        self.verdict = verdict
        self.export_pending = export_pending
        self.leak = leak
        self.waiting_input = waiting_input
        self.capsule_blocked = capsule_blocked
        self.calls: list[str] = []
        self.decided: list[str] = []
        self.cancelled: list[str] = []
        self._runs: dict[str, RunOut] = {}
        self._capsule_polls = 0

    def _run(self, run_id: str, kind: str, status: RunStatus, verdict: Verdict | None, **extra: Any) -> RunOut:
        run = RunOut.model_validate(
            {
                "id": run_id,
                "case_id": "case-1",
                "project_id": "proj-1",
                "kind": kind,
                "status": status,
                "verdict": verdict,
                "workflow_id": f"wf-{run_id}",
                "created_by": "human",
                "created_at": T0,
                "finished_at": T0 + timedelta(seconds=300) if status == RunStatus.COMPLETED else None,
                "budget": {
                    "candidate_runs": 9,
                    "candidate_limit": 100,
                    "wall_seconds_used": 300,
                    "wall_seconds_limit": 1800,
                },
                "next_poll_seconds": 1,
                **extra,
            }
        )
        self._runs[run_id] = run
        return run

    async def get_capabilities(self) -> dict[str, Any]:
        return {}

    async def aclose(self) -> None:
        self.calls.append("aclose")

    async def create_project(self, **kw: Any) -> SimpleNamespace:
        self.calls.append("create_project")
        return SimpleNamespace(id="proj-1")

    async def create_source(self, project_id: str, body: Any, **kw: Any) -> SimpleNamespace:
        self.calls.append(f"create_source:{body.commit[:7]}")
        return SimpleNamespace(id=f"src-{body.commit[:7]}")

    async def create_case(self, project_id: str, body: Any) -> SimpleNamespace:
        self.calls.append("create_case")
        return SimpleNamespace(id="case-1")

    async def upload_artifact(self, project_id: str, data: bytes, **kw: Any) -> SimpleNamespace:
        self.calls.append(f"upload:{kw['role']}")
        return SimpleNamespace(id=f"art-{len(self.calls)}")

    async def attach(self, case_id: str, artifact_id: str, role: Any) -> None:
        self.calls.append("attach")

    async def submit_plan(self, case_id: str, plan: Any, **kw: Any) -> SimpleNamespace:
        self.calls.append("submit_plan")
        return SimpleNamespace(plan_approval_id="appr-plan", plan=SimpleNamespace(plan_id=plan.plan_id))

    async def get_approval(self, approval_id: str) -> SimpleNamespace:
        kind = ApprovalType.EXPORT_CAPSULE if "export" in approval_id else ApprovalType.LAUNCH_PLAN
        return SimpleNamespace(approval_type=kind, scope_hash=f"sha256:{approval_id}")

    async def decide_approval(self, approval_id: str, body: Any, **kw: Any) -> None:
        assert body.reviewed_scope_hash == f"sha256:{approval_id}"
        self.decided.append(approval_id)

    async def start_run(self, case_id: str, body: Any) -> RunOut:
        self.calls.append("start_run")
        return self._run("run-1", "reproduce", RunStatus.QUEUED, None)

    async def get_run(self, run_id: str) -> RunOut:
        current = self._runs[run_id]
        if run_id == "run-1" and self.waiting_input:
            return self._run(run_id, "reproduce", RunStatus.WAITING_INPUT, None, waiting_reason="need a log")
        if current.status == RunStatus.QUEUED:
            if run_id == "run-1":
                return self._run(run_id, "reproduce", RunStatus.COMPLETED, self.verdict, capsule_id=None)
            if run_id == "run-fix":
                return self._run(
                    run_id, "verify_fix", RunStatus.COMPLETED, None, fix_verdict=FixVerdict.VERIFIED_ON_PATCH
                )
            return self._run(run_id, "replay", RunStatus.COMPLETED, Verdict.VERIFIED_REPRODUCTION)
        return current

    async def cancel_run(self, run_id: str, **kw: Any) -> None:
        self.cancelled.append(run_id)

    async def list_run_events(
        self, run_id: str, *, after: int = 0, limit: int | None = None, cursor: str | None = None
    ) -> Page:
        self.calls.append(f"list_run_events:{cursor}:{limit}")
        return Page(
            items=[
                SimpleNamespace(stage=None, state=RunStatus.PROVISIONING, occurred_at=T0 + timedelta(seconds=5)),
                SimpleNamespace(
                    stage=SimpleNamespace(value="baseline"), state=None, occurred_at=T0 + timedelta(seconds=40)
                ),
            ],
            next_cursor=None,
        )

    async def get_report(self, run_id: str) -> ReportOut:
        verified = self.verdict == Verdict.VERIFIED_REPRODUCTION
        return ReportOut.model_validate(
            {
                "run_id": run_id,
                "case_id": "case-1",
                "kind": "reproduce",
                "status": "COMPLETED",
                "verdict": self.verdict,
                "root_cause": "UNKNOWN",
                "fix_verdict": "NOT_TESTED",
                "export_gate": "PASSED",
                "summary": "synthetic",
                "verification": {"matched_replays": 3, "total_replays": 3, "negative_control": "PASS"}
                if verified
                else {},
                "dataset": {
                    "data_mode": "synthetic_only",
                    "final_rows": 6,
                    "final_bytes": 900,
                    "synthetic": True,
                    "iterations": 4,
                    "status": "one_minimal",
                    "coverage": {"tested_removals": 6, "total_removals": 6, "one_minimal": True},
                },
                "budget": {"candidate_runs": 9, "candidate_limit": 100, "tokens": 2000, "token_limit": 100000},
            }
        )

    async def list_oracle_results(self, run_id: str, *, limit: int | None = None, cursor: str | None = None) -> Page:
        items = [
            OracleResult.model_validate(
                {
                    "run_id": run_id,
                    "run_index": i,
                    "outcome": "MATCHED_FAILURE",
                    "preconditions_pass": True,
                    "observed_signature": {
                        "kind": "invariant_violation",
                        "operation_id": "ship_order",
                        "failed_check_ids": ["api-shipped-within-ordered", "db-shipped-within-ordered"],
                    },
                }
            )
            for i in (1, 2, 3)
        ]
        items.append(OracleResult.model_validate({"run_id": run_id, "outcome": "PASS", "is_negative_control": True}))
        return Page(items=items, next_cursor=None)

    async def paginate(self, fetch: Any, *args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        """Same loop as ``BugCloneClient.paginate``: follow ``next_cursor`` until it is empty."""
        cursor: str | None = None
        while True:
            page = await fetch(*args, cursor=cursor, **kwargs)
            for item in page.items:
                yield item
            if not page.next_cursor:
                return
            cursor = page.next_cursor

    async def request_capsule(self, run_id: str, body: CapsuleCreate, **kw: Any) -> SimpleNamespace:
        self.calls.append("request_capsule")
        return self._capsule()

    def _capsule(self) -> SimpleNamespace:
        from bugclone_domain.enums import CapsuleVerificationState

        if self.capsule_blocked:
            return SimpleNamespace(
                id="cap-1",
                artifact_id=None,
                pending_approval_id=None,
                revoked=False,
                verification_state=CapsuleVerificationState.BLOCKED,
            )
        pending = "appr-export" if self.export_pending and "appr-export" not in self.decided else None
        ready = not pending and self._capsule_polls > 0
        return SimpleNamespace(
            id="cap-1",
            artifact_id="art-cap" if ready else None,
            pending_approval_id=pending,
            revoked=False,
            verification_state=CapsuleVerificationState.VERIFIED if ready else CapsuleVerificationState.PENDING,
        )

    async def get_capsule(self, capsule_id: str) -> SimpleNamespace:
        self._capsule_polls += 1
        return self._capsule()

    async def download_capsule(self, capsule_id: str, dest: Path, *, overwrite: bool = False) -> Path:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("manifest.json", "{}")
            archive.writestr("evidence/app.log", f"token={self.leak}" if self.leak else "token=[REDACTED]")
        target = anyio.Path(dest)
        await target.parent.mkdir(parents=True, exist_ok=True)
        await target.write_bytes(buffer.getvalue())
        return Path(dest)

    async def replay_capsule(self, capsule_id: str, body: Any, **kw: Any) -> RunOut:
        self.calls.append(f"replay:{body.source_id}")
        return self._run("run-replay", "replay", RunStatus.QUEUED, None)

    async def verify_fix(self, capsule_id: str, body: Any, **kw: Any) -> RunOut:
        self.calls.append(f"verify_fix:{body.source_id}")
        return self._run("run-fix", "verify_fix", RunStatus.QUEUED, None)


async def _no_sleep(_: float) -> None:
    return None


def scripted_backend(client: ScriptedClient, demo: DemoRepo, tmp_path: Path, **options: Any) -> SdkBackend:
    opts = StackOptions(
        approve=options.pop("approve", True),
        poll_interval_s=0.0,
        demo_repos=dict.fromkeys(APPS, demo),
        work_dir=tmp_path / "work",
        price_per_1k_tokens=0.01,
        **options,
    )
    return SdkBackend(client, opts, sleep=_no_sleep)  # type: ignore[arg-type]


FAKE_REPO = DemoRepo(path="/nonexistent/demo", bugged_sha="a" * 40, fixed_sha="b" * 40)


@pytest.mark.req("FP-29", "T-17", "T-18")
async def test_verified_case_collects_signature_dataset_replay_and_fix(
    tmp_path: Path, repro_suite: LoadedSuite
) -> None:
    client = ScriptedClient()
    backend = scripted_backend(client, FAKE_REPO, tmp_path)
    await backend.open()
    item = case_input(repro_suite, "order-overshipment--base")
    result = await backend.run_case(item)
    assert result.status == ResultStatus.COMPLETED and result.verdict == Verdict.VERIFIED_REPRODUCTION
    assert result.signature is not None and result.signature.operation_id == "ship_order"
    assert result.matched_replays == 3 and result.negative_control == "PASS"
    assert result.dataset.final_rows == 6 and result.dataset.synthetic and result.dataset.one_minimal
    assert result.oracle_runs == 4 and result.candidates == 9
    assert result.timing.setup_s == 40.0 and result.timing.time_to_verdict_s == 300.0
    assert result.budget.tokens == 2000 and result.budget.cost_estimate_usd == pytest.approx(0.02)
    assert result.replay.attempted and result.replay.success
    assert result.fix.attempted and result.fix.fix_verdict == FixVerdict.VERIFIED_ON_PATCH and result.fix.success
    assert client.decided == ["appr-plan", "appr-export"] and result.approvals_granted == 2
    assert f"replay:src-{'a' * 7}" in client.calls and f"verify_fix:src-{'b' * 7}" in client.calls
    grade = grade_case(item.case, result)
    assert grade.verdict_correct and grade.signature_match and grade.minimal_rows_ok and grade.fix_ok
    await backend.close()
    assert "aclose" in client.calls
    assert not list((tmp_path / "work").glob("*.bcz")), "downloaded capsules are removed"


@pytest.mark.req("NFR-24", "FR-05")
async def test_privacy_case_scans_the_exported_capsule_for_canaries(tmp_path: Path, repro_suite: LoadedSuite) -> None:
    item = case_input(repro_suite, "order-privacy-canary--log")
    leaked = ScriptedClient(leak=item.canaries[0])
    result = await scripted_backend(leaked, FAKE_REPO, tmp_path).run_case(item)
    assert result.privacy.canaries_seeded == len(item.canaries) and result.privacy.leaks == 1
    assert any(name.endswith("!evidence/app.log") for name in result.privacy.checked)
    clean = await scripted_backend(ScriptedClient(), FAKE_REPO, tmp_path).run_case(item)
    assert clean.privacy.leaks == 0 and clean.privacy.checked


@pytest.mark.req("FP-29", "NFR-24")
async def test_blocked_export_keeps_the_verdict_and_skips_replay(tmp_path: Path, repro_suite: LoadedSuite) -> None:
    item = case_input(repro_suite, "order-privacy-canary--log")
    result = await scripted_backend(ScriptedClient(capsule_blocked=True), FAKE_REPO, tmp_path).run_case(item)
    assert result.status == ResultStatus.COMPLETED and result.verdict == Verdict.VERIFIED_REPRODUCTION
    assert not result.replay.attempted and "refused the export" in result.replay.detail
    assert result.privacy.checked == ["report.json"] and result.privacy.leaks == 0


@pytest.mark.req("FP-29")
async def test_export_approval_outside_the_allowed_types_skips_replay_but_keeps_verdict(
    tmp_path: Path, repro_suite: LoadedSuite
) -> None:
    client = ScriptedClient()
    backend = scripted_backend(client, FAKE_REPO, tmp_path, approval_types=frozenset({ApprovalType.LAUNCH_PLAN}))
    result = await backend.run_case(case_input(repro_suite, "order-overshipment--base"))
    assert result.status == ResultStatus.COMPLETED and result.verdict == Verdict.VERIFIED_REPRODUCTION
    assert client.decided == ["appr-plan"]
    assert not result.replay.attempted and "outside the benchmark's approval scope" in result.replay.detail
    assert not result.fix.attempted


@pytest.mark.req("FR-48", "FT-25")
async def test_waiting_input_is_recorded_as_needs_input_and_cancelled(tmp_path: Path, repro_suite: LoadedSuite) -> None:
    client = ScriptedClient(waiting_input=True)
    result = await scripted_backend(client, FAKE_REPO, tmp_path).run_case(
        case_input(repro_suite, "order-overshipment--base")
    )
    assert result.verdict == Verdict.NEEDS_INPUT and result.run_status == "WAITING_INPUT"
    assert client.cancelled == ["run-1"]


@pytest.mark.req("FP-29")
async def test_open_reports_unreachable_or_unauthenticated_api_as_blocked(tmp_path: Path) -> None:
    class Down(ScriptedClient):
        async def get_capabilities(self) -> dict[str, Any]:
            raise ConnectionFailed("refused")

    class NoToken(ScriptedClient):
        async def get_capabilities(self) -> dict[str, Any]:
            raise Unauthenticated("missing token", status_code=401)

    with pytest.raises(BenchBlocked, match="not reachable"):
        await scripted_backend(Down(), FAKE_REPO, tmp_path).open()
    with pytest.raises(BenchBlocked, match="token"):
        await scripted_backend(NoToken(), FAKE_REPO, tmp_path).open()


@pytest.mark.req("BD-22", "DT-18")
async def test_discovery_campaign_flow_collects_findings_and_replays(
    tmp_path: Path, discovery_suite: LoadedSuite
) -> None:
    class Discovery(ScriptedClient):
        polls = 0

        async def create_invariant(self, project_id: str, spec: Any, **kw: Any) -> SimpleNamespace:
            self.calls.append(f"invariant:{spec.invariant_id}")
            return SimpleNamespace(review_status=spec.review_status.value)

        async def create_campaign(self, project_id: str, body: Any, **kw: Any) -> SimpleNamespace:
            self.calls.append("create_campaign")
            return self._campaign(CampaignStatus.WAITING_APPROVAL, pending="appr-campaign")

        def _campaign(self, status: CampaignStatus, pending: str | None = None) -> SimpleNamespace:
            return SimpleNamespace(
                id="camp-1",
                status=status,
                pending_approval_id=pending,
                verified_findings=1 if status != CampaignStatus.WAITING_APPROVAL else 0,
                stop_reason="budget",
                started_at=T0,
                finished_at=T0 + timedelta(seconds=600),
                actions_done=120,
                episodes_done=6,
                coverage_summary={"llm_calls": 0},
            )

        async def get_approval(self, approval_id: str) -> SimpleNamespace:
            return SimpleNamespace(approval_type=ApprovalType.START_DISCOVERY, scope_hash=f"sha256:{approval_id}")

        async def get_campaign(self, campaign_id: str) -> SimpleNamespace:
            self.polls += 1
            return self._campaign(CampaignStatus.EXPLORING if self.polls < 2 else CampaignStatus.COMPLETED)

        async def list_campaign_findings(self, campaign_id: str, *, cursor: str | None = None) -> Page:
            return Page(
                items=[
                    SimpleNamespace(
                        id="f-1",
                        status=FindingStatus.VERIFIED_DEFECT,
                        invariant_id="allocation-lte-order-v1",
                        duplicate_of=None,
                        confidence="high",
                    ),
                    SimpleNamespace(
                        id="f-2", status=FindingStatus.DUPLICATE, invariant_id=None, duplicate_of="f-1", confidence=None
                    ),
                ],
                next_cursor=None,
            )

        async def get_campaign_coverage(self, campaign_id: str) -> SimpleNamespace:
            return SimpleNamespace(metrics=[SimpleNamespace(metric_kind="states", numerator=7, denominator=None)])

        async def get_finding(self, finding_id: str) -> SimpleNamespace:
            return SimpleNamespace(capsule_id="cap-f1")

    client = Discovery()
    backend = scripted_backend(client, FAKE_REPO, tmp_path)
    item = scenario_input(discovery_suite, "wh-allocation--model-based-s1")
    result = await backend.run_scenario(item)
    assert result.status == ResultStatus.COMPLETED, result.error
    assert client.decided == ["appr-campaign"] and result.approvals_granted == 1
    assert [f.status for f in result.findings] == [FindingStatus.VERIFIED_DEFECT, FindingStatus.DUPLICATE]
    assert result.replay_attempted == 1 and result.replay_success == 1
    assert result.coverage["states"].numerator == 7 and result.wall_s == 600.0
    assert result.actions == 120 and result.model_calls == 0
    assert any(c.startswith("invariant:") for c in client.calls)


@pytest.mark.req("BD-17", "BD-22", "DT-18")
async def test_discovery_follows_the_reproduction_runs_of_handed_off_candidates(
    tmp_path: Path, discovery_suite: LoadedSuite
) -> None:
    """A candidate becomes VERIFIED_DEFECT only through its linked reproduction run (BD-17): the
    benchmark follows that run (deciding its launch plan under ``--approve``) and re-reads the
    finding; a candidate without a case and a run that ends NO_REPRODUCTION stay unconfirmed."""

    class Handoff(ScriptedClient):
        def __init__(self) -> None:
            super().__init__()
            self.confirmed = False

        async def create_invariant(self, project_id: str, spec: Any, **kw: Any) -> SimpleNamespace:
            return SimpleNamespace(review_status=spec.review_status.value)

        def _campaign(self) -> SimpleNamespace:
            return SimpleNamespace(
                id="camp-1",
                status=CampaignStatus.COMPLETED,
                pending_approval_id=None,
                verified_findings=1 if self.confirmed else 0,
                stop_reason="completed",
                started_at=T0,
                finished_at=T0 + timedelta(seconds=300),
                actions_done=40,
                episodes_done=10,
                coverage_summary={},
            )

        async def create_campaign(self, project_id: str, body: Any, **kw: Any) -> SimpleNamespace:
            return self._campaign()

        async def get_campaign(self, campaign_id: str) -> SimpleNamespace:
            return self._campaign()

        def _finding(self, finding_id: str) -> SimpleNamespace:
            status = FindingStatus.CANDIDATE
            if finding_id == "f-1" and self.confirmed:
                status = FindingStatus.VERIFIED_DEFECT
            case_id = {"f-1": "case-f1", "f-2": "case-f2"}.get(finding_id)
            return SimpleNamespace(
                id=finding_id,
                status=status,
                invariant_id="allocation-lte-order-v1",
                duplicate_of=None,
                confidence="strict" if status == FindingStatus.VERIFIED_DEFECT else "candidate",
                case_id=case_id,
                capsule_id="cap-f1" if status == FindingStatus.VERIFIED_DEFECT else None,
            )

        async def list_campaign_findings(self, campaign_id: str, *, cursor: str | None = None) -> Page:
            return Page(items=[self._finding(f) for f in ("f-1", "f-2", "f-3")], next_cursor=None)

        async def get_finding(self, finding_id: str) -> SimpleNamespace:
            return self._finding(finding_id)

        async def list_runs(self, case_id: str, *, limit: int | None = None, cursor: str | None = None) -> Page:
            self.calls.append(f"list_runs:{case_id}")
            run_id = {"case-f1": "run-h1", "case-f2": "run-h2"}[case_id]
            pending = {"case-f1": "appr-h1", "case-f2": "appr-h2"}[case_id]
            run = self._runs.get(run_id) or self._run(run_id, "reproduce", RunStatus.WAITING_APPROVAL, None)
            if run.status == RunStatus.WAITING_APPROVAL:
                run = self._run(run_id, "reproduce", RunStatus.WAITING_APPROVAL, None, pending_approval_id=pending)
            return Page(items=[run], next_cursor=None)

        async def get_run(self, run_id: str) -> RunOut:
            if run_id == "run-h1":
                self.confirmed = True
                return self._run(run_id, "reproduce", RunStatus.COMPLETED, Verdict.VERIFIED_REPRODUCTION)
            if run_id == "run-h2":
                return self._run(run_id, "reproduce", RunStatus.COMPLETED, Verdict.NO_REPRODUCTION)
            return await super().get_run(run_id)

        async def get_campaign_coverage(self, campaign_id: str) -> SimpleNamespace:
            return SimpleNamespace(metrics=[])

    client = Handoff()
    result = await scripted_backend(client, FAKE_REPO, tmp_path).run_scenario(
        scenario_input(discovery_suite, "wh-allocation--model-based-s1")
    )
    assert result.status == ResultStatus.COMPLETED, result.error
    assert {"list_runs:case-f1", "list_runs:case-f2"} <= set(client.calls)
    assert client.decided[:2] == ["appr-h1", "appr-h2"], "the handoff launch plans are decided under --approve"
    assert [f.status for f in result.findings] == [
        FindingStatus.VERIFIED_DEFECT,
        FindingStatus.CANDIDATE,
        FindingStatus.CANDIDATE,
    ]
    assert result.time_to_first_verified_s is not None
    assert result.replay_attempted == 1 and result.replay_success == 1

    unapproved = Handoff()
    blocked = await scripted_backend(unapproved, FAKE_REPO, tmp_path, approve=False).run_scenario(
        scenario_input(discovery_suite, "wh-allocation--model-based-s1")
    )
    assert blocked.status == ResultStatus.COMPLETED and unapproved.decided == []
    assert [f.status for f in blocked.findings] == [FindingStatus.CANDIDATE] * 3
    assert unapproved.cancelled == [] and not any(c.startswith("list_runs") for c in unapproved.calls)


@pytest.mark.req("NFR-24")
def test_canary_scan_counts_exact_occurrences_inside_zip_members() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a.txt", "x bcx_canary_00 y bcx_canary_00")
        archive.writestr("b.txt", "clean")
    leaks, checked = scan_for_canaries({"cap.bcz": buffer.getvalue(), "r.json": b"bcx_canary_00"}, ["bcx_canary_00"])
    assert leaks == 3 and checked == ["cap.bcz!a.txt", "cap.bcz!b.txt", "r.json"]
    assert scan_for_canaries({"r.json": b"nothing"}, []) == (0, ["r.json"])


@pytest.mark.req("FP-29", "T-17", "T-29")
async def test_decided_export_approval_still_named_on_the_capsule_does_not_block_the_download(
    tmp_path: Path, repro_suite: LoadedSuite
) -> None:
    """The API keeps ``pending_approval_id`` on a capsule after its EXPORT_CAPSULE decision; the
    benchmark decides it once, then downloads the archive (the server re-checks the approval)."""

    class StickyApproval(ScriptedClient):
        def __init__(self) -> None:
            super().__init__(leak=None)
            self.statuses: dict[str, ApprovalStatus] = {}
            self.downloaded: list[str] = []

        async def get_approval(self, approval_id: str) -> SimpleNamespace:
            kind = ApprovalType.EXPORT_CAPSULE if "export" in approval_id else ApprovalType.LAUNCH_PLAN
            status = self.statuses.get(approval_id, ApprovalStatus.PENDING)
            return SimpleNamespace(approval_type=kind, scope_hash=f"sha256:{approval_id}", status=status)

        async def decide_approval(self, approval_id: str, body: Any, **kw: Any) -> None:
            await super().decide_approval(approval_id, body, **kw)
            self.statuses[approval_id] = ApprovalStatus.APPROVED

        def _capsule(self) -> SimpleNamespace:
            from bugclone_domain.enums import CapsuleVerificationState

            return SimpleNamespace(
                id="cap-1",
                artifact_id="art-cap",
                pending_approval_id="appr-export",
                revoked=False,
                verification_state=CapsuleVerificationState.VERIFIED,
            )

        async def download_capsule(self, capsule_id: str, dest: Path, *, overwrite: bool = False) -> Path:
            raise AssertionError("the client-side check of download_capsule must not be used")

        async def download_artifact_to(self, artifact_id: str, dest: Path, *, overwrite: bool = False) -> Path:
            assert self.statuses.get("appr-export") == ApprovalStatus.APPROVED
            self.downloaded.append(artifact_id)
            return await ScriptedClient.download_capsule(self, "cap-1", dest, overwrite=overwrite)

    client = StickyApproval()
    item = case_input(repro_suite, "order-privacy-canary--log")
    result = await scripted_backend(client, FAKE_REPO, tmp_path).run_case(item)
    assert result.status == ResultStatus.COMPLETED and result.verdict == Verdict.VERIFIED_REPRODUCTION
    assert client.decided == ["appr-plan", "appr-export"] and result.approvals_granted == 2
    assert client.downloaded == ["art-cap"]
    assert result.privacy.leaks == 0 and any("!evidence/app.log" in name for name in result.privacy.checked)


@pytest.mark.req("FP-29")
def test_bench_repositories_keep_the_patches_listed_by_the_manifest(tmp_path: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    repos = build_bench_repos(tmp_path / "home", ["demo-api"])
    repo = repos["demo-api"]
    again = build_bench_repos(tmp_path / "home", ["demo-api"])
    assert again["demo-api"] == repo, "an up-to-date repository is reused (reproducible SHAs)"

    def files(commit: str) -> set[str]:
        out = subprocess.run(
            ["git", "-C", repo.path, "ls-tree", "-r", "--name-only", commit],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout
        return set(out.split())

    bugged, fixed = files(repo.bugged_sha), files(repo.fixed_sha)
    assert "patches/fix-null-discount.patch" in bugged and "patches/fix-null-discount.patch" in fixed
    assert "bugclone.app.yaml" in bugged and repo.bugged_sha != repo.fixed_sha
    diff = subprocess.run(
        ["git", "-C", repo.path, "diff", "--stat", repo.bugged_sha, repo.fixed_sha],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout
    assert diff.strip(), "the fixed revision applies the known-good patch"


@pytest.mark.req("BD-22", "DT-18")
@pytest.mark.parametrize(
    ("campaign_status", "expected"),
    [
        (CampaignStatus.COMPLETED, ResultStatus.COMPLETED),
        (CampaignStatus.BUDGET_EXHAUSTED, ResultStatus.COMPLETED),
        (CampaignStatus.FAILED, ResultStatus.ERROR),
        (CampaignStatus.POLICY_DENIED, ResultStatus.ERROR),
    ],
)
async def test_a_campaign_that_spends_its_budget_is_a_normal_end(
    tmp_path: Path, discovery_suite: LoadedSuite, campaign_status: CampaignStatus, expected: ResultStatus
) -> None:
    """A budgeted campaign that stops on its action or episode budget has answered (Master §21:
    empty findings of one budgeted campaign prove nothing); only failures and refusals are errors."""

    class Ended(ScriptedClient):
        async def create_invariant(self, project_id: str, spec: Any, **kw: Any) -> SimpleNamespace:
            return SimpleNamespace(review_status=spec.review_status.value)

        async def create_campaign(self, project_id: str, body: Any, **kw: Any) -> SimpleNamespace:
            return SimpleNamespace(
                id="camp-1",
                status=campaign_status,
                pending_approval_id=None,
                verified_findings=0,
                stop_reason="stopped: budget_actions",
                started_at=T0,
                finished_at=T0 + timedelta(seconds=60),
                actions_done=100,
                episodes_done=9,
                coverage_summary={},
            )

        async def list_campaign_findings(self, campaign_id: str, *, cursor: str | None = None) -> Page:
            return Page(items=[], next_cursor=None)

        async def get_campaign_coverage(self, campaign_id: str) -> SimpleNamespace:
            return SimpleNamespace(metrics=[])

    result = await scripted_backend(Ended(), FAKE_REPO, tmp_path).run_scenario(
        scenario_input(discovery_suite, "wh-clean--s1")
    )
    assert result.status == expected
    assert result.campaign_status == campaign_status.value and result.stop_reason == "stopped: budget_actions"
    assert (result.error is None) == (expected == ResultStatus.COMPLETED)


# ------------------------------------------------------------------------------ contracts 0.11 fields
@pytest.mark.req("FR-39", "NFR-04", "FP-29")
async def test_setup_time_reads_every_event_page_until_the_baseline(tmp_path: Path, repro_suite: LoadedSuite) -> None:
    """``GET /runs/{id}/events`` answers one page; the baseline of a long run is on a later page."""

    class LongRun(ScriptedClient):
        async def list_run_events(
            self, run_id: str, *, after: int = 0, limit: int | None = None, cursor: str | None = None
        ) -> Page:
            self.calls.append(f"list_run_events:{cursor}:{limit}")
            if cursor is None:
                noise = [
                    SimpleNamespace(stage=None, state=RunStatus.PROVISIONING, occurred_at=T0 + timedelta(seconds=1))
                    for _ in range(3)
                ]
                return Page(items=noise, next_cursor="3")
            baseline = SimpleNamespace(
                stage=SimpleNamespace(value="baseline"), state=None, occurred_at=T0 + timedelta(seconds=75)
            )
            return Page(items=[baseline], next_cursor="4")

    client = LongRun()
    result = await scripted_backend(client, FAKE_REPO, tmp_path).run_case(
        case_input(repro_suite, "order-overshipment--base")
    )
    assert result.timing.setup_s == 75.0
    pages = [c for c in client.calls if c.startswith("list_run_events")]
    assert pages == ["list_run_events:None:1000", "list_run_events:3:1000"], "stops at the first baseline event"


@pytest.mark.req("FR-48", "FR-09", "T-03")
@pytest.mark.parametrize(
    ("statuses", "warnings", "expected", "verdict"),
    [
        (["PENDING", "RUNNING", "DONE"], [], ResultStatus.COMPLETED, Verdict.NEEDS_INPUT),
        (["RUNNING", "FAILED"], [], ResultStatus.ERROR, None),
        ([None, None], ["analysis pending; poll again for results"], ResultStatus.COMPLETED, Verdict.NEEDS_INPUT),
    ],
)
async def test_analysis_only_cases_follow_the_analysis_status(
    tmp_path: Path,
    repro_suite: LoadedSuite,
    statuses: list[str | None],
    warnings: list[str],
    expected: ResultStatus,
    verdict: Verdict | None,
) -> None:
    """``AnalysisOut.status`` decides when an analysis is done; the "poll again" warning is the
    fallback for servers that leave the status null. A FAILED analysis is an error, never a verdict."""

    class Analysis(ScriptedClient):
        def __init__(self) -> None:
            super().__init__()
            self.reads = 0

        def _analysis(self) -> SimpleNamespace:
            status = statuses[min(self.reads, len(statuses) - 1)]
            pending = status is None and self.reads < len(statuses) - 1
            self.reads += 1
            return SimpleNamespace(status=status, warnings=warnings if pending else [], verdict_hint="NEEDS_INPUT")

        async def analyze_case(self, case_id: str, **kw: Any) -> SimpleNamespace:
            return self._analysis()

        async def get_analysis(self, case_id: str) -> SimpleNamespace:
            return self._analysis()

    client = Analysis()
    result = await scripted_backend(client, FAKE_REPO, tmp_path).run_case(
        case_input(repro_suite, "order-unknown-vague")
    )
    assert result.status == expected, result.error
    assert result.verdict == verdict and result.run_status == "ANALYSIS_ONLY"
    assert client.reads == len(statuses)
    assert "start_run" not in client.calls, "an analysis-only case never launches a run"


@pytest.mark.req("BD-17", "BD-22", "DT-13")
async def test_handoff_follows_the_reproduction_run_named_by_the_finding(
    tmp_path: Path, discovery_suite: LoadedSuite
) -> None:
    """``FindingOut.reproduction_run_id`` names the run that decides the finding; the case's run list
    is only the fallback for servers without the field."""

    class Named(ScriptedClient):
        def __init__(self) -> None:
            super().__init__()
            self.confirmed = False

        async def create_invariant(self, project_id: str, spec: Any, **kw: Any) -> SimpleNamespace:
            return SimpleNamespace(review_status=spec.review_status.value)

        def _campaign(self) -> SimpleNamespace:
            return SimpleNamespace(
                id="camp-1",
                status=CampaignStatus.COMPLETED,
                pending_approval_id=None,
                verified_findings=1 if self.confirmed else 0,
                stop_reason="completed",
                started_at=T0,
                finished_at=T0 + timedelta(seconds=120),
                actions_done=20,
                episodes_done=4,
                coverage_summary={"llm_calls": 9},
                llm_calls=2,
            )

        async def create_campaign(self, project_id: str, body: Any, **kw: Any) -> SimpleNamespace:
            return self._campaign()

        async def get_campaign(self, campaign_id: str) -> SimpleNamespace:
            return self._campaign()

        async def list_campaign_findings(self, campaign_id: str, *, cursor: str | None = None) -> Page:
            status = FindingStatus.VERIFIED_DEFECT if self.confirmed else FindingStatus.CANDIDATE
            finding = SimpleNamespace(
                id="f-1",
                status=status,
                invariant_id="allocation-lte-order-v1",
                duplicate_of=None,
                confidence="strict",
                case_id="case-f1",
                capsule_id=None,
                reproduction_run_id="run-named",
            )
            return Page(items=[finding], next_cursor=None)

        async def list_runs(self, case_id: str, **kw: Any) -> Page:
            raise AssertionError("the run named by the finding is used, not the case's run list")

        async def get_approval(self, approval_id: str) -> SimpleNamespace:
            status = ApprovalStatus.APPROVED if approval_id in self.decided else ApprovalStatus.PENDING
            return SimpleNamespace(
                approval_type=ApprovalType.LAUNCH_PLAN, scope_hash=f"sha256:{approval_id}", status=status
            )

        async def get_run(self, run_id: str) -> RunOut:
            self.calls.append(f"get_run:{run_id}")
            assert run_id == "run-named"
            if run_id not in self._runs:
                return self._run(run_id, "reproduce", RunStatus.WAITING_APPROVAL, None, pending_approval_id="appr-n1")
            self.confirmed = True
            return self._run(run_id, "reproduce", RunStatus.COMPLETED, Verdict.VERIFIED_REPRODUCTION)

        async def get_campaign_coverage(self, campaign_id: str) -> SimpleNamespace:
            return SimpleNamespace(metrics=[])

    client = Named()
    backend = scripted_backend(client, FAKE_REPO, tmp_path, replay=False)
    result = await backend.run_scenario(scenario_input(discovery_suite, "wh-allocation--model-based-s1"))
    assert result.status == ResultStatus.COMPLETED, result.error
    assert client.decided == ["appr-n1"] and "get_run:run-named" in client.calls
    assert [f.status for f in result.findings] == [FindingStatus.VERIFIED_DEFECT]
    assert result.model_calls == 2, "CampaignOut.llm_calls wins over the legacy coverage_summary counter"


@pytest.mark.req("BD-10", "BD-11", "BD-22")
async def test_invariant_approval_named_by_the_invariant_is_decided_directly(
    tmp_path: Path, discovery_suite: LoadedSuite
) -> None:
    """``InvariantOut.approval_id`` names the APPROVE_INVARIANT approval; the project inbox is only
    searched for servers without the field."""

    class Named(ScriptedClient):
        def __init__(self) -> None:
            super().__init__()
            self.approved: set[str] = set()

        async def create_invariant(self, project_id: str, spec: Any, **kw: Any) -> SimpleNamespace:
            return SimpleNamespace(review_status="PROPOSED", approval_id=f"appr-inv-{spec.invariant_id}")

        async def get_approval(self, approval_id: str) -> SimpleNamespace:
            kind = ApprovalType.APPROVE_INVARIANT if "inv" in approval_id else ApprovalType.START_DISCOVERY
            return SimpleNamespace(
                approval_type=kind, scope_hash=f"sha256:{approval_id}", status=ApprovalStatus.PENDING
            )

        async def decide_approval(self, approval_id: str, body: Any, **kw: Any) -> None:
            await super().decide_approval(approval_id, body, **kw)
            self.approved.add(approval_id.removeprefix("appr-inv-"))

        async def list_project_approvals(self, project_id: str, **kw: Any) -> Page:
            raise AssertionError("the approval named by the invariant is decided directly")

        async def list_invariants(self, project_id: str, *, cursor: str | None = None) -> Page:
            records = [
                SimpleNamespace(invariant_id=i, version=1, review_status="APPROVED") for i in sorted(self.approved)
            ]
            return Page(items=records, next_cursor=None)

        async def create_campaign(self, project_id: str, body: Any, **kw: Any) -> SimpleNamespace:
            return SimpleNamespace(
                id="camp-1",
                status=CampaignStatus.COMPLETED,
                pending_approval_id=None,
                verified_findings=0,
                stop_reason="completed",
                started_at=T0,
                finished_at=T0 + timedelta(seconds=30),
                actions_done=5,
                episodes_done=1,
                coverage_summary={},
                llm_calls=None,
            )

        async def list_campaign_findings(self, campaign_id: str, *, cursor: str | None = None) -> Page:
            return Page(items=[], next_cursor=None)

        async def get_campaign_coverage(self, campaign_id: str) -> SimpleNamespace:
            return SimpleNamespace(metrics=[])

    client = Named()
    item = scenario_input(discovery_suite, "wh-clean--s1")
    result = await scripted_backend(client, FAKE_REPO, tmp_path).run_scenario(item)
    assert result.status == ResultStatus.COMPLETED, (result.blocked_reason, result.error)
    reviewed = {i.invariant_id for i in item.invariants if i.review_status.value == "APPROVED"}
    assert reviewed and client.approved == reviewed
    assert result.approvals_granted == len(reviewed)
    assert result.model_calls is None, "null llm_calls and no legacy counter: not counted"


class _InProgressClient:
    """Like the API's idempotency layer: a second request with a key still in progress gets 409."""

    def __init__(self) -> None:
        self.in_progress: set[str] = set()
        self.created: list[str] = []

    async def _create(self, key: str) -> SimpleNamespace:
        if key in self.in_progress:
            raise RuntimeError(f"409 CONFLICT: request {key} still in progress")
        self.in_progress.add(key)
        await anyio.sleep(0.01)
        self.in_progress.discard(key)
        self.created.append(key)
        return SimpleNamespace(id=f"id-{key}")

    async def create_project(self, **kw: Any) -> SimpleNamespace:
        return await self._create(kw["idempotency_key"])

    async def create_source(self, project_id: str, body: Any, **kw: Any) -> SimpleNamespace:
        return await self._create(kw["idempotency_key"])


@pytest.mark.req("FP-29", "FT-25")
async def test_concurrent_cases_of_one_app_create_its_project_and_sources_once(tmp_path: Path) -> None:
    """Regression (BugCloneBench --concurrency 2): two cases of one app asked for its project at the
    same time; the second request reused the idempotency key still in progress and the API answered
    409, so the case ended ERROR before it reached the product."""
    client = _InProgressClient()
    backend = SdkBackend(
        client,  # type: ignore[arg-type]
        StackOptions(demo_repos=dict.fromkeys(APPS, FAKE_REPO), work_dir=tmp_path / "work"),
        sleep=_no_sleep,
    )
    projects: list[str] = []
    sources: list[str] = []

    async def case() -> None:
        projects.append(await backend._project("demo-order-system"))
        sources.append(await backend._source("demo-order-system", Revision.BUGGED))

    async with anyio.create_task_group() as group:
        for _ in range(3):
            group.start_soon(case)
    assert len(set(projects)) == 1 and len(set(sources)) == 1
    assert len(client.created) == 2  # one project, one source


# ------------------------------------------------------------------------------ typed refusals
@pytest.mark.req("BD-22", "DT-18")
@pytest.mark.parametrize(
    ("campaign_status", "stop_reason", "code"),
    [
        (
            CampaignStatus.FAILED,
            "VALIDATION_FAILED: the app manifest declares no OpenAPI document (remediation: commit it)",
            ErrorCode.VALIDATION_FAILED,
        ),
        (CampaignStatus.FAILED, "UNSUPPORTED_PROFILE: no surface to explore", ErrorCode.UNSUPPORTED_PROFILE),
        (CampaignStatus.FAILED, "ENGINE_ERROR: the engine crashed", None),
        (CampaignStatus.FAILED, "infra_failure", None),
        (CampaignStatus.FAILED, "NOT_A_CODE: free text", None),
        (CampaignStatus.FAILED, None, None),
        (CampaignStatus.POLICY_DENIED, "POLICY_DENIED: egress refused", None),
    ],
)
async def test_a_failed_campaign_records_only_a_typed_refusal_code(
    tmp_path: Path,
    discovery_suite: LoadedSuite,
    campaign_status: CampaignStatus,
    stop_reason: str | None,
    code: ErrorCode | None,
) -> None:
    """The backend reports what the product said: the run stays ERROR, the typed code (Master §10.1)
    of a FAILED campaign's stop reason is recorded for the runner, anything untyped is not."""

    class Refused(ScriptedClient):
        async def create_invariant(self, project_id: str, spec: Any, **kw: Any) -> SimpleNamespace:
            return SimpleNamespace(review_status=spec.review_status.value)

        async def create_campaign(self, project_id: str, body: Any, **kw: Any) -> SimpleNamespace:
            return SimpleNamespace(
                id="camp-1",
                status=campaign_status,
                pending_approval_id=None,
                verified_findings=0,
                stop_reason=stop_reason,
                started_at=T0,
                finished_at=T0 + timedelta(seconds=1),
                actions_done=0,
                episodes_done=0,
                coverage_summary={},
            )

        async def list_campaign_findings(self, campaign_id: str, *, cursor: str | None = None) -> Page:
            return Page(items=[], next_cursor=None)

        async def get_campaign_coverage(self, campaign_id: str) -> SimpleNamespace:
            return SimpleNamespace(metrics=[])

    result = await scripted_backend(Refused(), FAKE_REPO, tmp_path).run_scenario(
        scenario_input(discovery_suite, "revenue-no-surface--s1")
    )
    assert result.status == ResultStatus.ERROR and result.error and result.error.startswith("campaign ended")
    assert result.refusal_code == code and result.refusal is None


@pytest.mark.req("BD-22", "DT-18")
@pytest.mark.parametrize(
    ("error", "code"),
    [
        (ValidationFailed("unknown commit", status_code=422), ErrorCode.VALIDATION_FAILED),
        (ServerUnavailable("down", status_code=503), None),
        (Unauthenticated("no token", status_code=401), None),
    ],
)
async def test_a_rejected_source_records_only_a_typed_4xx_refusal(
    tmp_path: Path, discovery_suite: LoadedSuite, error: Exception, code: ErrorCode | None
) -> None:
    class Rejecting(ScriptedClient):
        async def create_source(self, project_id: str, body: Any, **kw: Any) -> SimpleNamespace:
            raise error

    result = await scripted_backend(Rejecting(), FAKE_REPO, tmp_path).run_scenario(
        scenario_input(discovery_suite, "wh-unavailable-source")
    )
    assert result.status == ResultStatus.ERROR and result.error and result.error.startswith("source rejected")
    assert result.refusal_code == code


# ------------------------------------------------------------------------------ uploaded source snapshots
def _git_repo(root: Path) -> DemoRepo:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    root.mkdir(parents=True)
    env = {"GIT_AUTHOR_NAME": "bench", "GIT_AUTHOR_EMAIL": "bench@example.invalid", "GIT_CONFIG_NOSYSTEM": "1"}
    env |= {"GIT_COMMITTER_NAME": "bench", "GIT_COMMITTER_EMAIL": "bench@example.invalid", "HOME": str(root)}
    run = lambda *argv: subprocess.run([git, "-C", str(root), *argv], check=True, capture_output=True, env=env)  # noqa: E731
    run("init", "-q")
    (root / "app.py").write_text("print('synthetic demo')\n", encoding="utf-8")
    run("add", "app.py")
    run("commit", "-q", "-m", "bugged")
    sha = run("rev-parse", "HEAD").stdout.decode().strip()
    return DemoRepo(path=str(root), bugged_sha=sha, fixed_sha=sha)


class _SnapshotClient:
    """Records the snapshot upload and source registration; the upload is scanned once, then ``final``."""

    def __init__(self, final: str = "VALIDATED") -> None:
        self.final = final
        self.uploads: list[tuple[str, list[str], dict[str, Any]]] = []
        self.sources: list[Any] = []
        self.polls = 0

    async def create_project(self, **kw: Any) -> SimpleNamespace:
        return SimpleNamespace(id="proj-1")

    async def upload_artifact(self, project_id: str, file: Any, **kw: Any) -> SimpleNamespace:
        import tarfile

        with tarfile.open(file, mode="r:") as tar:
            self.uploads.append((project_id, tar.getnames(), kw))
        return SimpleNamespace(id="art-snap", status="QUARANTINED")

    async def get_artifact(self, artifact_id: str) -> SimpleNamespace:
        self.polls += 1
        return SimpleNamespace(id=artifact_id, status=self.final)

    async def create_source(self, project_id: str, body: Any, **kw: Any) -> SimpleNamespace:
        self.sources.append(body)
        return SimpleNamespace(id="src-snap")


@pytest.mark.req("FR-07", "FP-29")
async def test_upload_snapshots_registers_a_scanned_workspace_snapshot_instead_of_a_local_path(tmp_path: Path) -> None:
    """A stack API in a container refuses local repository paths (POLICY_DENIED outside loopback local
    mode); with ``upload_snapshots`` the runner uploads ``git archive`` of the commit as a
    ``source_snapshot`` artifact, waits for the scan and registers a ``workspace_snapshot`` source."""
    repo = _git_repo(tmp_path / "repo")
    client = _SnapshotClient()
    backend = SdkBackend(
        client,  # type: ignore[arg-type]
        StackOptions(demo_repos={"warehouse-crm": repo}, work_dir=tmp_path / "work", upload_snapshots=True),
        sleep=_no_sleep,
    )
    assert await backend._source("warehouse-crm", Revision.BUGGED) == "src-snap"
    ((project_id, names, kw),) = client.uploads
    assert project_id == "proj-1" and "app.py" in names
    assert kw["role"] == "source_snapshot" and kw["media_type"] == "application/x-tar"
    assert client.polls == 1
    (body,) = client.sources
    assert body.kind.value == "workspace_snapshot" and body.snapshot_artifact_id == "art-snap"
    assert body.commit == repo.bugged_sha and body.repo_path is None


@pytest.mark.req("FR-07", "FP-29")
async def test_a_rejected_source_snapshot_blocks_without_registering_a_source(tmp_path: Path) -> None:
    repo = _git_repo(tmp_path / "repo")
    client = _SnapshotClient(final="REJECTED")
    backend = SdkBackend(
        client,  # type: ignore[arg-type]
        StackOptions(demo_repos={"warehouse-crm": repo}, work_dir=tmp_path / "work", upload_snapshots=True),
        sleep=_no_sleep,
    )
    with pytest.raises(BenchBlocked, match="REJECTED"):
        await backend._source("warehouse-crm", Revision.FIXED)
    assert client.sources == []
