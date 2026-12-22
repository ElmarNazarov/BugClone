# SPDX-License-Identifier: Apache-2.0
"""Autonomous Bug Discovery (Master spec §21.8): campaigns, findings, coverage, invariants, schedules.

Exit codes of `discover run --wait` and `discover wait` (CI gate): 10 = at least one verified finding,
12 = candidate findings only (inconclusive), 0 = no findings, 13 = infrastructure failure,
14 = policy denial or approval pending, 15 = cancelled, budget exhausted or timed out.
The CI policy (BD-21) is chosen by the user: `--fail-on-severity` lets only verified findings at or above
a severity fail the gate, and `--known-findings` names a baseline of accepted prior findings (a JSON list
of fingerprints or a saved `discover findings --json` page) that never fail it again.
No external issue is ever created automatically.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import typer

from bugclone_cli.core import AllOpt, CursorOpt, ExpectOpt, JsonFlag, LimitOpt, sub_app
from bugclone_cli.exit_codes import Expect, campaign_outcome, outcome_name
from bugclone_cli.helpers import collect_page, load_document, load_model, parse_enum, resolve_project
from bugclone_cli.state import CliState, fail, finish, get_state, page_table, print_table
from bugclone_domain.enums import (
    ApprovalStatus,
    ApprovalType,
    CampaignStatus,
    ExitCode,
    FindingStatus,
    InvariantReviewStatus,
)
from bugclone_domain.models.api import (
    ApprovalOut,
    CampaignCreate,
    CampaignOut,
    FindingOut,
    FindingReproduce,
    FindingReview,
    InvariantCreate,
    ScheduleCreate,
)
from bugclone_domain.models.discovery import DiscoverySpec, InvariantSpec
from bugclone_sdk import BugCloneClient

discover_app = sub_app("Autonomous bug discovery campaigns.")
schedule_app = sub_app("Approved discovery schedules.")
discover_app.add_typer(schedule_app, name="schedules")
invariant_app = sub_app("Typed invariant rules (new revisions are reviewed; running campaigns stay frozen).")

CampaignArg = Annotated[str, typer.Argument(help="Campaign id.")]
FindingArg = Annotated[str, typer.Argument(help="Finding id.")]
ProjectOpt = Annotated[str, typer.Option("--project", "-p", help="Project id, slug or name.")]
TimeoutOpt = Annotated[float, typer.Option("--timeout", min=1, help="Seconds to wait (exit 15 when exceeded).")]
FailOnSeverityOpt = Annotated[
    str | None,
    typer.Option(
        "--fail-on-severity",
        help="CI policy: only verified findings of this severity or higher fail the gate (low|medium|high|critical).",
    ),
]
KnownFindingsOpt = Annotated[
    Path | None,
    typer.Option(
        "--known-findings",
        exists=True,
        dir_okay=False,
        readable=True,
        help="CI baseline: JSON list of accepted finding fingerprints (or a saved 'discover findings --json' page).",
    ),
]

SEVERITIES = ("low", "medium", "high", "critical")
#: Findings that are not open defects: they never count toward the CI gate.
CLOSED_FINDINGS = frozenset({FindingStatus.EXPECTED_BEHAVIOR, FindingStatus.DISMISSED, FindingStatus.DUPLICATE})


@dataclass(frozen=True)
class GatePolicy:
    """User-selected discovery CI policy (Master §21.4 BD-21)."""

    fail_on_severity: str | None = None
    known_fingerprints: frozenset[str] = frozenset()

    @property
    def active(self) -> bool:
        return self.fail_on_severity is not None or bool(self.known_fingerprints)

    def gates(self, finding: FindingOut) -> bool:
        """Whether this finding may fail the gate: not in the baseline and at or above the threshold.
        A finding without a recorded severity is never filtered out (the policy fails closed)."""
        if finding.fingerprint in self.known_fingerprints:
            return False
        if self.fail_on_severity is None or finding.severity is None:
            return True
        level = finding.severity.strip().lower()
        if level not in SEVERITIES:
            return True
        return SEVERITIES.index(level) >= SEVERITIES.index(self.fail_on_severity)


def _severity(value: str | None) -> str | None:
    level = value.strip().lower() if value else None
    if level is not None and level not in SEVERITIES:
        fail(f"unknown severity {value!r}; choose one of: {', '.join(SEVERITIES)}", exit_code=ExitCode.INFRA_OR_CONFIG)
    return level


def known_fingerprints(document: Any) -> frozenset[str]:
    """Fingerprints of a baseline file: a list of strings, a list of findings, or a page with `items`."""
    items = document.get("items") if isinstance(document, dict) else document
    if not isinstance(items, list):
        fail("--known-findings must hold a JSON list or a findings page", exit_code=ExitCode.INFRA_OR_CONFIG)
    out: set[str] = set()
    for item in items:
        value = item.get("fingerprint") if isinstance(item, dict) else item
        if not isinstance(value, str) or not value.strip():
            fail("--known-findings entries need a fingerprint", exit_code=ExitCode.INFRA_OR_CONFIG)
        out.add(value.strip())
    return frozenset(out)


def _policy(fail_on_severity: str | None, known: Path | None) -> GatePolicy:
    return GatePolicy(
        fail_on_severity=_severity(fail_on_severity),
        known_fingerprints=known_fingerprints(load_document(known)) if known is not None else frozenset(),
    )


def gated_campaign(campaign: CampaignOut, findings: list[FindingOut], policy: GatePolicy) -> CampaignOut:
    """The campaign as the CI policy sees it: only open findings the policy gates are counted. Without a
    policy the campaign is unchanged, so the default gate stays the server's counters."""
    if not policy.active:
        return campaign
    gating = [f for f in findings if f.status not in CLOSED_FINDINGS and policy.gates(f)]
    verified = sum(1 for f in gating if f.status == FindingStatus.VERIFIED_DEFECT)
    return campaign.model_copy(update={"findings_count": len(gating), "verified_findings": verified})


