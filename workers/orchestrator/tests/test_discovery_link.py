# SPDX-License-Identifier: Apache-2.0
"""Discovery in the worker: DISCOVERY_VERIFY runs, verdict adoption, approval reconcile, schedule tick.

The application is the in-process Demo Order System double (``FakeRunner``); the discovery finding is a
synthetic row whose recorded lab reference is the failure signature of a real baseline of the demo.
"""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select

from bugclone_api.db.models import (
    CampaignSchedule,
    Capsule,
    DiscoveryCampaign,
    DiscoveryFinding,
    OutboxMessage,
    Run,
    RunSpec,
    Source,
)
from bugclone_api.services._common import utcnow
from bugclone_domain.enums import CampaignStatus, FindingStatus, RunKind, RunStatus, Verdict
from bugclone_domain.errors import BackendUnavailableError
from bugclone_domain.ids import new_id
from bugclone_domain.models.oracle import FailureSignature, ReferenceSignature, VerificationSummary

discovery_worker = pytest.importorskip("bugclone_discovery.worker")


def _spec(project_id: str, source_id: str, **extra: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "project_id": project_id,
        "source_ref": source_id,
        "profile": "compose-pg",
        "actor_profiles": ["customer"],
        "allowed_capabilities": ["rest_contract", "store_observation"],
        "strategies": ["model_based"],
        "budget": {"max_episodes": 2, "max_actions": 20, "max_wall_seconds": 120},
        "seed": 11,
    }
    spec.update(extra)
    return spec


async def _verified_reference(stack: Any, project: str, source: str) -> ReferenceSignature:
    """The demo failure's signature from an ordinary reproduction, re-labelled as a discovery lab reference."""
    case = await stack.case(project, source)
    plan_id, _ = await stack.submit_plan(case)
    run_id = await stack.start_run(case, plan_id=plan_id)
    await stack.drain()
    async with stack.ctx.database.session() as session:
        run = await session.get(Run, run_id)
        assert run is not None and run.verdict == Verdict.VERIFIED_REPRODUCTION, await stack.explain(run_id)
        baseline = ReferenceSignature.model_validate(run.reference_signature)
    return baseline.model_copy(update={"provenance": "discovery_episode", "source_run_id": None})


async def _finding(stack: Any, project: str, source: str, reference: ReferenceSignature) -> tuple[str, str]:
    """A queued campaign plus one strict candidate finding handed off to a fresh case with an approved plan."""
    campaign = await stack.post(
        f"/projects/{project}/discovery/campaigns", {"idempotency_key": new_id(), "spec": _spec(project, source)}
    )
    case = await stack.case(project, source)
    plan_id, _ = await stack.submit_plan(case)
    async with stack.ctx.database.transaction() as session:
        row = await session.get(DiscoveryCampaign, campaign["id"])
        assert row is not None
        finding = DiscoveryFinding(
            id=new_id(),
            campaign_id=row.id,
            project_id=project,
            fingerprint=f"sha256:{new_id()}",
            grouping_key=f"sha256:{new_id()}",
            invariant_ref="shipped-lte-ordered-v1",
            invariant_version=1,
            status=FindingStatus.CANDIDATE,
            expected="shipped never exceeds ordered",
            actual="shipped 18 of 15 ordered",
            occurrence_count=1,
            severity="high",
            confidence="strict",
            case_id=case,
            spec={
                "rule_kind": "store",
                "triage": {
                    "replayed": True,
                    "outcome": "MATCHED_FAILURE",
                    "reference_signature": reference.model_dump(mode="json"),
                },
                "reproduction": {"plan_record_id": plan_id, "requested_by": row.created_by},
            },
        )
        session.add(finding)
        await session.flush()
        finding_id = finding.id
    return finding_id, case


async def _verification_run(stack: Any, finding_id: str, case: str) -> str:
    worker = discovery_worker.DiscoveryWorker(stack.ctx)
    await worker.reproduce({"finding_id": finding_id, "case_id": case})
    await worker.reproduce({"finding_id": finding_id, "case_id": case})  # idempotent hand-off
    async with stack.ctx.database.session() as session:
        rows = list((await session.execute(select(Run).where(Run.case_id == case))).scalars())
        assert len(rows) == 1 and rows[0].kind == RunKind.DISCOVERY_VERIFY
        return rows[0].id


