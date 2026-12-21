# SPDX-License-Identifier: Apache-2.0
"""Adapters, experiments, integrations, workers, audit and GitHub."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import typer
from pydantic import ValidationError

from bugclone_cli.core import AllOpt, CursorOpt, JsonFlag, LimitOpt, sub_app
from bugclone_cli.exit_codes import status_exit_code
from bugclone_cli.helpers import collect_page, load_model, parse_enum, resolve_project
from bugclone_cli.state import fail, finish, get_state, page_table, print_table
from bugclone_domain.enums import ExitCode, RunStatus
from bugclone_domain.models.api import (
    AdapterValidateRequest,
    AuditExportCreate,
    ExperimentCreate,
    ExperimentOut,
    GithubIssueImport,
    GithubIssuePublish,
    IntegrationConfig,
)
from bugclone_domain.models.faults import FaultProfile
from bugclone_domain.models.platform import AdapterManifest
from bugclone_sdk import (
    AdapterValidationOut,
    BugCloneClient,
    ChatMessageTarget,
    CheckRunTarget,
    IntegrationPublishRequest,
    IssueCommentTarget,
)

adapters_app = sub_app("Adapters (versioned AdapterProtocol v1).")
experiment_app = sub_app("Experiments: flaky repeats, fault injection, cross-browser.")
integrations_app = sub_app("Project integrations (secrets only as references).")
workers_app = sub_app("Worker pools and health (operators).")
audit_app = sub_app("Audit log and exports.")
github_app = sub_app("GitHub issues (publishing always needs approval).")

TimeoutOpt = Annotated[float, typer.Option("--timeout", min=1, help="Seconds to wait (exit 15 when exceeded).")]
PollOpt = Annotated[float, typer.Option("--poll", min=0.2, help="Polling interval (seconds).")]

ExperimentKind = Literal[
    "flaky_repeat", "fault_injection", "cross_browser", "event_order", "differential", "version_variant"
]
Browser = Literal["chromium", "firefox", "webkit"]


# ------------------------------------------------------------------------------------------- adapters
@adapters_app.command("list", help="List known adapters and their support level.")
def adapters_list(ctx: typer.Context, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    items = st.call(lambda c: c.list_adapters())

    def human(value: Any) -> None:
        rows = [
            {
                "kind": a.manifest.kind,
                "name": a.manifest.name,
                "version": a.manifest.version,
                "level": a.level,
                "installed": a.installed,
            }
            for a in value["items"]
        ]
        print_table(rows, ["kind", "name", "version", "level", "installed"])

    st.emit({"items": items}, human=human)


@adapters_app.command("validate", help="Validate an adapter manifest (YAML/JSON) and its trust without installing it.")
def adapters_validate(
    ctx: typer.Context,
    manifest: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    project: Annotated[
        str | None,
        typer.Option("--project", "-p", help="Project that would use it (owner); required unless you are an operator."),
    ] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    body = AdapterValidateRequest(manifest=load_model(AdapterManifest, manifest))

    async def run(c: BugCloneClient) -> AdapterValidationOut:
        pid = (await resolve_project(c, project)).id if project else None
        return await c.validate_adapter(body, project_id=pid)

    result = st.call(run)

    def human(value: Any) -> None:
        typer.echo(f"adapter {value.manifest.kind}/{value.manifest.name} {value.manifest.version}: {value.level.value}")
        if value.trust_verdict:
            typer.echo(f"trust: {value.trust_verdict}" + (f" ({value.trust_reason})" if value.trust_reason else ""))
        for problem in value.problems:
            typer.echo(f"problem: {problem}")

    if result.approval_id:
        st.progress(f"installation needs a human approval: bugclone approval review {result.approval_id}")
    st.emit(result, human=human)
    if result.approval_id:
        finish(ExitCode.DENIED)
    finish(ExitCode.OK if result.level.value in ("supported", "experimental") else ExitCode.INFRA_OR_CONFIG)


# ------------------------------------------------------------------------------------------- experiments
@experiment_app.command("run", help="Start an experiment for a case.")
def experiment_run(
    ctx: typer.Context,
    case_id: str,
    kind: Annotated[
        str,
        typer.Option(
            "--kind",
            help="flaky-repeat | fault-injection | cross-browser | event-order | differential | version-variant",
        ),
    ],
    attempts: Annotated[int | None, typer.Option("--attempts", min=1)] = None,
    seed: Annotated[list[int] | None, typer.Option("--seed", help="Seed (repeatable).")] = None,
    browser: Annotated[
        list[str] | None, typer.Option("--browser", help="chromium | firefox | webkit (repeatable).")
    ] = None,
    fault: Annotated[
        Path | None,
        typer.Option(
            "--fault",
            exists=True,
            dir_okay=False,
            help="Typed FaultProfile (YAML/JSON): target service, scenarios, seed (fault-injection).",
        ),
    ] = None,
    fault_profile: Annotated[
        Path | None,
        typer.Option("--fault-profile", exists=True, dir_okay=False, help="Legacy free-form fault profile (JSON)."),
    ] = None,
    variant: Annotated[
        list[str] | None,
        typer.Option("--variant", help="version-variant arm <service>=<pinned image> (repeatable, at most 8)."),
    ] = None,
    baseline_ref: Annotated[
        str | None,
        typer.Option("--baseline-ref", help="Pinned baseline: source:<id> | commit:<sha> | snapshot:sha256:<hex>."),
    ] = None,
    variant_ref: Annotated[
        str | None, typer.Option("--variant-ref", help="Pinned revision a differential experiment compares.")
    ] = None,
    wait: Annotated[
        bool, typer.Option("--wait", help="Wait for the experiment and exit with its status code.")
    ] = False,
    timeout: TimeoutOpt = 3600.0,
    poll: PollOpt = 2.0,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    normalized = kind.strip().lower().replace("-", "_")
    fields: dict[str, Any] = {"kind": cast(ExperimentKind, normalized), "idempotency_key": str(uuid.uuid4())}
    if attempts:
        fields["attempts"] = attempts
    if seed:
        fields["seeds"] = list(seed)
    if browser:
        fields["browsers"] = [cast(Browser, b.strip().lower()) for b in browser]
    if fault is not None:
        fields["fault"] = load_model(FaultProfile, fault)
    if fault_profile is not None:
        try:
            fields["fault_profile"] = json.loads(fault_profile.read_text(encoding="utf-8"))
        except ValueError:
            fail(f"{fault_profile} is not valid JSON", exit_code=ExitCode.INFRA_OR_CONFIG)
    if variant:
        fields["variants"] = [v.strip() for v in variant]
    if baseline_ref:
        fields["baseline_ref"] = baseline_ref.strip()
    if variant_ref:
        fields["variant_ref"] = variant_ref.strip()
    try:
        body = ExperimentCreate.model_validate(fields)
    except ValidationError as exc:
        fail(f"invalid experiment: {_summary(exc)}", exit_code=ExitCode.INFRA_OR_CONFIG)

    async def run(c: BugCloneClient) -> ExperimentOut:
        experiment = await c.create_experiment(case_id, body)
        st.progress(f"experiment {experiment.id} {experiment.status.value}")
        if wait:
            return await c.wait_for_experiment(experiment.id, timeout=timeout, poll_interval=poll)
        return experiment

    experiment = st.call(run)
    st.emit(experiment, human=_human_experiment)
    if wait:
        finish(status_exit_code(experiment.status))


def _human_experiment(value: Any) -> None:
    typer.echo(f"experiment {value.id} {value.status.value} (case {value.case_id})")
    result = value.result
    if result is None:
        return
    typer.echo(
        f"{result.kind}: strict verdict {result.strict_verdict}, matched {result.match_count}/{result.sample_count}"
    )
    if result.confidence_interval is not None:
        low, high = result.confidence_interval
        typer.echo(f"confidence interval {low:.3f}..{high:.3f} (statistics, not a verdict)")
    for reason in result.blocked_reasons:
        typer.echo(f"blocked: {reason}")


@experiment_app.command("list", help="List experiments of a case.")
def experiment_list(
    ctx: typer.Context,
    case_id: str,
    status: Annotated[str | None, typer.Option("--status", help="Run status, e.g. COMPLETED.")] = None,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    wanted = parse_enum(RunStatus, status, "experiment status")
    page = st.call(
        lambda c: collect_page(c.list_experiments, case_id, status=wanted, all_items=all_, limit=limit, cursor=cursor)
    )
    st.emit(page, human=page_table(["id", "status", "created_at"]))


@experiment_app.command("status", help="Show an experiment and its result.")
def experiment_status(ctx: typer.Context, experiment_id: str, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_experiment(experiment_id)), human=_human_experiment)


@experiment_app.command("wait", help="Wait for an experiment to finish (exit 0 completed, 13 failed, 15 cancelled).")
def experiment_wait(
    ctx: typer.Context, experiment_id: str, timeout: TimeoutOpt = 3600.0, poll: PollOpt = 2.0, json_: JsonFlag = False
) -> None:
    st = get_state(ctx, json_)
    experiment = st.call(lambda c: c.wait_for_experiment(experiment_id, timeout=timeout, poll_interval=poll))
    st.emit(experiment, human=_human_experiment)
    finish(status_exit_code(experiment.status))


@experiment_app.command("cancel", help="Cancel an experiment.")
def experiment_cancel(ctx: typer.Context, experiment_id: str, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    result = st.call(lambda c: c.cancel_experiment(experiment_id))
    st.emit(result, human=_human_experiment)


# ------------------------------------------------------------------------------------------- integrations
def _settings(pairs: list[str] | None) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for pair in pairs or []:
        key, sep, value = pair.partition("=")
        if not sep or not key.strip():
            fail(f"--setting expects key=value, got {pair!r}", exit_code=ExitCode.INFRA_OR_CONFIG)
        try:
            out[key.strip()] = json.loads(value)
        except ValueError:
            out[key.strip()] = value
    return out


@integrations_app.command("configure", help="Configure an integration (secrets are references like env:NAME).")
def integrations_configure(
    ctx: typer.Context,
    project: Annotated[str, typer.Argument(help="Project id, slug or name.")],
    provider: Annotated[str, typer.Argument(help="Provider, e.g. github.")],
    secret_ref: Annotated[str | None, typer.Option("--secret-ref", help="Reference, never the secret itself.")] = None,
    webhook_secret_ref: Annotated[str | None, typer.Option("--webhook-secret-ref")] = None,
    setting: Annotated[list[str] | None, typer.Option("--setting", help="key=value (repeatable).")] = None,
    enabled: Annotated[bool, typer.Option("--enable/--disable")] = True,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    body = IntegrationConfig(
        enabled=enabled, settings=_settings(setting), secret_ref=secret_ref, webhook_secret_ref=webhook_secret_ref
    )

    async def run(c: BugCloneClient) -> Any:
        return await c.configure_integration((await resolve_project(c, project)).id, provider, body)

    st.emit(st.call(run))


@integrations_app.command("test", help="Test an integration's credentials and scopes.")
def integrations_test(
    ctx: typer.Context,
    project: Annotated[str, typer.Argument()],
    provider: Annotated[str, typer.Argument()],
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)

    async def run(c: BugCloneClient) -> Any:
        return await c.test_integration((await resolve_project(c, project)).id, provider)

    result = st.call(run)
    st.emit(result)
    finish(ExitCode.OK if result.ok else ExitCode.INFRA_OR_CONFIG)


@integrations_app.command("list", help="List a project's integrations (secret references are never shown).")
def integrations_list(
    ctx: typer.Context,
    project: Annotated[str, typer.Argument(help="Project id, slug or name.")],
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)

    async def run(c: BugCloneClient) -> Any:
        return {"items": await c.list_integrations((await resolve_project(c, project)).id)}

    st.emit(st.call(run), human=page_table(["provider", "enabled", "has_secret", "last_test_ok", "live_verified"]))


@integrations_app.command("show", help="Show one integration.")
def integrations_show(
    ctx: typer.Context,
    project: Annotated[str, typer.Argument()],
    provider: Annotated[str, typer.Argument()],
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)

    async def run(c: BugCloneClient) -> Any:
        return await c.get_integration((await resolve_project(c, project)).id, provider)

    st.emit(st.call(run))


@integrations_app.command("delete", help="Remove an integration (project admin).")
def integrations_delete(
    ctx: typer.Context,
    project: Annotated[str, typer.Argument()],
    provider: Annotated[str, typer.Argument()],
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)

    async def run(c: BugCloneClient) -> Any:
        pid = (await resolve_project(c, project)).id
        await c.delete_integration(pid, provider)
        return {"project_id": pid, "provider": provider, "deleted": True}

    st.emit(st.call(run))


def _publish_target(
    provider: str,
    kind: str,
    *,
    container: str | None,
    item: str | None,
    head_sha: str | None,
    name: str | None,
    conclusion: str | None,
    details_url: str | None,
    channel: str | None,
) -> IssueCommentTarget | CheckRunTarget | ChatMessageTarget:
    normalized = kind.strip().lower().replace("-", "_")
    try:
        if normalized == "issue_comment":
            if not item:
                fail("--item is required for an issue comment", exit_code=ExitCode.INFRA_OR_CONFIG)
            return IssueCommentTarget.model_validate({"provider": provider, "container": container, "item": item})
        if normalized == "check_run":
            fields: dict[str, Any] = {"repo": container, "head_sha": head_sha, "details_url": details_url}
            if name:
                fields["name"] = name
            if conclusion:
                fields["conclusion"] = conclusion
            return CheckRunTarget.model_validate(fields)
        if normalized == "chat_message":
            return ChatMessageTarget.model_validate({"channel": channel})
    except ValidationError as exc:
        fail(f"invalid publish target: {_summary(exc)}", exit_code=ExitCode.INFRA_OR_CONFIG)
    fail(
        f"unknown target kind {kind!r}; choose issue-comment, check-run or chat-message",
        exit_code=ExitCode.INFRA_OR_CONFIG,
    )


def _summary(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg', 'invalid')}"
        for e in exc.errors(include_input=False, include_url=False)[:3]
    )


@integrations_app.command("publish", help="Request publishing a terminal run's report (needs a human approval).")
def integrations_publish(
    ctx: typer.Context,
    project: Annotated[str, typer.Argument(help="Project id, slug or name.")],
    provider: Annotated[str, typer.Argument(help="github | gitlab | jira | linear | slack")],
    run: Annotated[str, typer.Option("--run", help="Terminal run whose sanitized report is published.")],
    kind: Annotated[str, typer.Option("--kind", help="issue-comment | check-run | chat-message")] = "issue-comment",
    container: Annotated[
        str | None, typer.Option("--container", "--repo", help="GitHub owner/repo or GitLab project path.")
    ] = None,
    item: Annotated[str | None, typer.Option("--item", help="Issue number, IID, key or identifier.")] = None,
    head_sha: Annotated[str | None, typer.Option("--head-sha", help="Commit for a check run.")] = None,
    name: Annotated[str | None, typer.Option("--name", help="Check run name.")] = None,
    conclusion: Annotated[str | None, typer.Option("--conclusion", help="Check run conclusion.")] = None,
    details_url: Annotated[str | None, typer.Option("--details-url")] = None,
    channel: Annotated[
        str | None, typer.Option("--channel", help="Slack channel id (default: incoming webhook).")
    ] = None,
    capsule: Annotated[str | None, typer.Option("--capsule", help="Capsule id to link.")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    target = _publish_target(
        provider.strip().lower(),
        kind,
        container=container,
        item=item,
        head_sha=head_sha,
        name=name,
        conclusion=conclusion,
        details_url=details_url,
        channel=channel,
    )
    body = IntegrationPublishRequest(run_id=run, target=target, capsule_id=capsule, idempotency_key=str(uuid.uuid4()))

    async def send(c: BugCloneClient) -> Any:
        return await c.publish_report((await resolve_project(c, project)).id, provider, body)

    approval = st.call(send)
    st.progress(f"nothing is published until a human approves: bugclone approval review {approval.id}")
    st.emit(approval)


@integrations_app.command("publications", help="List outbound publications of a project and their state.")
def integrations_publications(
    ctx: typer.Context,
    project: Annotated[str, typer.Argument(help="Project id, slug or name.")],
    status: Annotated[
        str | None, typer.Option("--status", help="AWAITING_APPROVAL | QUEUED | PUBLISHED | REJECTED | FAILED")
    ] = None,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)

    async def run(c: BugCloneClient) -> Any:
        pid = (await resolve_project(c, project)).id
        return await collect_page(c.list_publications, pid, status=status, all_items=all_, limit=limit, cursor=cursor)

    st.emit(st.call(run), human=page_table(["id", "provider", "kind", "destination", "status", "approval_id"]))


@integrations_app.command("publication", help="Show one publication (receipt or error).")
def integrations_publication(ctx: typer.Context, publication_id: str, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_publication(publication_id)))


# ------------------------------------------------------------------------------------------- workers
@workers_app.command("list", help="List workers.")
def workers_list(ctx: typer.Context, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(
        {"items": st.call(lambda c: c.list_workers())},
        human=page_table(["id", "pool", "kind", "state", "heartbeat_age_seconds", "active_sandboxes"]),
    )


@workers_app.command("pools", help="List worker pools.")
def workers_pools(ctx: typer.Context, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    pools = st.call(lambda c: c.list_worker_pools())

    def human(value: Any) -> None:
        rows = [
            {"pool_id": p.pool_id, "workers": len(p.workers), "queue_depth": p.queue_depth, "capacity": p.capacity}
            for p in value["items"]
        ]
        print_table(rows, ["pool_id", "workers", "queue_depth", "capacity"])

    st.emit({"items": pools}, human=human)


@workers_app.command("health", help="Health of one worker pool.")
def workers_health(ctx: typer.Context, pool_id: str, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    pool = st.call(lambda c: c.get_worker_pool_health(pool_id))
    st.emit(pool)
    healthy = any(w.state == "healthy" for w in pool.workers)
    finish(ExitCode.OK if healthy else ExitCode.INFRA_OR_CONFIG)


# ------------------------------------------------------------------------------------------- audit
@audit_app.command("list", help="List audit events of a project.")
def audit_list(
    ctx: typer.Context,
    project: Annotated[str, typer.Option("--project", "-p")],
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)

    async def run(c: BugCloneClient) -> Any:
        pid = (await resolve_project(c, project)).id
        return await collect_page(c.list_audit_events, pid, all_items=all_, limit=limit, cursor=cursor)

    st.emit(st.call(run), human=page_table(["occurred_at", "operation", "outcome", "principal_id", "subject_ref"]))


@audit_app.command("export", help="Request an audit export for a time range.")
def audit_export(
    ctx: typer.Context,
    project: Annotated[str, typer.Option("--project", "-p")],
    since: Annotated[datetime | None, typer.Option("--since", formats=["%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"])] = None,
    until: Annotated[datetime | None, typer.Option("--until", formats=["%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"])] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    body = AuditExportCreate(since=since, until=until)

    async def run(c: BugCloneClient) -> Any:
        return await c.create_audit_export((await resolve_project(c, project)).id, body)

    st.emit(st.call(run))


# ------------------------------------------------------------------------------------------- github
@github_app.command("import", help="Import a GitHub issue as a case draft.")
def github_import(
    ctx: typer.Context,
    project: Annotated[str, typer.Option("--project", "-p")],
    repo: Annotated[str, typer.Option("--repo", help="owner/name")],
    issue: Annotated[int, typer.Option("--issue", min=1)],
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)

    async def run(c: BugCloneClient) -> Any:
        pid = (await resolve_project(c, project)).id
        return await c.import_github_issue(GithubIssueImport(project_id=pid, repo=repo, issue_number=issue))

    st.emit(st.call(run))


@github_app.command("publish", help="Request publishing a run summary to an issue (needs human approval).")
def github_publish(
    ctx: typer.Context,
    run: Annotated[str, typer.Option("--run", help="Run id.")],
    repo: Annotated[str, typer.Option("--repo", help="owner/name")],
    issue: Annotated[int, typer.Option("--issue", min=1)],
    capsule: Annotated[str | None, typer.Option("--capsule", help="Capsule id to link.")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    body = GithubIssuePublish(
        run_id=run, repo=repo, issue_number=issue, capsule_id=capsule, idempotency_key=str(uuid.uuid4())
    )
    approval = st.call(lambda c: c.publish_github_issue(body))
    st.progress(f"nothing is posted until a human approves: bugclone approval review {approval.id}")
    st.emit(approval)


def register(app: typer.Typer) -> None:
    app.add_typer(adapters_app, name="adapters")
    app.add_typer(experiment_app, name="experiment")
    app.add_typer(integrations_app, name="integrations")
    app.add_typer(workers_app, name="workers")
    app.add_typer(audit_app, name="audit")
    app.add_typer(github_app, name="github")
