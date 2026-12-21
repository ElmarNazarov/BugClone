# SPDX-License-Identifier: Apache-2.0
"""Fix proposals (FP-17): review-only diffs, never applied; a draft pull request only after a human approval.

Exit codes of `fix wait` and `fix create --wait`: 0 = PROPOSED or REJECTED (decided), 12 = NEEDS_INPUT,
13 = FAILED (the generator could not produce a proposal), 15 = timed out (the proposal keeps going).
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

import typer

from bugclone_cli.core import AllOpt, CursorOpt, JsonFlag, LimitOpt, sub_app
from bugclone_cli.helpers import collect_page
from bugclone_cli.state import CliState, finish, get_state, page_table
from bugclone_domain.enums import ExitCode
from bugclone_sdk import BugCloneClient, FixProposalRecord

fix_app = sub_app("Fix proposals: review-only diffs; draft pull requests need a human approval.")

ProposalArg = Annotated[str, typer.Argument(help="Fix proposal id.")]
TimeoutOpt = Annotated[float, typer.Option("--timeout", min=1, help="Seconds to wait (exit 15 when exceeded).")]
PollOpt = Annotated[float, typer.Option("--poll", min=0.2, help="Polling interval (seconds).")]

_EXIT_BY_STATUS = {
    "PROPOSED": ExitCode.OK,
    "REJECTED": ExitCode.OK,
    "NEEDS_INPUT": ExitCode.DIFFERENT_OR_UNKNOWN,
    "FAILED": ExitCode.INFRA_OR_CONFIG,
}


def proposal_exit_code(proposal: FixProposalRecord) -> ExitCode:
    """Exit code for a proposal the caller waited for (unknown future states are inconclusive)."""
    if not proposal.is_final:
        return ExitCode.TIMEOUT_OR_CANCELLED
    return _EXIT_BY_STATUS.get(proposal.status, ExitCode.DIFFERENT_OR_UNKNOWN)


def _human(value: Any) -> None:
    typer.echo(f"fix proposal {value.id} {value.status}: case {value.case_id} run {value.run_id}")
    if value.diff_artifact_id:
        typer.echo(f"diff artifact {value.diff_artifact_id} (review only; download with `bugclone artifact download`)")
    if value.files_artifact_id:
        typer.echo(f"files artifact {value.files_artifact_id}")
    if value.rationale:
        typer.echo(f"rationale: {value.rationale}")
    if value.status == "PENDING":
        typer.echo(f"generation queued: bugclone fix wait {value.id}")


def create_proposal(
    st: CliState,
    case_id: str,
    run_id: str,
    max_context_files: int | None,
    *,
    wait: bool,
    timeout: float,
    poll: float,
) -> None:
    key = str(uuid.uuid4())

    async def run(c: BugCloneClient) -> FixProposalRecord:
        proposal = await c.create_fix_proposal(
            case_id, run_id, max_context_files=max_context_files, idempotency_key=key
        )
        st.progress(f"fix proposal {proposal.id} {proposal.status}")
        if wait and not proposal.is_final:
            return await c.wait_for_fix_proposal(proposal.id, timeout=timeout, poll_interval=poll)
        return proposal

    proposal = st.call(run)
    st.emit(proposal, human=_human)
    if wait:
        finish(proposal_exit_code(proposal))


@fix_app.command("create", help="Queue a review-only fix proposal for a completed run of the case.")
def fix_create(
    ctx: typer.Context,
    case_id: Annotated[str, typer.Argument(help="Case id.")],
    run: Annotated[str, typer.Option("--run", help="Completed run of the case.")],
    max_context_files: Annotated[int | None, typer.Option("--max-context-files", min=1, max=50)] = None,
    wait: Annotated[bool, typer.Option("--wait", help="Wait until the proposal is generated.")] = False,
    timeout: TimeoutOpt = 1800.0,
    poll: PollOpt = 2.0,
    json_: JsonFlag = False,
) -> None:
    create_proposal(get_state(ctx, json_), case_id, run, max_context_files, wait=wait, timeout=timeout, poll=poll)


@fix_app.command("list", help="List fix proposals of a case.")
def fix_list(
    ctx: typer.Context,
    case_id: Annotated[str, typer.Argument(help="Case id.")],
    status: Annotated[
        str | None, typer.Option("--status", help="PENDING | PROPOSED | NEEDS_INPUT | REJECTED | FAILED")
    ] = None,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    wanted = status.strip().upper().replace("-", "_") if status else None
    page = st.call(
        lambda c: collect_page(c.list_fix_proposals, case_id, status=wanted, all_items=all_, limit=limit, cursor=cursor)
    )
    st.emit(page, human=page_table(["id", "status", "run_id", "diff_artifact_id", "created_at"]))


@fix_app.command("show", help="Show a fix proposal (status, diff and files artifacts, rationale).")
def fix_show(ctx: typer.Context, proposal_id: ProposalArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_fix_proposal(proposal_id)), human=_human)


@fix_app.command("wait", help="Wait until a fix proposal is generated (exit 0 proposed, 12 needs input, 13 failed).")
def fix_wait(
    ctx: typer.Context,
    proposal_id: ProposalArg,
    timeout: TimeoutOpt = 1800.0,
    poll: PollOpt = 2.0,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    proposal = st.call(lambda c: c.wait_for_fix_proposal(proposal_id, timeout=timeout, poll_interval=poll))
    st.emit(proposal, human=_human)
    finish(proposal_exit_code(proposal))


@fix_app.command("reject", help="Reject a fix proposal (it can no longer become a pull request).")
def fix_reject(ctx: typer.Context, proposal_id: ProposalArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.reject_fix_proposal(proposal_id)), human=_human)


@fix_app.command("pull-request", help="Request a draft pull request for a proposal (needs a human approval).")
def fix_pull_request(
    ctx: typer.Context,
    proposal_id: ProposalArg,
    repo: Annotated[str, typer.Option("--repo", help="GitHub owner/name (configured in the project integration).")],
    head_branch: Annotated[str, typer.Option("--head", help="New branch for the proposal, e.g. bugclone/fix-1.")],
    base: Annotated[str, typer.Option("--base", help="Base branch.")] = "main",
    title: Annotated[str | None, typer.Option("--title")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    key = str(uuid.uuid4())
    approval = st.call(
        lambda c: c.request_fix_pull_request(
            proposal_id, repo=repo, base=base, head_branch=head_branch, title=title, idempotency_key=key
        )
    )
    st.progress(f"nothing is pushed until a human approves: bugclone approval review {approval.id}")
    st.emit(approval)


def register(app: typer.Typer) -> None:
    app.add_typer(fix_app, name="fix")
    app.add_typer(fix_app, name="fix-proposal", hidden=True)