@pytest.mark.req("BD-16", "BD-17", "DT-13", "FR-25")
async def test_discovery_verify_run_verifies_the_finding_against_its_lab_reference(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        lab = await _verified_reference(stack, project, source)
        finding_id, case = await _finding(stack, project, source, lab)
        run_id = await _verification_run(stack, finding_id, case)
        await stack.drain()

        async with stack.ctx.database.session() as session:
            run = await session.get(Run, run_id)
            assert run is not None and run.status == RunStatus.COMPLETED, await stack.explain(run_id)
            assert run.verdict == Verdict.VERIFIED_REPRODUCTION, await stack.explain(run_id)
            stored = ReferenceSignature.model_validate(run.reference_signature)
            assert stored.provenance == "discovery_episode" and stored.signature_id == lab.signature_id
            summary = VerificationSummary.model_validate(run.verification)
            assert summary.matched_replays >= 3 and summary.negative_control == "PASS"
            finding = await session.get(DiscoveryFinding, finding_id, populate_existing=True)
            assert finding is not None
            assert finding.status == FindingStatus.VERIFIED_DEFECT
            assert finding.confidence == "strict"
            assert finding.spec["reproduction"]["run_id"] == run_id
            assert finding.spec["reproduction"]["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        out = await stack.get(f"/discovery/findings/{finding_id}")
        assert out["status"] == "VERIFIED_DEFECT"


@pytest.mark.req("BD-18", "DT-13")
async def test_a_verified_finding_carries_the_capsule_of_its_verification_run(stack_factory: Any) -> None:
    """BD-18: the finding that a verification run promotes to VERIFIED_DEFECT links that run's capsule
    (reduced fixture, recorded sequence, oracle), so the finding itself can be replayed and exported."""
    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        lab = await _verified_reference(stack, project, source)
        finding_id, case = await _finding(stack, project, source, lab)
        run_id = await _verification_run(stack, finding_id, case)
        await stack.drain()

        async with stack.ctx.database.session() as session:
            run = await session.get(Run, run_id)
            assert run is not None and run.verdict == Verdict.VERIFIED_REPRODUCTION, await stack.explain(run_id)
            capsule = (await session.execute(select(Capsule).where(Capsule.run_id == run_id))).scalar_one()
            assert capsule.manifest_hash, "the verified verification run packaged a capsule"
            finding = await session.get(DiscoveryFinding, finding_id, populate_existing=True)
            assert finding is not None and finding.status == FindingStatus.VERIFIED_DEFECT
            assert finding.capsule_id == capsule.id
            capsule_id = capsule.id
        out = await stack.get(f"/discovery/findings/{finding_id}")
        assert out["capsule_id"] == capsule_id


@pytest.mark.req("BD-18", "DT-13")
async def test_a_finding_that_is_not_verified_links_no_capsule(stack_factory: Any) -> None:
    from bugclone_api.services import discovery as svc

    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        lab = await _verified_reference(stack, project, source)
        finding_id, case = await _finding(stack, project, source, lab)
        run_id = await _verification_run(stack, finding_id, case)
        async with stack.ctx.database.transaction() as session:
            run = await session.get(Run, run_id)
            assert run is not None
            run.status = RunStatus.COMPLETED
            run.verdict = Verdict.FLAKY
        async with stack.ctx.database.transaction() as session:
            assert await svc.adopt_run_verdict(session, run_id) is not None
            finding = await session.get(DiscoveryFinding, finding_id, populate_existing=True)
            assert finding is not None and finding.status == FindingStatus.FLAKY
            assert finding.capsule_id is None, "only a strictly verified finding is exported as a capsule"


@pytest.mark.req("BD-16", "DT-13", "FR-25", "T-17")
async def test_discovery_negative_control_replays_the_sequence_without_the_violating_step(
    stack_factory: Any, short_tmp: Any
) -> None:
    from bugclone_api.db.models import Artifact, Capsule, OracleRun
    from bugclone_api.services.artifacts import to_ref
    from bugclone_domain.enums import OracleOutcome
    from bugclone_orchestrator import replay_capsule
    from bugclone_orchestrator.evaluation import SEQUENCE_NEGATIVE_NOTE
    from bugclone_orchestrator.replay import open_capsule

    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        lab = await _verified_reference(stack, project, source)
        finding_id, case = await _finding(stack, project, source, lab)
        run_id = await _verification_run(stack, finding_id, case)
        before = stack.runner.executions
        await stack.drain()
        async with stack.ctx.database.session() as session:
            run = await session.get(Run, run_id)
            assert run is not None and run.verdict == Verdict.VERIFIED_REPRODUCTION, await stack.explain(run_id)
            assert SEQUENCE_NEGATIVE_NOTE in (run.report or {}).get("limitations", [])
            negatives = (
                await session.execute(
                    select(OracleRun.logical_key, OracleRun.outcome).where(
                        OracleRun.run_id == run_id, OracleRun.is_negative_control.is_(True)
                    )
                )
            ).all()
            assert [(key.split(":")[2], outcome) for key, outcome in negatives] == [("sequence", OracleOutcome.PASS)]
            capsule = (await session.execute(select(Capsule).where(Capsule.run_id == run_id))).scalar_one()
            artifact = await session.get(Artifact, capsule.capsule_artifact_id)
            assert artifact is not None
            ref = to_ref(artifact)
        assert stack.runner.executions > before
        bcz = short_tmp / "discovery.bcz"
        await stack.ctx.artifacts.copy_to_path(ref, bcz)
        bundle = open_capsule(bcz, short_tmp / "opened")
        assert bundle.negative_oracle is not None and bundle.negative_oracle.actions == []
        assert bundle.negative_oracle.expected == bundle.oracle.expected and bundle.oracle.actions
        replay = await replay_capsule(
            bcz,
            source=stack.repo.checkout(stack.repo.bugged_sha, short_tmp / "src"),
            home=stack.home,
            runner=stack.runner,
        )
        assert replay.verdict == Verdict.VERIFIED_REPRODUCTION, replay.model_dump_json(indent=2)
        assert replay.negative_control is not None and replay.negative_control.outcome == OracleOutcome.PASS


@pytest.mark.req("BD-17", "DT-13")
async def test_a_completed_campaign_already_has_the_verification_run_of_each_handoff(stack_factory: Any) -> None:
    """The auto-handoff enqueues the DISCOVERY_VERIFY run before the campaign reports COMPLETED: a client that
    sees COMPLETED finds the reproduction run of every handed-off candidate, without waiting for the outbox."""
    from types import SimpleNamespace

    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        reference = await _verified_reference(stack, project, source)
        finding_id, case = await _finding(stack, project, source, reference)
        async with stack.ctx.database.transaction() as session:
            row = await session.get(DiscoveryFinding, finding_id)
            assert row is not None
            # the case and reviewed plan of the hand-off exist (reproduce_finding answers them again)
            row.spec = {**row.spec, "reproduction": {**row.spec["reproduction"], "plan_id": f"discovery-{finding_id}"}}
            info = {
                "campaign_id": row.campaign_id,
                "project_id": project,
                "created_by": row.spec["reproduction"]["requested_by"],
            }
            candidate = SimpleNamespace(
                status=FindingStatus.CANDIDATE,
                confidence="strict",
                triage=row.spec["triage"],
                fingerprint=row.fingerprint,
            )
        worker = discovery_worker.DiscoveryWorker(stack.ctx)
        await worker._handoffs(info, SimpleNamespace(findings=[candidate]))
        async with stack.ctx.database.session() as session:
            runs = list((await session.execute(select(Run).where(Run.case_id == case))).scalars())
            assert [r.kind for r in runs] == [RunKind.DISCOVERY_VERIFY], "the verification run exists at hand-off"
            run_id = runs[0].id
            finding = await session.get(DiscoveryFinding, finding_id)
            assert finding is not None and finding.spec["reproduction"]["run_id"] == run_id
        await worker.reproduce({"finding_id": finding_id, "case_id": case})  # the outbox event is idempotent
        async with stack.ctx.database.session() as session:
            again = list((await session.execute(select(Run.id).where(Run.case_id == case))).scalars())
            assert again == [run_id]


@pytest.mark.req("BD-16", "BD-17", "DT-13", "FR-25")
async def test_a_handoff_without_a_falsifiable_trigger_uses_the_sequence_negative_control(stack_factory: Any) -> None:
    """A data-triggered (aggregate) hand-off whose trigger no dataset can falsify, and no lab reference:
    the recorded sequence without its violating step is the negative control; it must PASS."""
    from orch_testkit import demo_oracle

    from bugclone_api.db.models import OracleRun
    from bugclone_domain.enums import OracleOutcome
    from bugclone_orchestrator.evaluation import SEQUENCE_NEGATIVE_NOTE

    def no_engine() -> Any:
        raise BackendUnavailableError("engine disabled for this test")

    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        reference = await _verified_reference(stack, project, source)
        finding_id, case = await _finding(stack, project, source, reference)
        plan = {
            "plan_id": f"discovery-{finding_id}"[:64],
            "case_id": case,
            "oracle": demo_oracle().model_dump(mode="json", by_alias=True, exclude_none=True),
            "fixture_strategy": {"data_mode": "synthetic_only", "root_tables": ["public.orders"]},
            "provenance": {"planner": "discovery"},
        }
        out = await stack.post(f"/cases/{case}/plans", {"plan": plan})
        await stack.approve(str(out["plan_approval_id"]))
        async with stack.ctx.database.transaction() as session:
            finding = await session.get(DiscoveryFinding, finding_id)
            assert finding is not None
            spec = dict(finding.spec)
            spec["triage"] = {"replayed": False, "reason": "triage budget exhausted"}  # no lab reference
            spec["reproduction"] = {**spec["reproduction"], "plan_record_id": out["plan"]["plan_id"]}
            finding.spec = spec
        run_id = await _verification_run(stack, finding_id, case)
        executor = stack.executor()
        executor.ctx = stack.with_context(engine_factory=no_engine)
        await stack.drain(executor)
        async with stack.ctx.database.session() as session:
            run = await session.get(Run, run_id)
            assert run is not None and run.verdict == Verdict.VERIFIED_REPRODUCTION, await stack.explain(run_id)
            limitations = (run.report or {}).get("limitations", [])
            assert SEQUENCE_NEGATIVE_NOTE in limitations
            assert any(item.endswith("the discovery hand-off sequence is used instead") for item in limitations)
            negatives = (
                await session.execute(
                    select(OracleRun.logical_key, OracleRun.outcome).where(
                        OracleRun.run_id == run_id, OracleRun.is_negative_control.is_(True)
                    )
                )
            ).all()
            assert [(key.split(":")[2], outcome) for key, outcome in negatives] == [("sequence", OracleOutcome.PASS)]
            finding = await session.get(DiscoveryFinding, finding_id, populate_existing=True)
            assert finding is not None and finding.status == FindingStatus.VERIFIED_DEFECT


@pytest.mark.req("BD-16", "DT-13", "DT-14")
async def test_a_different_failure_than_the_lab_reference_never_verifies_the_finding(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        lab = await _verified_reference(stack, project, source)
        other = FailureSignature(
            kind="invariant_violation", operation_id="cancel_order", failed_check_ids=["elsewhere"]
        )
        wrong = lab.model_copy(update={"signature": other, "signature_id": other.signature_id()})
        finding_id, case = await _finding(stack, project, source, wrong)
        run_id = await _verification_run(stack, finding_id, case)

        def no_engine() -> Any:
            raise BackendUnavailableError("engine disabled for this test")

        executor = stack.executor()
        executor.ctx = stack.with_context(engine_factory=no_engine)
        await stack.drain(executor)

        async with stack.ctx.database.session() as session:
            run = await session.get(Run, run_id)
            assert run is not None and run.status == RunStatus.COMPLETED, await stack.explain(run_id)
            assert run.verdict == Verdict.NO_REPRODUCTION, await stack.explain(run_id)
            assert ReferenceSignature.model_validate(run.reference_signature).signature_id == wrong.signature_id
            assert any("differently" in item for item in (run.report or {}).get("limitations", []))
            finding = await session.get(DiscoveryFinding, finding_id, populate_existing=True)
            assert finding is not None and finding.status == FindingStatus.INCONCLUSIVE


@pytest.mark.req("BD-16", "DT-13")
async def test_verdict_adoption_ignores_runs_without_strict_evidence(stack_factory: Any) -> None:
    from bugclone_api.services import discovery as svc

    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        lab = await _verified_reference(stack, project, source)
        finding_id, case = await _finding(stack, project, source, lab)
        run_id = await _verification_run(stack, finding_id, case)
        async with stack.ctx.database.transaction() as session:
            run = await session.get(Run, run_id)
            assert run is not None
            run.status = RunStatus.COMPLETED
            run.verdict = Verdict.VERIFIED_REPRODUCTION
            run.verification = VerificationSummary(
                matched_replays=3, total_replays=3, negative_control="NOT_RUN", verdict=Verdict.CANDIDATE
            ).model_dump(mode="json")
        async with stack.ctx.database.transaction() as session:
            assert await svc.adopt_run_verdict(session, run_id) is None
            spec_row = await session.get(RunSpec, (await session.get(Run, run_id)).run_spec_id)
            spec_row.params = {**spec_row.params, "finding_id": "someone-else"}
        async with stack.ctx.database.transaction() as session:
            run = await session.get(Run, run_id)
            run.verification = VerificationSummary(
                matched_replays=3, total_replays=3, negative_control="PASS", verdict=Verdict.VERIFIED_REPRODUCTION
            ).model_dump(mode="json")
            finding = await session.get(DiscoveryFinding, finding_id)
            assert await svc.sync_finding(session, finding) is False, "a run enqueued for another finding"
            assert finding.status == FindingStatus.CANDIDATE


@pytest.mark.req("BD-21", "BD-24", "DT-16")
async def test_approval_decided_queues_the_waiting_campaign_and_activates_the_schedule(stack_factory: Any) -> None:
    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        spec = _spec(project, source, allowed_capabilities=["rest_contract", "fault_scenarios"])
        campaign = await stack.post(
            f"/projects/{project}/discovery/campaigns", {"idempotency_key": "gated", "spec": spec}
        )
        assert campaign["status"] == "WAITING_APPROVAL" and campaign["pending_approval_id"]
        schedule = await stack.post(
            f"/projects/{project}/discovery/schedules", {"cron": "*/5 * * * *", "spec": _spec(project, source)}
        )
        async with stack.ctx.database.session() as session:
            sched_row = await session.get(CampaignSchedule, schedule["id"])
            assert sched_row is not None and sched_row.approval_id
            schedule_approval = sched_row.approval_id
        await stack.approve(campaign["pending_approval_id"])
        await stack.approve(schedule_approval)
        await stack.drain()

        async with stack.ctx.database.session() as session:
            row = await session.get(DiscoveryCampaign, campaign["id"], populate_existing=True)
            assert row is not None and row.status == CampaignStatus.QUEUED
            starts = (
                await session.execute(
                    select(OutboxMessage).where(OutboxMessage.event_type == "discovery.campaign.start")
                )
            ).scalars()
            assert campaign["id"] in {m.payload.get("campaign_id") for m in starts}
            sched_row = await session.get(CampaignSchedule, schedule["id"], populate_existing=True)
            assert sched_row is not None and sched_row.approval_status.value == "APPROVED"

        # the schedule fires from the executor's tick once it is due
        async with stack.ctx.database.transaction() as session:
            sched_row = await session.get(CampaignSchedule, schedule["id"])
            sched_row.next_run_at = utcnow() - timedelta(minutes=1)
        report = await stack.executor().run_once()
        assert report.reap is not None and report.reap.campaigns_scheduled == 1
        again = await stack.executor().run_once()
        assert again.reap is not None and again.reap.campaigns_scheduled == 0, "a fired schedule is not due again"
        async with stack.ctx.database.session() as session:
            scheduled = list(
                (
                    await session.execute(
                        select(DiscoveryCampaign).where(DiscoveryCampaign.scope_ref == f"schedule:{schedule['id']}")
                    )
                ).scalars()
            )
            assert len(scheduled) == 1 and scheduled[0].status == CampaignStatus.QUEUED


@pytest.mark.req("BD-21")
async def test_schedule_tick_without_the_discovery_engine_reports_nothing(stack_factory: Any, monkeypatch: Any) -> None:
    from bugclone_api.services import discovery as svc

    def unavailable(name: str) -> Any:
        raise BackendUnavailableError("bugclone-discovery is not installed")

    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        async with stack.ctx.database.session() as session:
            assert (await session.get(Source, source)) is not None
        async with stack.ctx.database.transaction() as session:
            session.add(
                CampaignSchedule(
                    id=new_id(),
                    project_id=project,
                    cron="*/5 * * * *",
                    spec=_spec(project, source),
                    severity_threshold="high",
                    enabled=True,
                    owner_id=(await stack.ctx.service_principal_id()),
                    approval_status="APPROVED",
                    resource_limits={},
                    next_run_at=utcnow() - timedelta(minutes=1),
                )
            )
        monkeypatch.setattr(svc, "discovery_engine", unavailable)
        executor = stack.executor()
        report = await executor.run_once()
        assert report.reap is not None and report.reap.campaigns_scheduled == 0
        assert dataclasses.asdict(report.reap)["errors"] == []


def _store_rule(invariant_id: str, *, provenance: str, version: int = 1) -> Any:
    return {
        "invariant_id": invariant_id,
        "version": version,
        "scope": "api",
        "description": "the order total is never negative (synthetic rule)",
        "provenance": provenance,
        "review_status": "PROPOSED",
        "severity": "high",
    }


@pytest.mark.req("DT-07", "BD-10", "BD-11")
async def test_a_campaign_reads_the_named_registry_proposals_awaiting_approval(stack_factory: Any) -> None:
    from bugclone_domain.enums import InvariantReviewStatus

    async with stack_factory() as stack:
        project = await stack.project()
        for rule in (
            _store_rule("ai-shipped-guess", provenance="AI_PROPOSED"),
            _store_rule("ai-shipped-guess", provenance="AI_PROPOSED", version=2),
            _store_rule("ai-other-guess", provenance="AI_PROPOSED"),
        ):
            out = await stack.post(f"/projects/{project}/invariants", {"spec": rule})
            assert out["review_status"] == "PROPOSED" and out["approval_id"] is None
        async with stack.ctx.database.session() as session:
            found = await discovery_worker.proposed_invariants(session, project, ["ai-shipped-guess", "missing"])
            none = await discovery_worker.proposed_invariants(session, project, [])
        assert sorted(s.version for s in found) == [1, 2] and {s.invariant_id for s in found} == {"ai-shipped-guess"}
        assert none == []
        (chosen,) = discovery_worker.effective_invariants([], [], ["ai-shipped-guess"], found)
        assert chosen.version == 2 and chosen.review_status == InvariantReviewStatus.PROPOSED
        assert not chosen.supports_strict_verification()


class _OfflineBuildSandbox:
    """Sandbox double whose offline image build fails until build egress is granted."""

    runtime_id: str | None = None

    def __init__(self, egress: bool, log: list[bool]) -> None:
        self.egress = egress
        log.append(egress)

    async def start(self) -> None:
        from bugclone_domain.errors import ValidationFailedError

        if not self.egress:
            raise ValidationFailedError("image build failed for service 'api'", details={"build_network": "none"})
        raise BackendUnavailableError("the sandboxed application did not become healthy")

    async def reset(self) -> None:  # pragma: no cover - never reached
        raise AssertionError("not provisioned")

    async def run(self, plan: Any, *, label: str) -> Any:  # pragma: no cover - never reached
        raise AssertionError("not provisioned")

    async def close(self, reason: str) -> None:
        return None


async def _egress_campaign(stack: Any) -> tuple[str, str, Any]:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    campaign = await stack.post(
        f"/projects/{project}/discovery/campaigns", {"idempotency_key": new_id(), "spec": _spec(project, source)}
    )
    assert campaign["status"] == "QUEUED", campaign
    return project, str(campaign["id"]), source


@pytest.mark.req("FR-13", "TH-02", "BD-24")
async def test_an_offline_build_failure_without_the_egress_request_api_fails_with_remediation(
    stack_factory: Any, monkeypatch: Any
) -> None:
    from bugclone_api.services import discovery as svc

    monkeypatch.delattr(svc, "request_dependency_egress", raising=False)
    starts: list[bool] = []
    async with stack_factory() as stack:
        _, campaign_id, _ = await _egress_campaign(stack)
        worker = discovery_worker.DiscoveryWorker(
            stack.ctx, sandbox_factory=lambda app, info: _OfflineBuildSandbox(info["egress"], starts)
        )
        await worker.start({"campaign_id": campaign_id})
        out = await stack.get(f"/discovery/campaigns/{campaign_id}")
        assert out["status"] == "FAILED", out
        assert "ENABLE_DEPENDENCY_EGRESS" in out["stop_reason"] and "app_spec_hash" in out["stop_reason"]
        assert starts == [False]


@pytest.mark.req("FR-13", "TH-02", "BD-24")
async def test_an_offline_build_failure_requests_build_egress_and_the_approved_campaign_builds_with_it(
    stack_factory: Any, monkeypatch: Any
) -> None:
    """INTERFACES 3 on the worker side: the campaign asks ``request_dependency_egress`` with the
    AppSpec hash; after the human approval the restarted campaign builds with egress. The API function
    is the api builder's: until it is merged this test supplies a minimal stand-in with the documented
    signature (it opens the project-scoped approval and parks the campaign)."""
    from bugclone_api.services import approvals
    from bugclone_api.services import discovery as svc
    from bugclone_orchestrator.workflow.gates import egress_scope

    calls: list[dict[str, Any]] = []

    async def request_dependency_egress(session: Any, campaign: Any, *, app_spec_hash: str, reason: str) -> Any:
        calls.append({"campaign": campaign.id, "app_spec_hash": app_spec_hash, "reason": reason})
        scope = egress_scope(project_id=campaign.project_id, case_id=None, app_spec_hash=app_spec_hash, services=[])
        approval = await approvals.request(session, scope=scope, requested_by=campaign.created_by, reason=reason)
        campaign.status = CampaignStatus.WAITING_APPROVAL
        campaign.pending_approval_id = approval.id
        await session.flush()
        return approval

    if not hasattr(svc, "request_dependency_egress"):
        monkeypatch.setattr(svc, "request_dependency_egress", request_dependency_egress, raising=False)
    else:  # the api builder's function is merged: exercise it as it is
        calls.append({"real": True})
    starts: list[bool] = []
    async with stack_factory() as stack:
        _, campaign_id, _ = await _egress_campaign(stack)
        worker = discovery_worker.DiscoveryWorker(
            stack.ctx, sandbox_factory=lambda app, info: _OfflineBuildSandbox(info["egress"], starts)
        )
        await worker.start({"campaign_id": campaign_id})
        out = await stack.get(f"/discovery/campaigns/{campaign_id}")
        assert out["status"] == "WAITING_APPROVAL" and out["pending_approval_id"], out
        if not calls[0].get("real"):
            assert calls[0]["campaign"] == campaign_id and calls[0]["app_spec_hash"].startswith("sha256:")
        await stack.approve(out["pending_approval_id"])
        await stack.drain()  # approval.decided -> the campaign is queued again with its start event
        assert (await stack.get(f"/discovery/campaigns/{campaign_id}"))["status"] == "QUEUED"
        await worker.start({"campaign_id": campaign_id})
        assert starts == [False, True], "the second start builds with the approved egress"


@pytest.mark.req("FR-13", "TH-02", "BD-17")
async def test_the_campaign_egress_scope_is_the_app_spec_hash_of_its_reproduction_runs(
    short_tmp: Any, monkeypatch: Any
) -> None:
    """One build egress approval serves a campaign and the DISCOVERY_VERIFY runs of its findings: the
    campaign binds it to the AppSpec the app adapters build for the snapshot, which is the hash a
    reproduction run computes (``inspect_app``); without the adapters it falls back to its own AppSpec."""
    import builtins

    from orch_testkit import make_demo_repo

    from bugclone_discovery.appmodel import load_app
    from bugclone_domain.canonical import content_hash
    from bugclone_domain.models.app import AppSourceLock
    from bugclone_orchestrator.workflow.inputs import app_hash, inspect_app

    repo = make_demo_repo(short_tmp / "repo")
    checkout = repo.checkout(repo.bugged_sha, short_tmp / "co")
    snapshot = "sha256:" + "5a" * 32
    app = load_app(checkout, source=AppSourceLock(commit=repo.bugged_sha, snapshot_sha256=snapshot))
    reproduction = app_hash(
        await inspect_app(checkout, source_id="src-1", commit=repo.bugged_sha, snapshot_sha256=snapshot)
    )
    assert await discovery_worker.canonical_app_spec_hash(app) == reproduction
    assert content_hash(app.app_spec) != reproduction, "the adapters add their version and notes"

    real_import = builtins.__import__

    def no_adapters(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "bugclone_adapters_apps":
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_adapters)
    monkeypatch.setattr("importlib.import_module", lambda name, *a: no_adapters(name))
    assert await discovery_worker.canonical_app_spec_hash(app) == content_hash(app.app_spec)
