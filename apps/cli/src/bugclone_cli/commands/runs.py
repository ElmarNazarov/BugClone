# SPDX-License-Identifier: Apache-2.0
"""Runs: start/watch/wait, events, cancel, retry, datasets, reports and capsule export."""

from __future__ import annotations

import contextlib
import enum
import uuid
from pathlib import Path
from typing import Annotated, Any

import anyio
import typer

from bugclone_cli.core import AllOpt, CursorOpt, ExpectOpt, JsonFlag, LimitOpt, sub_app
from bugclone_cli.exit_codes import Expect, outcome_name, run_outcome
from bugclone_cli.helpers import collect_page, parse_data_mode, parse_enum, parse_run_profile, resolve_project
from bugclone_cli.state import CliState, fail, finish, get_state, page_table, render_human
from bugclone_domain.enums import (
    ApprovalStatus,
    CapsuleVariant,
    CapsuleVerificationState,
    ErrorCode,
    ExitCode,
    ExportGate,
    RunEventType,
    RunKind,
    RunStatus,
)
from bugclone_domain.models.api import ApprovalOut, CapsuleOut, ReportOut, RunEventOut, RunOut
from bugclone_sdk import BugCloneClient
from bugclone_sdk.errors import ApprovalInvalid, Conflict, PolicyDenied

run_app = sub_app("Runs (`bugclone run <case-id>` starts one).", default="start")

RunArg = Annotated[str, typer.Argument(help="Run id.")]
TimeoutOpt = Annotated[float, typer.Option("--timeout", min=1, help="Seconds to wait before giving up (exit 15).")]


class ReportFormat(enum.StrEnum):
    TEXT = "text"
    JSON = "json"
    MARKDOWN = "markdown"


# ------------------------------------------------------------------------------------------- rendering
def format_event(event: RunEventOut) -> str:
    parts = [f"[{event.seq}]", event.event_type.value]
    if event.stage:
        parts.append(str(event.stage))
    if event.state:
        parts.append(str(event.state))
    message = event.payload.get("message") if isinstance(event.payload, dict) else None
    if message:
        parts.append(f"- {message}")
    approval = event.payload.get("approval_id") if isinstance(event.payload, dict) else None
    if event.event_type == RunEventType.APPROVAL_REQUIRED and approval:
        parts.append(f"(review: bugclone approval review {approval})")
    return " ".join(parts)


def _run_summary(run: RunOut) -> str:
    bits = [f"run {run.id}", run.kind.value, run.status.value]
    if run.verdict:
        bits.append(f"verdict={run.verdict.value}")
    if run.kind == RunKind.VERIFY_FIX:
        bits.append(f"fix={run.fix_verdict.value}")
    if run.progress and run.progress.stage:
        done = f" {run.progress.done}/{run.progress.total}" if run.progress.total else ""
        bits.append(f"stage={run.progress.stage}{done}")
    if run.waiting_reason:
        bits.append(f"waiting: {run.waiting_reason}")
    return " ".join(bits)


def _human_run(run: Any) -> None:
    typer.echo(_run_summary(run))
    if run.pending_approval_id:
        typer.echo(f"pending approval: bugclone approval review {run.pending_approval_id}")
    data = run.model_dump(mode="json")
    render_human({k: data[k] for k in ("budget", "started_at", "finished_at", "capsule_id") if data.get(k)})


def emit_outcome(st: CliState, run: RunOut, expect: Expect | None) -> None:
    code = run_outcome(run, expect)
    result = {
        "run": run,
        "outcome": outcome_name(run_outcome(run, None)),
        "expect": expect.value if expect else None,
        "exit_code": int(code),
    }

    def human(_: Any) -> None:
        typer.echo(_run_summary(run))
        typer.echo(f"outcome: {result['outcome']} (exit {int(code)})")

    st.emit(result, human=human)
    finish(code)


def show_run(st: CliState, run_id: str) -> None:
    st.emit(st.call(lambda c: c.get_run(run_id)), human=_human_run)