ReviewDecision = Literal["confirm_rule", "expected_behavior", "dismiss", "duplicate"]


def _campaign_line(c: CampaignOut) -> str:
    line = (
        f"campaign {c.id} {c.status.value}: episodes={c.episodes_done} actions={c.actions_done} "
        f"findings={c.findings_count} verified={c.verified_findings}"
    )
    if c.stop_reason:
        line += f" stop={c.stop_reason}"
    return line


def _human_campaign(c: Any) -> None:
    typer.echo(_campaign_line(c))
    if c.pending_approval_id:
        typer.echo(f"pending approval: bugclone approval review {c.pending_approval_id}")


def _emit_gate(
    st: CliState,
    campaign: CampaignOut,
    expect: Expect | None,
    policy: GatePolicy | None = None,
    findings: list[FindingOut] | None = None,
) -> None:
    policy = policy or GatePolicy()
    gated = gated_campaign(campaign, findings or [], policy)
    code = campaign_outcome(gated, expect)
    result: dict[str, Any] = {
        "campaign": campaign,
        "outcome": outcome_name(campaign_outcome(gated, None)),
        "expect": expect.value if expect else None,
        "exit_code": int(code),
    }
    if policy.active:
        result["policy"] = {
            "fail_on_severity": policy.fail_on_severity,
            "known_findings": len(policy.known_fingerprints),
            "gating_findings": gated.findings_count,
            "gating_verified_findings": gated.verified_findings,
        }

    def human(_: Any) -> None:
        typer.echo(_campaign_line(campaign))
        typer.echo(f"outcome: {result['outcome']} (exit {int(code)})")

    st.emit(result, human=human)
    finish(code)


async def _wait(st: CliState, c: BugCloneClient, campaign_id: str, limit_s: float, poll: float) -> CampaignOut:
    campaign = await c.wait_for_campaign(campaign_id, timeout=limit_s, poll_interval=poll)
    st.progress(_campaign_line(campaign))
    return campaign


async def _all_findings(c: BugCloneClient, campaign_id: str) -> list[FindingOut]:
    return [f async for f in c.paginate(c.list_campaign_findings, campaign_id)]


async def _wait_gated(
    st: CliState, c: BugCloneClient, campaign_id: str, limit_s: float, poll: float, policy: GatePolicy
) -> tuple[CampaignOut, list[FindingOut]]:
    campaign = await _wait(st, c, campaign_id, limit_s, poll)
    return campaign, (await _all_findings(c, campaign.id) if policy.active else [])


