# SPDX-License-Identifier: Apache-2.0
"""Cases, plans and approvals."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml
from pydantic import ValidationError

from bugclone_cli.commands.fixes import create_proposal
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
from bugclone_cli.state import CliState, fail, get_state, is_interactive, page_table, print_table
from bugclone_domain.enums import ApprovalStatus, ApprovalType, ArtifactRole, CaseCategory, CaseState, ExitCode
from bugclone_domain.models.api import (
    CasePatch,
    ConflictResolutionCreate,
    ManualCorrectionCreate,
    OverlayRequest,
    PlanSubmit,
    VisualCompareRequest,
)
from bugclone_domain.models.approvals import ApprovalDecision
from bugclone_domain.models.case import PredicateText
from bugclone_domain.models.oracle import TestPlan
from bugclone_sdk import BugCloneClient

case_app = sub_app("Bug cases: create, attach evidence, analyze, compare.")
plan_app = sub_app("Analysis and test plans (`bugclone plan <case-id>` analyzes).", default="analyze")
approval_app = sub_app("Human approvals (review is interactive only).")
visual_app = sub_app("Visual laboratory of a case: timeline, grounding, corrections, overlays (FP-09).")
conflict_app = sub_app("Evidence conflicts of a case and their human resolution (FT-06).")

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
def case_artifacts(
    ctx: typer.Context,
    case_id: CaseArg,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    page = st.call(lambda c: collect_page(c.list_case_artifacts, case_id, all_items=all_, limit=limit, cursor=cursor))

    def human(value: Any) -> None:
        rows = [
            {
                "artifact": i.artifact.id,
                "role": i.role,
                "media_type": i.artifact.media_type,
                "status": i.artifact.status,
            }
            for i in value.items
        ]
        page_table(["artifact", "role", "media_type", "status"])({"items": rows, "next_cursor": value.next_cursor})

    st.emit(page, human=human)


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


def _mask(value: str, option: str = "--mask") -> tuple[float, float, float, float]:
    parts = [p.strip() for p in value.split(",")]
    try:
        box = tuple(float(p) for p in parts)
    except ValueError:
        box = ()
    if len(box) != 4 or not all(0.0 <= v <= 1.0 for v in box) or box[0] >= box[2] or box[1] >= box[3]:
        fail(
            f"{option} expects x0,y0,x1,y1 normalized to 0..1 with x0<x1 and y0<y1, got {value!r}",
            exit_code=ExitCode.INFRA_OR_CONFIG,
        )
    return box


@case_app.command("compare", help="Visual comparison of expected vs actual screenshots (pixel diff, masks).")
def case_compare(
    ctx: typer.Context,
    case_id: CaseArg,
    expected: Annotated[
        str | None, typer.Option("--expected", help="Expected screenshot artifact id (default: latest reference).")
    ] = None,
    actual: Annotated[
        str | None, typer.Option("--actual", help="Actual screenshot artifact id (default: latest screenshot).")
    ] = None,
    mask: Annotated[
        list[str] | None, typer.Option("--mask", help="Ignored region x0,y0,x1,y1 normalized to 0..1 (repeatable).")
    ] = None,
    threshold: Annotated[int | None, typer.Option("--threshold", min=0, max=255, help="Per-channel tolerance.")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    masks = [_mask(m) for m in mask or []]
    result = st.call(
        lambda c: c.get_visual_comparison(case_id, expected=expected, actual=actual, masks=masks, threshold=threshold)
    )

    def human(value: Any) -> None:
        ratio = "-" if value.pixel_diff_ratio is None else f"{value.pixel_diff_ratio:.4%}"
        typer.echo(f"case {value.case_id}: {value.conclusion} (pixel diff {ratio}, regions {len(value.regions)})")
        typer.echo(f"expected {value.expected_artifact_id or '-'}  actual {value.actual_artifact_id or '-'}")
        if value.diff_artifact_id:
            typer.echo(f"diff artifact {value.diff_artifact_id}")
        for note in value.notes:
            typer.echo(f"note: {note}")

    st.emit(result, human=human)


@case_app.command("fix-proposal", help="Ask for a review-only fix proposal (same as `bugclone fix create`).")
def case_fix_proposal(
    ctx: typer.Context,
    case_id: CaseArg,
    run: Annotated[str, typer.Option("--run", help="Completed run of the case.")],
    max_context_files: Annotated[int | None, typer.Option("--max-context-files", min=1, max=50)] = None,
    json_: JsonFlag = False,
) -> None:
    create_proposal(get_state(ctx, json_), case_id, run, max_context_files, wait=False, timeout=0.0, poll=0.0)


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
@approval_app.command("list", help="List approvals of a case (--case) or a project's approval inbox (--project).")
def approval_list(
    ctx: typer.Context,
    case: Annotated[str | None, typer.Option("--case", help="Case id.")] = None,
    project: Annotated[str | None, typer.Option("--project", "-p", help="Project id, slug or name.")] = None,
    status: Annotated[str | None, typer.Option("--status", help="PENDING | APPROVED | ...")] = None,
    approval_type: Annotated[str | None, typer.Option("--type", help="Approval type, e.g. LAUNCH_PLAN.")] = None,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    if (case is None) == (project is None):
        fail("pass exactly one of --case or --project", exit_code=ExitCode.INFRA_OR_CONFIG)
    approval_status = parse_enum(ApprovalStatus, status, "approval status")
    kind = parse_enum(ApprovalType, approval_type, "approval type")

    async def run(c: BugCloneClient) -> Any:
        if case is not None:
            return await collect_page(
                c.list_case_approvals,
                case,
                status=approval_status,
                approval_type=kind,
                all_items=all_,
                limit=limit,
                cursor=cursor,
            )
        pid = (await resolve_project(c, project or "")).id
        return await collect_page(
            c.list_project_approvals,
            pid,
            status=approval_status,
            approval_type=kind,
            all_items=all_,
            limit=limit,
            cursor=cursor,
        )

    st.emit(st.call(run), human=page_table(["id", "approval_type", "status", "case_id", "expires_at", "reason"]))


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


# ------------------------------------------------------------------------------------------- visual laboratory
def _human_timeline(value: Any) -> None:
    typer.echo(f"case {value.case_id}: visual timeline {value.status}")
    if value.reason:
        typer.echo(f"reason: {value.reason}")
    timeline = value.timeline
    if timeline is None:
        return
    data = timeline.model_dump(mode="json")
    for key in ("frames", "observations", "groundings", "corrections"):
        items = data.get(key)
        if isinstance(items, list):
            typer.echo(f"{key}: {len(items)}")


@visual_app.command("timeline", help="Show the visual timeline of a case (NOT_BUILT, PENDING, READY or FAILED).")
def visual_timeline(ctx: typer.Context, case_id: CaseArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_visual_timeline(case_id)), human=_human_timeline)


@visual_app.command("ground", help="Locate an expected text and/or a DOM selector in the case's frames.")
def visual_ground(
    ctx: typer.Context,
    case_id: CaseArg,
    text: Annotated[str | None, typer.Option("--text", help="Expected text to find.")] = None,
    selector: Annotated[str | None, typer.Option("--selector", help="DOM selector to find.")] = None,
    frame: Annotated[str | None, typer.Option("--frame", help="Only this frame id.")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    if text is None and selector is None:
        fail("pass --text and/or --selector", exit_code=ExitCode.INFRA_OR_CONFIG)
    result = st.call(
        lambda c: c.ground_visual(
            case_id, text=text, selector=selector, frame_id=frame, idempotency_key=str(uuid.uuid4())
        )
    )

    def human(value: Any) -> None:
        typer.echo(f"grounding: {value.status} ({len(value.matches)} matches; recorded: {value.recorded})")
        if value.reason:
            typer.echo(f"reason: {value.reason}")

    st.emit(result, human=human)


@visual_app.command("correct", help="Correct one visual observation (a human correction; the author is you).")
def visual_correct(
    ctx: typer.Context,
    case_id: CaseArg,
    observation_id: Annotated[str, typer.Argument(help="Visual observation id.")],
    action: Annotated[str, typer.Option("--action", help="confirm | reject | replace-text | set-bbox")],
    text: Annotated[str | None, typer.Option("--text", help="Corrected text (replace-text).")] = None,
    bbox: Annotated[str | None, typer.Option("--bbox", help="x0,y0,x1,y1 normalized to 0..1 (set-bbox).")] = None,
    reason: Annotated[str, typer.Option("--reason", help="Why (audited).")] = "",
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    fields: dict[str, Any] = {
        "observation_id": observation_id,
        "action": action.strip().lower().replace("-", "_"),
        "text": text,
        "bbox": _mask(bbox, "--bbox") if bbox is not None else None,
        "reason": reason,
    }
    body = _model(ManualCorrectionCreate, {k: v for k, v in fields.items() if v is not None})
    key = str(uuid.uuid4())
    st.emit(st.call(lambda c: c.correct_visual_observation(case_id, body, idempotency_key=key)), human=_human_timeline)


@visual_app.command("overlays", help="Render overlays of frames with masks, optionally comparing two frames.")
def visual_overlays(
    ctx: typer.Context,
    case_id: CaseArg,
    frame: Annotated[list[str] | None, typer.Option("--frame", help="Frame id (repeatable; default all).")] = None,
    mask: Annotated[
        list[str] | None, typer.Option("--mask", help="Masked region x0,y0,x1,y1 normalized to 0..1 (repeatable).")
    ] = None,
    expected_frame: Annotated[str | None, typer.Option("--expected-frame", help="Compare: reference frame.")] = None,
    actual_frame: Annotated[str | None, typer.Option("--actual-frame", help="Compare: actual frame.")] = None,
    threshold: Annotated[int, typer.Option("--threshold", min=0, max=255, help="Per-channel tolerance.")] = 0,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    masks = [_mask(m) for m in mask or []]
    compare = None
    if (expected_frame is None) != (actual_frame is None):
        fail("pass both --expected-frame and --actual-frame to compare", exit_code=ExitCode.INFRA_OR_CONFIG)
    if expected_frame is not None and actual_frame is not None:
        compare = _model(
            VisualCompareRequest,
            {
                "expected_frame_id": expected_frame,
                "actual_frame_id": actual_frame,
                "masks": masks,
                "threshold": threshold,
            },
        )
    body = _model(OverlayRequest, {"frame_ids": list(frame or []), "masks": masks, "compare": compare})
    result = st.call(lambda c: c.create_visual_overlays(case_id, body, idempotency_key=str(uuid.uuid4())))

    def human(value: Any) -> None:
        typer.echo(f"case {value.case_id}: {len(value.overlays)} overlays, {len(value.differences)} differences")
        for overlay in value.overlays:
            data = overlay.model_dump(mode="json")
            typer.echo(f"  overlay {data.get('frame_id', '-')}: artifact {data.get('artifact_id', '-')}")
        for note in value.notes:
            typer.echo(f"note: {note}")

    st.emit(result, human=human)


def _model(model: type[Any], data: dict[str, Any]) -> Any:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e.get('loc', ())) or 'value'}: {e.get('msg', 'invalid')}"
            for e in exc.errors(include_input=False, include_url=False)[:3]
        )
        fail(f"invalid input: {problems}", exit_code=ExitCode.INFRA_OR_CONFIG)


# ------------------------------------------------------------------------------------------- conflicts
@conflict_app.command("list", help="List the evidence conflicts of a case (blocking ones withhold planning).")
def conflict_list(
    ctx: typer.Context,
    case_id: CaseArg,
    unresolved: Annotated[bool, typer.Option("--unresolved", help="Only conflicts nobody resolved yet.")] = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    conflicts = st.call(lambda c: c.list_conflicts(case_id, unresolved_only=unresolved))

    def human(value: Any) -> None:
        rows = [
            {
                "id": item.id,
                "subject": item.subject,
                "kind": item.kind,
                "severity": item.severity,
                "blocking": item.blocking,
                "resolved": item.resolved,
                "summary": item.summary,
            }
            for item in value["items"]
        ]
        print_table(rows, ["id", "subject", "kind", "severity", "blocking", "resolved", "summary"])

    st.emit({"case_id": case_id, "items": conflicts}, human=human)


@conflict_app.command(
    "resolve", help="Record which evidence to trust for a conflict (a human decision; it never sets a verdict)."
)
def conflict_resolve(
    ctx: typer.Context,
    case_id: CaseArg,
    conflict_id: Annotated[str, typer.Argument(help="Conflict id (see `bugclone conflict list`).")],
    trust: Annotated[str, typer.Option("--trust", help="visual | machine | reported | both")],
    note: Annotated[str, typer.Option("--note", help="Why (stored with the case evidence).")] = "",
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    body = _model(
        ConflictResolutionCreate,
        {"trusted": trust.strip().lower(), "note": note, "idempotency_key": str(uuid.uuid4())},
    )
    result = st.call(lambda c: c.resolve_conflict(case_id, conflict_id, body))
    st.emit(
        result,
        human=lambda v: typer.echo(f"conflict {v.conflict_id} resolved: trust {v.trusted} (observation {v.id})"),
    )


def register(app: typer.Typer) -> None:
    app.add_typer(case_app, name="case")
    app.add_typer(visual_app, name="visual")
    app.add_typer(conflict_app, name="conflict")
    app.add_typer(plan_app, name="plan")
    app.add_typer(approval_app, name="approval")
    app.add_typer(approval_app, name="approvals", hidden=True)