async def _follow(st: CliState, c: BugCloneClient, run_id: str, limit_s: float | None) -> RunOut:
    with anyio.fail_after(limit_s) if limit_s else contextlib.nullcontext():
        async for event in c.events(run_id, from_sequence=0):
            st.progress(format_event(event))
        return await c.get_run(run_id)


async def _wait(st: CliState, c: BugCloneClient, run_id: str, limit_s: float | None) -> RunOut:
    seen: dict[str, Any] = {}

    def hook(run: RunOut) -> bool:
        key = (run.status, run.progress.stage if run.progress else None, run.pending_approval_id)
        if seen.get("last") != key:
            seen["last"] = key
            st.progress(_run_summary(run))
            if run.pending_approval_id:
                st.progress(f"waiting for a human: bugclone approval review {run.pending_approval_id}")
        return False

    return await c.wait_for_run(run_id, timeout=limit_s, stop_on=hook)


# ------------------------------------------------------------------------------------------- run group
@run_app.command("start", help="Start a reproduction run for a case.")
def run_start(
    ctx: typer.Context,
    case_id: Annotated[str, typer.Argument(help="Case id.")],
    data_mode: Annotated[
        str | None, typer.Option("--data-mode", help="synthetic-only | approved-reference-reduction")
    ] = None,
    profile: Annotated[str | None, typer.Option("--profile")] = None,
    plan: Annotated[str | None, typer.Option("--plan", help="Approved plan id.")] = None,
    kind: Annotated[str | None, typer.Option("--kind", help="reproduce (default) | experiment | ...")] = None,
    reference_dataset: Annotated[str | None, typer.Option("--reference-dataset", help="Approved artifact id.")] = None,
    reason: Annotated[str | None, typer.Option("--reason")] = None,
    idempotency_key: Annotated[
        str | None, typer.Option("--idempotency-key", help="Reuse to make retries safe.")
    ] = None,
    watch: Annotated[bool, typer.Option("--watch", help="Stream events (stderr) until the run ends.")] = False,
    wait: Annotated[bool, typer.Option("--wait", help="Poll until the run ends.")] = False,
    timeout: TimeoutOpt = 3600.0,
    expect: ExpectOpt = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    run_kind = parse_enum(RunKind, kind, "run kind")
    mode = parse_data_mode(data_mode)
    run_profile = parse_run_profile(profile)

    async def run(c: BugCloneClient) -> RunOut:
        started = await c.start_run(
            case_id,
            kind=run_kind,
            data_mode=mode,
            plan_id=plan,
            profile=run_profile,
            reference_dataset_artifact_id=reference_dataset,
            reason=reason,
            idempotency_key=idempotency_key,
        )
        st.progress(f"run {started.id} {started.status.value}")
        if watch:
            return await _follow(st, c, started.id, timeout)
        if wait:
            return await _wait(st, c, started.id, timeout)
        return started

    result = st.call(run)
    if watch or wait:
        emit_outcome(st, result, expect)
    else:
        st.emit(result, human=_human_run)


@run_app.command("show", help="Show a run (same as `bugclone status <run-id>`).")
def run_show(ctx: typer.Context, run_id: RunArg, json_: JsonFlag = False) -> None:
    show_run(get_state(ctx, json_), run_id)


@run_app.command("list", help="List runs of a case (--case) or of a project (--project, with filters).")
def run_list(
    ctx: typer.Context,
    case: Annotated[str | None, typer.Option("--case", help="Case id.")] = None,
    project: Annotated[str | None, typer.Option("--project", "-p", help="Project id, slug or name.")] = None,
    status: Annotated[str | None, typer.Option("--status", help="Run status, e.g. COMPLETED (with --project).")] = None,
    kind: Annotated[str | None, typer.Option("--kind", help="Run kind, e.g. reproduce (with --project).")] = None,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    if (case is None) == (project is None):
        fail("pass exactly one of --case or --project", exit_code=ExitCode.INFRA_OR_CONFIG)
    run_status = parse_enum(RunStatus, status, "run status")
    run_kind = parse_enum(RunKind, kind, "run kind")
    if case is not None and (run_status is not None or run_kind is not None):
        fail("--status and --kind are only supported with --project", exit_code=ExitCode.INFRA_OR_CONFIG)

    async def fetch(c: BugCloneClient) -> Any:
        if case is not None:
            return await collect_page(c.list_runs, case, all_items=all_, limit=limit, cursor=cursor)
        pid = (await resolve_project(c, project or "")).id
        return await collect_page(
            c.list_project_runs, pid, status=run_status, kind=run_kind, all_items=all_, limit=limit, cursor=cursor
        )

    st.emit(st.call(fetch), human=page_table(["id", "case_id", "kind", "status", "verdict", "created_at"]))


@run_app.command("wait", help="Wait for a run to finish and exit with its outcome code.")
def run_wait(
    ctx: typer.Context, run_id: RunArg, timeout: TimeoutOpt = 3600.0, expect: ExpectOpt = None, json_: JsonFlag = False
) -> None:
    st = get_state(ctx, json_)
    emit_outcome(st, st.call(lambda c: _wait(st, c, run_id, timeout)), expect)


def events(
    ctx: typer.Context,
    run_id: RunArg,
    follow: Annotated[bool, typer.Option("--follow", "-f", help="Stream new events (SSE) until the run ends.")] = False,
    after: Annotated[int, typer.Option("--after", min=0, help="Only events with a higher sequence number.")] = 0,
    limit: Annotated[int | None, typer.Option("--limit", min=1, max=1000, help="Page size (1-1000).")] = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    if follow:

        async def stream(c: BugCloneClient) -> None:
            async for event in c.stream_events(run_id, after=after):
                st.emit_line(event, format_event(event))

        st.call(stream)
        return
    page = st.call(
        lambda c: collect_page(
            c.list_run_events, run_id, after=after, all_items=all_, limit=limit, cursor=cursor, page_size=1000
        )
    )
    if st.json:
        st.emit(page)
    else:
        for event in page.items:
            typer.echo(format_event(event))
        if page.next_cursor:
            typer.echo(f"(more: --cursor {page.next_cursor})", err=True)


def cancel(ctx: typer.Context, run_id: RunArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    run = st.call(lambda c: c.cancel_run(run_id))
    st.progress("cancellation requested; the run stops asynchronously")
    st.emit(run, human=_human_run)


@run_app.command("retry", help="Retry a failed or cancelled run.")
def run_retry(
    ctx: typer.Context,
    run_id: RunArg,
    reason: Annotated[str, typer.Option("--reason", help="Why the retry is needed (audited).")],
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.retry_run(run_id, reason)), human=_human_run)


@run_app.command("resume", help="Resume a run that waits for input (WAITING_INPUT) once the input was supplied.")
def run_resume(
    ctx: typer.Context,
    run_id: RunArg,
    reason: Annotated[
        str, typer.Option("--reason", help="What was supplied (audited, sanitized; at most 500 chars).")
    ] = "",
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    if len(reason) > 500:
        fail("--reason is limited to 500 characters", exit_code=ExitCode.INFRA_OR_CONFIG)
    run = st.call(lambda c: c.resume_run(run_id, reason, idempotency_key=str(uuid.uuid4())))
    st.progress("resume requested; the worker continues the run asynchronously")
    st.emit(run, human=_human_run)


@run_app.command("datasets", help="Synthetic dataset metrics of a run (never raw values).")
def run_datasets(ctx: typer.Context, run_id: RunArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_run_datasets(run_id)))


@run_app.command("oracle-results", help="Oracle results of a run.")
def run_oracle_results(
    ctx: typer.Context,
    run_id: RunArg,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    page = st.call(lambda c: collect_page(c.list_oracle_results, run_id, all_items=all_, limit=limit, cursor=cursor))
    st.emit(page, human=page_table(["run_index", "outcome", "is_negative_control", "duration_ms"]))


def render_markdown(report: ReportOut) -> str:
    v = report.verification
    lines = [
        f"# BugClone report for run {report.run_id}",
        "",
        f"- Case: `{report.case_id}`",
        f"- Kind: {report.kind.value}; status: {report.status.value}",
        f"- Verdict: **{report.verdict.value if report.verdict else 'n/a'}**",
        f"- Root cause: {report.root_cause.value}; fix: {report.fix_verdict.value}",
        f"- Verification: {v.matched_replays}/{v.total_replays} matched replays; negative control {v.negative_control}",
        f"- Export gate: {report.export_gate.value}",
        "",
        "## Summary",
        "",
        report.summary,
    ]
    if report.observations:
        lines += ["", "## Observations", ""] + [f"- {o.text_sanitized}" for o in report.observations]
    if report.hypotheses:
        lines += ["", "## Hypotheses", ""] + [f"- {h.statement}" for h in report.hypotheses]
    if report.limitations:
        lines += ["", "## Limitations", ""] + [f"- {item}" for item in report.limitations]
    return "\n".join(lines) + "\n"


def report(
    ctx: typer.Context,
    run_id: RunArg,
    fmt: Annotated[ReportFormat, typer.Option("--format", help="text | json | markdown")] = ReportFormat.TEXT,
    output: Annotated[Path | None, typer.Option("--output", "-o", help="Write to a file instead of stdout.")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_ or fmt is ReportFormat.JSON)
    result = st.call(lambda c: c.get_report(run_id))
    if output is not None:
        import json as _json

        text = (
            _json.dumps(result.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"
            if fmt is ReportFormat.JSON or st.json
            else render_markdown(result)
        )
        output.write_text(text, encoding="utf-8", newline="\n")
        st.progress(f"report written to {output}")
        return
    if fmt is ReportFormat.MARKDOWN and not st.json:
        typer.echo(render_markdown(result), nl=False)
        return
    st.emit(result)


# ------------------------------------------------------------------------------------------- export
def export(
    ctx: typer.Context,
    run_id: RunArg,
    output: Annotated[Path, typer.Option("--output", "-o", help="Destination .bcz file.")],
    variant: Annotated[str | None, typer.Option("--variant", help="source-reference | source-included")] = None,
    include_source: Annotated[bool | None, typer.Option("--include-source/--no-include-source")] = None,
    wait_approval: Annotated[
        bool, typer.Option("--wait-approval", help="Keep waiting while a human reviews the export approval.")
    ] = False,
    overwrite: Annotated[bool, typer.Option("--overwrite")] = False,
    timeout: TimeoutOpt = 1800.0,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    capsule_variant = parse_enum(CapsuleVariant, variant, "capsule variant")
    if output.exists() and not overwrite:
        fail(f"{output} exists; pass --overwrite to replace it", exit_code=ExitCode.INFRA_OR_CONFIG)

    async def run(c: BugCloneClient) -> tuple[CapsuleOut, ApprovalOut | None, Path | None]:
        capsule = await c.request_capsule(run_id, variant=capsule_variant, include_source=include_source)
        st.progress(f"capsule {capsule.id} requested ({capsule.verification_state.value})")
        with anyio.fail_after(timeout):
            # The capsule settles when it is built (artifact + export approval) or blocked.
            while not (capsule.artifact_id or capsule.pending_approval_id or _export_blocked(capsule)):
                await anyio.sleep(_EXPORT_POLL_SECONDS)
                capsule = await c.get_capsule(capsule.id)
            if _export_blocked(capsule):
                return capsule, None, None
            if not capsule.pending_approval_id:
                # Already decided (contracts 0.11 clear the id) or built without an export approval: the API
                # decides on the download link and download_capsule reports the precise reason.
                return capsule, None, await c.download_capsule(capsule.id, output, overwrite=overwrite)
            # PENDING waits for a human; the decision is read from the approval itself.
            approval = await c.get_approval(capsule.pending_approval_id)
            announced = False
            while approval.status == ApprovalStatus.PENDING:
                if not wait_approval:
                    return capsule, approval, None
                if not announced:
                    st.progress(f"waiting for a human: bugclone approval review {approval.id}")
                    announced = True
                await anyio.sleep(_EXPORT_POLL_SECONDS)
                approval = await c.get_approval(approval.id)
            _refuse_undownloadable(approval, capsule)
            if not capsule.artifact_id:
                capsule = await c.get_capsule(capsule.id)
            if not capsule.artifact_id:
                raise Conflict("capsule is not built yet", status_code=409, details={"capsule_id": capsule.id})
            # The approval is APPROVED: the download link consumes it (the API re-checks the decision).
            path = await c.download_artifact_to(capsule.artifact_id, output, overwrite=overwrite)
        return capsule, approval, path

    capsule, approval, path = st.call(run)
    if path is None:
        if approval is not None:
            st.progress(f"export needs approval: bugclone approval review {approval.id}")
            st.progress(
                f"after the approval, download this capsule with: bugclone capsule download {capsule.id} "
                f"--output {output} (running export again requests a new capsule and a new approval; "
                "--wait-approval waits for the decision instead)"
            )
        else:
            st.progress(
                f"export blocked: verification {capsule.verification_state.value}, gate {capsule.export_gate.value}"
            )
        st.emit({"capsule": capsule, "approval": approval, "path": None, "exported": False})
        finish(ExitCode.DENIED)
        return
    from bugclone_capsule import verify_capsule

    report_ = verify_capsule(path, expected_manifest_hash=capsule.manifest_hash)
    if not report_.valid:
        path.unlink(missing_ok=True)
        codes = sorted({i.code for i in report_.errors})
        fail(
            f"downloaded capsule failed verification ({', '.join(codes)}); file removed",
            exit_code=ExitCode.DENIED,
            code="INTEGRITY_ERROR",
        )
    st.emit(
        {"capsule": capsule, "path": str(path), "exported": True, "verification": report_.summary()},
        human=lambda v: typer.echo(f"capsule {capsule.id} written to {path} (sha256 {report_.archive_sha256})"),
    )


#: Seconds between polls while an export waits for its capsule build or a human decision.
_EXPORT_POLL_SECONDS = 2.0


def _export_blocked(capsule: CapsuleOut) -> bool:
    return bool(
        capsule.revoked
        or capsule.verification_state == CapsuleVerificationState.BLOCKED
        or capsule.export_gate == ExportGate.BLOCKED
    )


def register(app: typer.Typer) -> None:
    run_app.command("events", help="Show (or --follow) run events.")(events)
    run_app.command("cancel", help="Request cancellation of a run.")(cancel)
    run_app.command("report", help="Show the reproduction report.")(report)
    app.add_typer(run_app, name="run")
    app.command("events", help="Show (or --follow) run events.")(events)
    app.command("cancel", help="Request cancellation of a run.")(cancel)
    app.command("report", help="Show the reproduction report of a run.")(report)
    app.command("export", help="Export a run's Bug Capsule (.bcz); export may need human approval.")(export)


def _refuse_undownloadable(approval: ApprovalOut, capsule: CapsuleOut) -> None:
    """Raise the typed SDK error for a decided export approval that does not allow a download."""
    details = {"approval_id": approval.id, "capsule_id": capsule.id, "approval_status": approval.status.value}
    if approval.status == ApprovalStatus.APPROVED:
        return
    if approval.status == ApprovalStatus.REJECTED:
        raise PolicyDenied("the capsule export approval was rejected", status_code=403, details=details)
    if approval.status == ApprovalStatus.EXPIRED:
        raise ApprovalInvalid(
            "the capsule export approval expired; request a new export",
            status_code=403,
            code=ErrorCode.APPROVAL_EXPIRED,
            details=details,
        )
    if approval.status == ApprovalStatus.SUPERSEDED:
        raise ApprovalInvalid(
            "the capsule export approval was superseded; request a new export",
            status_code=403,
            code=ErrorCode.APPROVAL_SCOPE_MISMATCH,
            details=details,
        )
    raise Conflict(
        "the single-use capsule export approval was already used; request a new export",
        status_code=409,
        details=details,
    )
