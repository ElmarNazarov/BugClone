"""Adapters, experiments, integrations, workers, audit and GitHub."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import typer

from bugclone_cli.core import AllOpt, CursorOpt, JsonFlag, LimitOpt, sub_app
from bugclone_cli.helpers import collect_page, load_model, resolve_project
from bugclone_cli.state import fail, finish, get_state, page_table, print_table
from bugclone_domain.enums import ExitCode
from bugclone_domain.models.api import (
    AdapterValidateRequest,
    AuditExportCreate,
    ExperimentCreate,
    GithubIssueImport,
    GithubIssuePublish,
    IntegrationConfig,
)
from bugclone_domain.models.platform import AdapterManifest
from bugclone_sdk import BugCloneClient

adapters_app = sub_app("Adapters (versioned AdapterProtocol v1).")
experiment_app = sub_app("Experiments: flaky repeats, fault injection, cross-browser.")
integrations_app = sub_app("Project integrations (secrets only as references).")
workers_app = sub_app("Worker pools and health (operators).")
audit_app = sub_app("Audit log and exports.")
github_app = sub_app("GitHub issues (publishing always needs approval).")

ExperimentKind = Literal["flaky_repeat", "fault_injection", "cross_browser", "event_order", "differential"]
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


@adapters_app.command("validate", help="Validate an adapter manifest (YAML/JSON) without installing it.")
def adapters_validate(
    ctx: typer.Context,
    manifest: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    body = AdapterValidateRequest(manifest=load_model(AdapterManifest, manifest))
    result = st.call(lambda c: c.validate_adapter(body))
    st.emit(result)
    finish(ExitCode.OK if result.level.value in ("supported", "experimental") else ExitCode.INFRA_OR_CONFIG)


# ------------------------------------------------------------------------------------------- experiments
@experiment_app.command("run", help="Start an experiment for a case.")
def experiment_run(
    ctx: typer.Context,
    case_id: str,
    kind: Annotated[
        str, typer.Option("--kind", help="flaky-repeat | fault-injection | cross-browser | event-order | differential")
    ],
    attempts: Annotated[int | None, typer.Option("--attempts", min=1)] = None,
    seed: Annotated[list[int] | None, typer.Option("--seed", help="Seed (repeatable).")] = None,
    browser: Annotated[
        list[str] | None, typer.Option("--browser", help="chromium | firefox | webkit (repeatable).")
    ] = None,
    fault_profile: Annotated[Path | None, typer.Option("--fault-profile", exists=True, dir_okay=False)] = None,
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
    if fault_profile is not None:
        try:
            fields["fault_profile"] = json.loads(fault_profile.read_text(encoding="utf-8"))
        except ValueError:
            fail(f"{fault_profile} is not valid JSON", exit_code=ExitCode.INFRA_OR_CONFIG)
    body = ExperimentCreate.model_validate(fields)
    st.emit(st.call(lambda c: c.create_experiment(case_id, body)))


@experiment_app.command("status", help="Show an experiment and its result.")
def experiment_status(ctx: typer.Context, experiment_id: str, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_experiment(experiment_id)))


@experiment_app.command("cancel", help="Cancel an experiment.")
def experiment_cancel(ctx: typer.Context, experiment_id: str, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    result = st.call(lambda c: c.cancel_experiment(experiment_id))
    st.emit(result)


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