@discover_app.command("run", help="Start a discovery campaign from a DiscoverySpec file (YAML/JSON).")
def discover_run(
    ctx: typer.Context,
    project: ProjectOpt,
    spec: Annotated[Path, typer.Option("--spec", exists=True, dir_okay=False, readable=True)],
    wait: Annotated[bool, typer.Option("--wait", help="Wait for the campaign and exit with the gate code.")] = False,
    timeout: TimeoutOpt = 6 * 3600.0,
    poll: Annotated[float, typer.Option("--poll", min=0.5, help="Polling interval (seconds).")] = 5.0,
    expect: ExpectOpt = None,
    fail_on_severity: FailOnSeverityOpt = None,
    known_findings: KnownFindingsOpt = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    raw = load_document(spec)
    policy = _policy(fail_on_severity, known_findings)

    async def run(c: BugCloneClient) -> tuple[CampaignOut, list[FindingOut]]:
        pid = (await resolve_project(c, project)).id
        data = dict(raw) if isinstance(raw, dict) else raw
        if isinstance(data, dict):
            data.setdefault("project_id", pid)
        discovery_spec = DiscoverySpec.model_validate(data)
        if discovery_spec.project_id != pid:
            fail("spec project_id does not match --project", exit_code=ExitCode.INFRA_OR_CONFIG)
        campaign = await c.create_campaign(pid, CampaignCreate(spec=discovery_spec, idempotency_key=str(uuid.uuid4())))
        st.progress(_campaign_line(campaign))
        if campaign.pending_approval_id:
            st.progress(f"campaign awaits approval: bugclone approval review {campaign.pending_approval_id}")
        return await _wait_gated(st, c, campaign.id, timeout, poll, policy) if wait else (campaign, [])

    campaign, findings = st.call(run)
    if wait:
        _emit_gate(st, campaign, expect, policy, findings)
    else:
        st.emit(campaign, human=_human_campaign)


@discover_app.command("list", help="List campaigns of a project.")
def discover_list(
    ctx: typer.Context,
    project: ProjectOpt,
    status: Annotated[str | None, typer.Option("--status", help="Campaign status, e.g. EXPLORING.")] = None,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    wanted = parse_enum(CampaignStatus, status, "campaign status")

    async def run(c: BugCloneClient) -> Any:
        pid = (await resolve_project(c, project)).id
        return await collect_page(c.list_campaigns, pid, status=wanted, all_items=all_, limit=limit, cursor=cursor)

    st.emit(st.call(run), human=page_table(["id", "status", "findings_count", "verified_findings", "created_at"]))


@discover_app.command("status", help="Show campaign progress.")
def discover_status(ctx: typer.Context, campaign_id: CampaignArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_campaign(campaign_id)), human=_human_campaign)


@discover_app.command("wait", help="Wait for a campaign and exit with the discovery gate code.")
def discover_wait(
    ctx: typer.Context,
    campaign_id: CampaignArg,
    timeout: TimeoutOpt = 6 * 3600.0,
    poll: Annotated[float, typer.Option("--poll", min=0.5)] = 5.0,
    expect: ExpectOpt = None,
    fail_on_severity: FailOnSeverityOpt = None,
    known_findings: KnownFindingsOpt = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    policy = _policy(fail_on_severity, known_findings)
    campaign, findings = st.call(lambda c: _wait_gated(st, c, campaign_id, timeout, poll, policy))
    _emit_gate(st, campaign, expect, policy, findings)


@discover_app.command("findings", help="List findings of a campaign.")
def discover_findings(
    ctx: typer.Context,
    campaign_id: CampaignArg,
    status: Annotated[str | None, typer.Option("--status", help="Finding status, e.g. CANDIDATE.")] = None,
    severity: Annotated[str | None, typer.Option("--severity", help="low | medium | high | critical")] = None,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    wanted = parse_enum(FindingStatus, status, "finding status")
    level = severity.strip().lower() if severity else None
    if level is not None and level not in SEVERITIES:
        fail(
            f"unknown severity {severity!r}; choose one of: {', '.join(SEVERITIES)}", exit_code=ExitCode.INFRA_OR_CONFIG
        )
    page = st.call(
        lambda c: collect_page(
            c.list_campaign_findings,
            campaign_id,
            status=wanted,
            severity=level,
            all_items=all_,
            limit=limit,
            cursor=cursor,
        )
    )
    st.emit(
        page, human=page_table(["id", "status", "severity", "invariant_id", "occurrence_count", "expected", "actual"])
    )


@discover_app.command("coverage", help="Measured coverage, unvisited and unsupported areas.")
def discover_coverage(ctx: typer.Context, campaign_id: CampaignArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    coverage = st.call(lambda c: c.get_campaign_coverage(campaign_id))

    def human(value: Any) -> None:
        print_table(
            [m.model_dump(mode="json") for m in value.metrics],
            list(value.metrics[0].model_dump().keys()) if value.metrics else ["metric"],
        )
        for item in value.unvisited:
            typer.echo(f"unvisited: {item}")
        for item in value.unsupported:
            typer.echo(f"unsupported: {item}")
        for note in value.notes:
            typer.echo(f"note: {note}")

    st.emit(coverage, human=human)


def _command(name: str, help_text: str) -> None:
    def command(ctx: typer.Context, campaign_id: CampaignArg, json_: JsonFlag = False) -> None:
        st = get_state(ctx, json_)
        method = getattr(BugCloneClient, f"{name}_campaign")
        st.emit(st.call(lambda c: method(c, campaign_id)), human=_human_campaign)

    command.__name__ = f"discover_{name}"
    discover_app.command(name, help=help_text)(command)


_command("pause", "Pause a campaign (idempotent).")
_command("resume", "Resume a paused campaign (idempotent).")
_command("cancel", "Cancel a campaign (idempotent).")


@discover_app.command("finding", help="Show a finding with its evidence references.")
def discover_finding(ctx: typer.Context, finding_id: FindingArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_finding(finding_id)))


@discover_app.command("review", help="Record a human review of a finding.")
def discover_review(
    ctx: typer.Context,
    finding_id: FindingArg,
    decision: Annotated[str, typer.Option("--decision", help="confirm_rule | expected_behavior | dismiss | duplicate")],
    duplicate_of: Annotated[str | None, typer.Option("--duplicate-of")] = None,
    comment: Annotated[str | None, typer.Option("--comment")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    normalized = decision.strip().lower().replace("-", "_")
    if normalized not in ("confirm_rule", "expected_behavior", "dismiss", "duplicate"):
        fail(f"unknown decision {decision!r}", exit_code=ExitCode.INFRA_OR_CONFIG)
    body = FindingReview(decision=cast(ReviewDecision, normalized), duplicate_of=duplicate_of, comment=comment)
    st.emit(st.call(lambda c: c.review_finding(finding_id, body)))


async def reproduction_handoff(c: BugCloneClient, finding_id: str, idempotency_key: str) -> dict[str, Any]:
    """Hand a finding off for reproduction and resolve the plan's ``LAUNCH_PLAN`` approval.

    The API answers with ``FindingReproduceOut`` (case, plan, approval, run and status). An API that predates
    contracts 0.11 names neither the plan nor the approval: the plan is then ``discovery-<finding id>`` and its
    approval is looked up among the case's ``LAUNCH_PLAN`` approvals. The run starts only after a human
    approves that plan.
    """
    handoff = await c.reproduce_finding(finding_id, FindingReproduce(idempotency_key=idempotency_key))
    plan_id = handoff.plan_id or f"discovery-{handoff.finding_id}"[:64]
    approval: ApprovalOut | None = None
    if handoff.approval_id:
        approval = await c.get_approval(handoff.approval_id)
    elif handoff.case_id:
        async for candidate in c.paginate(
            c.list_case_approvals, handoff.case_id, limit=100, approval_type=ApprovalType.LAUNCH_PLAN
        ):
            if candidate.approval_type == ApprovalType.LAUNCH_PLAN and plan_id in candidate.scope.materials:
                approval = candidate
                break
    if approval is None:
        status = "handed_off" if not handoff.run_id else "queued"
    elif approval.status == ApprovalStatus.PENDING:
        status = "approval_required"
    else:
        status = f"plan_{approval.status.value.lower()}"
    return {
        "finding": handoff.finding,
        "finding_id": handoff.finding_id,
        "case_id": handoff.case_id,
        "run_id": handoff.run_id,
        "plan_id": plan_id,
        "approval": approval,
        "deduplicated": handoff.deduplicated,
        "handoff_status": handoff.status,
        "status": status,
    }


@discover_app.command("reproduce", help="Turn a finding into a case + reviewed plan (deduplicated per finding).")
def discover_reproduce(ctx: typer.Context, finding_id: FindingArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    result = st.call(lambda c: reproduction_handoff(c, finding_id, str(uuid.uuid4())))
    approval = result["approval"]
    if approval is not None and approval.status == ApprovalStatus.PENDING:
        st.progress(f"reproduction plan awaits approval: bugclone approval review {approval.id}")

    def human(value: dict[str, Any]) -> None:
        typer.echo(f"finding {finding_id} -> case {value['case_id']} plan {value['plan_id']}: {value['status']}")

    st.emit(result, human=human)


@schedule_app.command("list", help="List discovery schedules.")
def schedule_list(
    ctx: typer.Context,
    project: ProjectOpt,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)

    async def run(c: BugCloneClient) -> Any:
        pid = (await resolve_project(c, project)).id
        return await collect_page(c.list_schedules, pid, all_items=all_, limit=limit, cursor=cursor)

    st.emit(st.call(run), human=page_table(["id", "cron", "severity_threshold", "enabled", "approval_status"]))


@schedule_app.command("create", help="Create a schedule (it runs only after approval).")
def schedule_create(
    ctx: typer.Context,
    project: ProjectOpt,
    cron: Annotated[str, typer.Option("--cron", help="Cron expression, e.g. '0 3 * * *'.")],
    spec: Annotated[Path, typer.Option("--spec", exists=True, dir_okay=False, readable=True)],
    severity_threshold: Annotated[
        str, typer.Option("--severity-threshold", help="low | medium | high | critical")
    ] = "high",
    disabled: Annotated[bool, typer.Option("--disabled")] = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    raw = load_document(spec)

    async def run(c: BugCloneClient) -> Any:
        pid = (await resolve_project(c, project)).id
        data = dict(raw) if isinstance(raw, dict) else raw
        if isinstance(data, dict):
            data.setdefault("project_id", pid)
        body = ScheduleCreate.model_validate(
            {"cron": cron, "spec": data, "severity_threshold": severity_threshold, "enabled": not disabled}
        )
        return await c.create_schedule(pid, body)

    st.emit(st.call(run))


# ------------------------------------------------------------------------------------------- invariants
@invariant_app.command("list", help="List invariant rules of a project.")
def invariant_list(
    ctx: typer.Context,
    project: ProjectOpt,
    review_status: Annotated[str | None, typer.Option("--review-status", help="PROPOSED | APPROVED | ...")] = None,
    invariant_id: Annotated[str | None, typer.Option("--invariant-id", help="Only revisions of this rule.")] = None,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    review = parse_enum(InvariantReviewStatus, review_status, "review status")

    async def run(c: BugCloneClient) -> Any:
        pid = (await resolve_project(c, project)).id
        return await collect_page(
            c.list_invariants,
            pid,
            review_status=review,
            invariant_id=invariant_id,
            all_items=all_,
            limit=limit,
            cursor=cursor,
        )

    st.emit(st.call(run), human=page_table(["id", "invariant_id", "version", "review_status"]))


@invariant_app.command("create", help="Propose an invariant rule from an InvariantSpec file (needs review).")
def invariant_create(
    ctx: typer.Context,
    project: ProjectOpt,
    file: Annotated[Path, typer.Option("--file", "-f", exists=True, dir_okay=False, readable=True)],
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    spec = load_model(InvariantSpec, file)

    async def run(c: BugCloneClient) -> Any:
        pid = (await resolve_project(c, project)).id
        return await c.create_invariant(pid, InvariantCreate(spec=spec))

    st.emit(st.call(run))


def register(app: typer.Typer) -> None:
    app.add_typer(discover_app, name="discover")
    app.add_typer(discover_app, name="discovery", hidden=True)
    app.add_typer(invariant_app, name="invariant")
