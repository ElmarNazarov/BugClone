"""Cases, plans and approvals."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml

from bugclone_cli.core import AllOpt, CursorOpt, JsonFlag, LimitOpt, sub_app
from bugclone_cli.helpers import (
    collect_page,
    infer_role,
    load_document,
    parse_data_mode,
    parse_enum,
    parse_run_profile,
    resolve_project,
)
from bugclone_cli.state import CliState, fail, get_state, is_interactive, page_table
from bugclone_domain.enums import ApprovalStatus, ArtifactRole, CaseCategory, CaseState, ExitCode
from bugclone_domain.models.api import CasePatch, FixProposalCreate, PlanSubmit
from bugclone_domain.models.approvals import ApprovalDecision
from bugclone_domain.models.case import PredicateText
from bugclone_domain.models.oracle import TestPlan
from bugclone_sdk import BugCloneClient

case_app = sub_app("Bug cases: create, attach evidence, analyze, compare.")
plan_app = sub_app("Analysis and test plans (`bugclone plan <case-id>` analyzes).", default="analyze")
approval_app = sub_app("Human approvals (review is interactive only).")

CaseArg = Annotated[str, typer.Argument(help="Case id.")]


# ------------------------------------------------------------------------------------------- cases
@case_app.command("create", help="Create a case.")
def case_create(
    ctx: typer.Context,
    project: Annotated[str, typer.Option("--project", "-p", help="Project id, slug or name.")],
    title: Annotated[str, typer.Option("--title")],
    expected: Annotated[str | None, typer.Option("--expected", help="Expected behaviour (predicate text).")] = None,
    observed: Annotated[str | None, typer.Option("--observed", help="Observed behaviour.")] = None,
    description: Annotated[str | None, typer.Option("--description")] = None,
    source: Annotated[str | None, typer.Option("--source", help="Source id.")] = None,
    category: Annotated[str | None, typer.Option("--category", help="ui | api | data | ui-api-data | ...")] = None,
    data_mode: Annotated[
        str | None, typer.Option("--data-mode", help="synthetic-only | approved-reference-reduction")
    ] = None,
    profile: Annotated[str | None, typer.Option("--profile", help="local-trusted | hardened | cluster")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    kwargs: dict[str, Any] = {
        "description": description,
        "category": parse_enum(CaseCategory, category, "category"),
        "data_mode": parse_data_mode(data_mode),
        "run_profile": parse_run_profile(profile),
    }

    async def run(c: BugCloneClient) -> Any:
        pid = (await resolve_project(c, project)).id
        return await c.create_case(pid, title, expected, observed, source, **kwargs)

    st.emit(st.call(run))


@case_app.command("list", help="List cases of a project.")
def case_list(
    ctx: typer.Context,
    project: Annotated[str, typer.Option("--project", "-p")],
    state: Annotated[str | None, typer.Option("--state", help="DRAFT | NEEDS_INPUT | READY | ...")] = None,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    case_state = parse_enum(CaseState, state, "case state")

    async def run(c: BugCloneClient) -> Any:
        pid = (await resolve_project(c, project)).id
        return await collect_page(c.list_cases, pid, state=case_state, all_items=all_, limit=limit, cursor=cursor)

    st.emit(st.call(run), human=page_table(["id", "title", "state", "latest_verdict", "updated_at"]))


@case_app.command("show", help="Show a case.")
def case_show(ctx: typer.Context, case_id: CaseArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_case(case_id)))


@case_app.command("update", help="Update a case (guarded by its current version).")
def case_update(
    ctx: typer.Context,
    case_id: CaseArg,
    title: Annotated[str | None, typer.Option("--title")] = None,
    description: Annotated[str | None, typer.Option("--description")] = None,
    expected: Annotated[str | None, typer.Option("--expected")] = None,
    observed: Annotated[str | None, typer.Option("--observed")] = None,
    source: Annotated[str | None, typer.Option("--source")] = None,
    data_mode: Annotated[str | None, typer.Option("--data-mode")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    changes: dict[str, Any] = {}
    if title is not None:
        changes["title"] = title
    if description is not None:
        changes["description"] = description
    if expected is not None:
        changes["expected"] = PredicateText(text=expected)
    if observed is not None:
        changes["observed"] = PredicateText(text=observed)
    if source is not None:
        changes["source_id"] = source
    if data_mode is not None:
        changes["data_mode"] = parse_data_mode(data_mode)
    if not changes:
        fail("nothing to update", exit_code=ExitCode.INFRA_OR_CONFIG)

    async def run(c: BugCloneClient) -> Any:
        current = await c.get_case(case_id)
        patch = CasePatch.model_validate({"expected_version": current.version, **changes})
        return await c.update_case(case_id, patch)

    st.emit(st.call(run))


@case_app.command("delete", help="Request case deletion (a human must approve it).")
def case_delete(ctx: typer.Context, case_id: CaseArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    approval = st.call(lambda c: c.delete_case(case_id))
    st.progress(f"deletion requested; review it with: bugclone approval review {approval.id}")
    st.emit(approval)


@case_app.command("attach", help="Upload a file (or reuse --artifact) and attach it to a case.")
def case_attach(
    ctx: typer.Context,
    case_id: CaseArg,
    file: Annotated[Path | None, typer.Argument(exists=True, dir_okay=False, readable=True)] = None,
    role: Annotated[str | None, typer.Option("--role", help="Artifact role (inferred from the extension).")] = None,
    artifact: Annotated[str | None, typer.Option("--artifact", help="Attach an existing artifact id.")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    if (file is None) == (artifact is None):
        fail("pass either a FILE or --artifact", exit_code=ExitCode.INFRA_OR_CONFIG)

    async def run(c: BugCloneClient) -> Any:
        if file is not None:
            case = await c.get_case(case_id)
            uploaded = await c.upload_artifact(case.project_id, file, role=infer_role(file, role))
            st.progress(f"uploaded {file.name} as artifact {uploaded.id} ({uploaded.status.value})")
            return await c.attach_artifact(case_id, uploaded.id, uploaded.role)
        return await c.attach_artifact(case_id, artifact or "", parse_enum(ArtifactRole, role, "artifact role"))

    st.emit(st.call(run))


@case_app.command("artifacts", help="List artifacts attached to a case.")
def case_artifacts(ctx: typer.Context, case_id: CaseArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    items = st.call(lambda c: c.list_case_artifacts(case_id))

    def human(value: Any) -> None:
        rows = [
            {
                "artifact": i.artifact.id,
                "role": i.role,
                "media_type": i.artifact.media_type,
                "status": i.artifact.status,
            }
            for i in value["items"]
        ]
        page_table(["artifact", "role", "media_type", "status"])({"items": rows})

    st.emit({"items": items}, human=human)


@case_app.command("analyze", help="Analyze evidence: observations, hypotheses, missing inputs and a plan.")
def case_analyze(ctx: typer.Context, case_id: CaseArg, json_: JsonFlag = False) -> None:
    plan_analyze(ctx, case_id, json_)


@case_app.command("observations", help="List extracted observations.")
def case_observations(
    ctx: typer.Context,
    case_id: CaseArg,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    page = st.call(lambda c: collect_page(c.list_observations, case_id, all_items=all_, limit=limit, cursor=cursor))
    st.emit(page, human=page_table(["id", "fact_kind", "text_sanitized"]))


@case_app.command("hypotheses", help="List hypotheses.")
def case_hypotheses(
    ctx: typer.Context,
    case_id: CaseArg,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    page = st.call(lambda c: collect_page(c.list_hypotheses, case_id, all_items=all_, limit=limit, cursor=cursor))
    st.emit(page, human=page_table(["id", "statement", "state"]))


@case_app.command("compare", help="Visual comparison of expected vs actual evidence.")
def case_compare(ctx: typer.Context, case_id: CaseArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_visual_comparison(case_id)))


@case_app.command("fix-proposal", help="Ask for a review-only fix proposal for a verified run.")
def case_fix_proposal(
    ctx: typer.Context,
    case_id: CaseArg,
    run: Annotated[str, typer.Option("--run", help="Run id with a verified reproduction.")],
    max_context_files: Annotated[int | None, typer.Option("--max-context-files", min=1)] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    fields: dict[str, Any] = {"run_id": run, "idempotency_key": _key()}
    if max_context_files:
        fields["max_context_files"] = max_context_files
    st.emit(st.call(lambda c: c.create_fix_proposal(case_id, FixProposalCreate.model_validate(fields))))


def _key() -> str:
    return str(uuid.uuid4())


# ------------------------------------------------------------------------------------------- plans
def _render_analysis(st: CliState) -> Any:
    def human(value: Any) -> None:
        typer.echo(f"case {value.case_id}: {value.verdict_hint or 'analysis'}")
        for obs in value.observations:
            typer.echo(f"  observed: {obs.text_sanitized}")
        for hyp in value.hypotheses:
            typer.echo(f"  hypothesis: {hyp.statement}")
        for missing in value.missing_inputs:
            typer.echo(f"  missing: {missing.question or missing.field}")
        if value.plan is not None:
            typer.echo("plan:")
            typer.echo(yaml.safe_dump(value.plan.model_dump(mode="json", exclude_none=True), sort_keys=False).rstrip())
        for warning in value.warnings:
            typer.echo(f"warning: {warning}", err=True)

    return human


@plan_app.command("analyze", help="Analyze a case and propose a test plan.")
def plan_analyze(ctx: typer.Context, case_id: CaseArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    analysis = st.call(lambda c: c.analyze_case(case_id))
    if analysis.plan_approval_id:
        st.progress(f"plan awaits approval: bugclone approval review {analysis.plan_approval_id}")
    st.emit(analysis, human=_render_analysis(st))


@plan_app.command("show", help="Show the latest analysis and plan.")
def plan_show(ctx: typer.Context, case_id: CaseArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_analysis(case_id)), human=_render_analysis(st))


@plan_app.command("submit", help="Submit a human-written TestPlan (YAML/JSON); a LAUNCH_PLAN approval is requested.")
def plan_submit(
    ctx: typer.Context,
    case_id: CaseArg,
    file: Annotated[Path, typer.Option("--file", "-f", exists=True, dir_okay=False, readable=True)],
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    data = load_document(file)
    if isinstance(data, dict) and "plan" in data and "oracle" not in data:
        body = PlanSubmit.model_validate(data)
    else:
        body = PlanSubmit(plan=TestPlan.model_validate(data))
    analysis = st.call(lambda c: c.submit_plan(case_id, body))
    if analysis.plan_approval_id:
        st.progress(f"plan awaits approval: bugclone approval review {analysis.plan_approval_id}")
    st.emit(analysis, human=_render_analysis(st))


# ------------------------------------------------------------------------------------------- approvals
@approval_app.command("list", help="List approvals of a case.")
def approval_list(
    ctx: typer.Context,
    case: Annotated[str, typer.Option("--case", help="Case id.")],
    status: Annotated[str | None, typer.Option("--status", help="PENDING | APPROVED | ...")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    approval_status = parse_enum(ApprovalStatus, status, "approval status")
    items = st.call(lambda c: c.list_case_approvals(case, status=approval_status))
    st.emit({"items": items}, human=page_table(["id", "approval_type", "status", "expires_at", "reason"]))


@approval_app.command("show", help="Show an approval and its exact scope.")
def approval_show(ctx: typer.Context, approval_id: str, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_approval(approval_id)))


def scope_fingerprint(scope_hash: str) -> str:
    return scope_hash.split(":", 1)[-1][:12]


@approval_app.command("review", help="Interactively review an approval (cannot be automated).")
def approval_review(ctx: typer.Context, approval_id: str) -> None:
    st = get_state(ctx)
    if st.json:
        fail("approval review is interactive; --json is not supported", exit_code=ExitCode.INFRA_OR_CONFIG)
    if not is_interactive():
        fail(
            "approval review requires a human at an interactive terminal",
            exit_code=ExitCode.DENIED,
            remediation="run it yourself in a terminal, or use the web UI; "
            "approvals cannot be granted by scripts or agents",
            code="POLICY_DENIED",
        )
    approval = st.call(lambda c: c.get_approval(approval_id))
    if approval.status != ApprovalStatus.PENDING:
        fail(
            f"approval {approval_id} is {approval.status.value}; nothing to review", exit_code=ExitCode.INFRA_OR_CONFIG
        )
    typer.echo(f"Approval {approval.id}: {approval.approval_type.value}")
    typer.echo(f"Project {approval.project_id}  case {approval.case_id or '-'}  run {approval.run_id or '-'}")
    typer.echo(f"Requested by {approval.requested_by}; expires {approval.expires_at.isoformat()}")
    if approval.reason:
        typer.echo(f"Reason: {approval.reason}")
    typer.echo("Scope (what exactly will be allowed):")
    typer.echo(yaml.safe_dump(approval.scope.model_dump(mode="json", exclude_none=True), sort_keys=False).rstrip())
    typer.echo(f"Scope hash: {approval.scope_hash}")
    decision = typer.prompt("Decision [approve/reject/skip]", default="skip").strip().lower()
    if decision not in {"approve", "reject"}:
        st.progress("no decision recorded")
        return
    expected = scope_fingerprint(approval.scope_hash)
    typed = typer.prompt(f"Type the first 12 characters of the scope hash ({len(expected)} chars) to confirm").strip()
    if typed.lower() != expected.lower():
        fail(
            "scope hash confirmation did not match; nothing was decided",
            exit_code=ExitCode.DENIED,
            code="POLICY_DENIED",
        )
    comment = typer.prompt("Comment (optional)", default="", show_default=False).strip() or None
    body = ApprovalDecision(decision=decision, reviewed_scope_hash=approval.scope_hash, comment=comment)
    st.emit(st.call(lambda c: c.decide_approval(approval_id, body)))


def register(app: typer.Typer) -> None:
    app.add_typer(case_app, name="case")
    app.add_typer(plan_app, name="plan")
    app.add_typer(approval_app, name="approval")
    app.add_typer(approval_app, name="approvals", hidden=True)
