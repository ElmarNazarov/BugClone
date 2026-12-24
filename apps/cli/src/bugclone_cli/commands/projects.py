# SPDX-License-Identifier: Apache-2.0
"""Projects, members, sources, artifacts, tokens and identity."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Annotated, Any

import anyio
import typer

from bugclone_cli.core import AllOpt, CursorOpt, JsonFlag, LimitOpt, sub_app
from bugclone_cli.helpers import collect_page, infer_role, parse_enum, parse_run_profile, resolve_project
from bugclone_cli.state import fail, get_state, page_table, print_table
from bugclone_domain.enums import (
    ArtifactRole,
    ArtifactStatus,
    DataClassification,
    ExitCode,
    PrincipalKind,
    Role,
    Scope,
    SourceKind,
)
from bugclone_domain.models.api import MemberSet, ProjectPatch, SourceCreate, TokenCreate
from bugclone_sdk import BugCloneClient
from bugclone_sdk.errors import BugCloneAPIError

ProjectArg = Annotated[str, typer.Argument(help="Project id, slug or name.")]
ProjectOpt = Annotated[str, typer.Option("--project", "-p", help="Project id, slug or name.")]

project_app = sub_app("Projects and membership.")
member_app = sub_app("Project members.")
project_app.add_typer(member_app, name="member")
source_app = sub_app("Source snapshots (git revisions; nothing is executed on import).")
artifact_app = sub_app("Evidence artifacts (uploads are quarantined, validated and scanned).")
token_app = sub_app("Service tokens (the plaintext value is shown once).")


# ------------------------------------------------------------------------------------------- projects
@project_app.command("create", help="Create a project.")
def project_create(
    ctx: typer.Context,
    name: Annotated[str, typer.Option("--name", help="Display name.")],
    slug: Annotated[str | None, typer.Option("--slug")] = None,
    profile: Annotated[str | None, typer.Option("--profile", help="local-trusted | hardened | cluster")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    run_profile = parse_run_profile(profile)
    project = st.call(lambda c: c.create_project(name=name, slug=slug, profile=run_profile))
    st.emit(project)


@project_app.command("list", help="List accessible projects.")
def project_list(
    ctx: typer.Context, limit: LimitOpt = None, cursor: CursorOpt = None, all_: AllOpt = False, json_: JsonFlag = False
) -> None:
    st = get_state(ctx, json_)
    page = st.call(lambda c: collect_page(c.list_projects, all_items=all_, limit=limit, cursor=cursor))
    st.emit(page, human=page_table(["id", "slug", "name", "status", "my_role"]))


@project_app.command("show", help="Show a project.")
def project_show(ctx: typer.Context, project: ProjectArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: resolve_project(c, project)))


@project_app.command("update", help="Rename a project (optimistic concurrency via its version).")
def project_update(
    ctx: typer.Context,
    project: ProjectArg,
    name: Annotated[str, typer.Option("--name")],
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)

    async def run(c: BugCloneClient) -> Any:
        current = await resolve_project(c, project)
        return await c.update_project(current.id, ProjectPatch(name=name), version=current.version)

    st.emit(st.call(run))


@project_app.command("delete", help="Request project deletion (a human must approve it).")
def project_delete(ctx: typer.Context, project: ProjectArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)

    async def run(c: BugCloneClient) -> Any:
        return await c.delete_project((await resolve_project(c, project)).id)

    approval = st.call(run)
    st.progress(f"deletion requested; review it with: bugclone approval review {approval.id}")
    st.emit(approval)


@project_app.command("retention-run", help="Apply the project's retention policy now (owner; --dry-run reports only).")
def project_retention_run(
    ctx: typer.Context,
    project: ProjectArg,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Report what would be deleted; delete nothing.")] = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)

    async def run(c: BugCloneClient) -> Any:
        return await c.run_retention((await resolve_project(c, project)).id, dry_run=dry_run)

    def human(value: Any) -> None:
        mode = "dry run" if value.dry_run else "applied"
        typer.echo(
            f"retention {mode} for {value.project_id}: {value.artifacts_deleted} artifacts, "
            f"{value.bytes_removed} bytes; {value.artifacts_kept_in_use} kept in use by live runs"
        )

    st.emit(st.call(run), human=human)


@member_app.command("list", help="List project members.")
def member_list(
    ctx: typer.Context,
    project: ProjectArg,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)

    async def run(c: BugCloneClient) -> Any:
        pid = (await resolve_project(c, project)).id
        return await collect_page(c.list_members, pid, all_items=all_, limit=limit, cursor=cursor)

    st.emit(st.call(run), human=page_table(["principal_id", "role", "additional_scopes"]))


@member_app.command("set", help="Add a member or change its role.")
def member_set(
    ctx: typer.Context,
    project: ProjectArg,
    principal: Annotated[str, typer.Option("--principal", help="Principal id.")],
    role: Annotated[str, typer.Option("--role", help="owner | developer | reviewer | operator | agent")],
    scope: Annotated[list[str] | None, typer.Option("--scope", help="Additional scope (repeatable).")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    body = MemberSet(
        principal_id=principal,
        role=parse_enum(Role, role, "role"),
        additional_scopes=[parse_enum(Scope, s, "scope") for s in scope or []],
    )

    async def run(c: BugCloneClient) -> Any:
        return await c.set_member((await resolve_project(c, project)).id, body)

    st.emit(st.call(run))


@member_app.command("remove", help="Remove a member.")
def member_remove(
    ctx: typer.Context,
    project: ProjectArg,
    principal: Annotated[str, typer.Option("--principal")],
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)

    async def run(c: BugCloneClient) -> None:
        await c.remove_member((await resolve_project(c, project)).id, principal)

    st.call(run)
    st.emit({"project": project, "principal_id": principal, "removed": True})


# ------------------------------------------------------------------------------------------- sources
UPLOAD_HELP = (
    "Pack the commit with `git archive` on this machine and upload it as a source snapshot. Use it when the "
    "API cannot read your checkout, as with the Docker stack (`just up`)."
)
SNAPSHOT_VALIDATION_S = 300.0


@source_app.command("add", help="Register a git revision (local repository path or remote URI).")
def source_add(
    ctx: typer.Context,
    project: ProjectOpt,
    repo: Annotated[Path | None, typer.Option("--repo", help="Local git checkout.")] = None,
    repo_uri: Annotated[str | None, typer.Option("--repo-uri", help="Remote repository URI.")] = None,
    commit: Annotated[str | None, typer.Option("--commit", help="Exact commit SHA.")] = None,
    ref: Annotated[str | None, typer.Option("--ref", help="Branch or tag (resolved to a commit).")] = None,
    subdir: Annotated[str | None, typer.Option("--subdir")] = None,
    kind: Annotated[
        str, typer.Option("--kind", help="git-revision | workspace-snapshot | github | gitlab")
    ] = "git-revision",
    include_uncommitted: Annotated[bool, typer.Option("--include-uncommitted")] = False,
    license_note: Annotated[str | None, typer.Option("--license-note")] = None,
    upload: Annotated[bool, typer.Option("--upload", help=UPLOAD_HELP)] = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    if repo is None and repo_uri is None:
        fail("pass --repo or --repo-uri", exit_code=ExitCode.INFRA_OR_CONFIG)
    if repo is not None and not repo.is_dir():
        fail(f"{repo} is not a directory", exit_code=ExitCode.INFRA_OR_CONFIG)
    if upload:
        if repo is None:
            fail("--upload packs a local checkout: pass --repo", exit_code=ExitCode.INFRA_OR_CONFIG)
        if include_uncommitted:
            fail(
                "--upload packs a commit; commit your changes first (--include-uncommitted is not supported)",
                exit_code=ExitCode.INFRA_OR_CONFIG,
            )
        st.emit(_upload_source(st, project, repo, commit or ref or "HEAD", subdir, license_note))
        return
    body = SourceCreate(
        kind=parse_enum(SourceKind, kind, "source kind"),
        repo_path=str(repo.resolve()) if repo is not None else None,
        repo_uri=repo_uri,
        commit=commit,
        ref=ref,
        subdir=subdir,
        include_uncommitted=include_uncommitted,
        license_note=license_note,
    )

    async def run(c: BugCloneClient) -> Any:
        try:
            return await c.create_source((await resolve_project(c, project)).id, body)
        except BugCloneAPIError as exc:
            if repo is not None and exc.raw_code == "POLICY_DENIED":
                fail(
                    exc.message,
                    exit_code=ExitCode.DENIED,
                    code="POLICY_DENIED",
                    remediation="the API cannot read this checkout (for example the Docker stack's API runs in a "
                    "container); add --upload to pack the commit here and upload it as a source snapshot",
                )
            raise

    st.emit(st.call(run))


def _git_commit_archive(repo: Path, rev: str, out: Path) -> str:
    """Resolve ``rev`` to a full commit SHA of ``repo`` and write ``git archive`` of it to ``out``."""
    git = shutil.which("git")
    if git is None:
        fail("git is not installed", exit_code=ExitCode.INFRA_OR_CONFIG, remediation="install Git 2.40 or newer")
    resolved = subprocess.run(
        [git, "-C", str(repo), "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    sha = resolved.stdout.strip()
    if resolved.returncode != 0 or len(sha) != 40:
        fail(f"{rev} is not a commit of {repo}", exit_code=ExitCode.INFRA_OR_CONFIG)
    archived = subprocess.run(
        [git, "-C", str(repo), "archive", "--format=tar", f"--output={out}", sha],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if archived.returncode != 0:
        fail(f"git archive of {sha} failed", exit_code=ExitCode.INFRA_OR_CONFIG)
    return sha


def _upload_source(st: Any, project: str, repo: Path, rev: str, subdir: str | None, license_note: str | None) -> Any:
    with tempfile.TemporaryDirectory(prefix="bugclone-source-") as tmp:
        tar_path = Path(tmp) / f"{repo.resolve().name or 'source'}.tar"
        sha = _git_commit_archive(repo, rev, tar_path)
        st.progress(f"packed {sha} ({tar_path.stat().st_size} bytes); uploading the source snapshot")

        async def run(c: BugCloneClient) -> Any:
            pid = (await resolve_project(c, project)).id
            artifact = await c.upload_artifact(
                pid, tar_path, role=ArtifactRole.SOURCE_SNAPSHOT, media_type="application/x-tar"
            )
            deadline = time.monotonic() + SNAPSHOT_VALIDATION_S
            while artifact.status == ArtifactStatus.QUARANTINED:
                if time.monotonic() > deadline:
                    fail(
                        f"the source snapshot {artifact.id} is still being scanned",
                        exit_code=ExitCode.TIMEOUT_OR_CANCELLED,
                    )
                await anyio.sleep(1.0)
                artifact = await c.get_artifact(artifact.id)
            if artifact.status not in (ArtifactStatus.VALIDATED, ArtifactStatus.PUBLISHED):
                fail(
                    f"the source snapshot {artifact.id} was {artifact.status.value}",
                    exit_code=ExitCode.DENIED,
                    code="SNAPSHOT_REJECTED",
                )
            body = SourceCreate(
                kind=SourceKind.WORKSPACE_SNAPSHOT,
                snapshot_artifact_id=artifact.id,
                commit=sha,
                subdir=subdir,
                license_note=license_note,
            )
            return await c.create_source(pid, body)

        return st.call(run)


@source_app.command("list", help="List sources of a project.")
def source_list(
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
        return await collect_page(c.list_sources, pid, all_items=all_, limit=limit, cursor=cursor)

    st.emit(st.call(run), human=page_table(["id", "kind", "commit_sha", "repo_uri_redacted", "created_at"]))


@source_app.command("show", help="Show a source.")
def source_show(ctx: typer.Context, source_id: str, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_source(source_id)))


# ------------------------------------------------------------------------------------------- artifacts
@artifact_app.command("upload", help="Upload an evidence file to a project.")
def artifact_upload(
    ctx: typer.Context,
    file: Annotated[Path, typer.Argument(exists=True, dir_okay=False, readable=True)],
    project: ProjectOpt,
    role: Annotated[str | None, typer.Option("--role", help="Artifact role (inferred from the extension).")] = None,
    media_type: Annotated[str | None, typer.Option("--media-type")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    artifact_role = infer_role(file, role)

    async def run(c: BugCloneClient) -> Any:
        pid = (await resolve_project(c, project)).id
        return await c.upload_artifact(pid, file, role=artifact_role, media_type=media_type)

    st.emit(st.call(run))


@artifact_app.command("list", help="List artifacts of a project (sanitized metadata; default: not deleted).")
def artifact_list(
    ctx: typer.Context,
    project: ProjectOpt,
    role: Annotated[str | None, typer.Option("--role", help="Artifact role, e.g. screenshot.")] = None,
    status: Annotated[str | None, typer.Option("--status", help="QUARANTINED | VALIDATED | PUBLISHED | ...")] = None,
    classification: Annotated[
        str | None, typer.Option("--classification", help="PROJECT_SANITIZED | PROJECT_RESTRICTED | ...")
    ] = None,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    filters: dict[str, Any] = {
        "role": parse_enum(ArtifactRole, role, "artifact role"),
        "status": parse_enum(ArtifactStatus, status, "artifact status"),
        "classification": parse_enum(DataClassification, classification, "classification"),
    }

    async def run(c: BugCloneClient) -> Any:
        pid = (await resolve_project(c, project)).id
        return await collect_page(c.list_project_artifacts, pid, all_items=all_, limit=limit, cursor=cursor, **filters)

    st.emit(
        st.call(run), human=page_table(["id", "role", "media_type", "bytes", "status", "classification", "created_at"])
    )


@artifact_app.command("show", help="Show sanitized artifact metadata.")
def artifact_show(ctx: typer.Context, artifact_id: str, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_artifact(artifact_id)))


@artifact_app.command("download", help="Download an artifact through a short-lived signed link.")
def artifact_download(
    ctx: typer.Context,
    artifact_id: str,
    output: Annotated[Path, typer.Option("--output", "-o", help="Destination file.")],
    overwrite: Annotated[bool, typer.Option("--overwrite")] = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    path = st.call(lambda c: c.download_artifact_to(artifact_id, output, overwrite=overwrite))
    st.emit({"artifact_id": artifact_id, "path": str(path), "bytes": path.stat().st_size})


@artifact_app.command(
    "masked-view", help="Show a JSON/text artifact as your role may see it (values above your level are masked)."
)
def artifact_masked_view(ctx: typer.Context, artifact_id: str, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    view = st.call(lambda c: c.get_masked_artifact_view(artifact_id))

    def human(value: Any) -> None:
        import json as _json

        typer.echo(
            f"artifact {value.artifact_id}: role {value.role.value if value.role else '-'}, "
            f"visible up to {value.max_visible_level.value}, mask {value.mask}"
            + (" (truncated)" if value.truncated else "")
        )
        for field in value.masked_fields:
            typer.echo(f"  masked {field.table}.{field.column} ({field.level.value}): {field.values_masked} values")
        for note in value.notes:
            typer.echo(f"note: {note}")
        typer.echo(_json.dumps(value.content, indent=2, ensure_ascii=False, sort_keys=True))

    st.emit(view, human=human)


@artifact_app.command("link", help="Create a short-lived signed download link (absolute URL on the API origin).")
def artifact_link(ctx: typer.Context, artifact_id: str, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.create_download_link(artifact_id)))


# ------------------------------------------------------------------------------------------- tokens
@token_app.command("create", help="Create a service token; its plaintext value is printed once.")
def token_create(
    ctx: typer.Context,
    name: Annotated[str, typer.Option("--name")],
    scope: Annotated[list[str] | None, typer.Option("--scope", help="Scope (repeatable), e.g. run:read.")] = None,
    project: Annotated[list[str] | None, typer.Option("--project", help="Project id (repeatable).")] = None,
    role: Annotated[str | None, typer.Option("--role")] = None,
    kind: Annotated[str | None, typer.Option("--kind", help="user | service")] = None,
    expires_in_days: Annotated[int | None, typer.Option("--expires-in-days", min=1)] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    fields: dict[str, Any] = {
        "name": name,
        "scopes": [parse_enum(Scope, s, "scope") for s in scope or []],
        "project_ids": list(project or []),
    }
    if role:
        fields["role"] = parse_enum(Role, role, "role")
    if kind:
        fields["kind"] = parse_enum(PrincipalKind, kind, "principal kind")
    if expires_in_days:
        fields["expires_in_days"] = expires_in_days
    token = st.call(lambda c: c.create_token(TokenCreate.model_validate(fields)))

    def human(value: Any) -> None:
        typer.echo("store this token now; it will not be shown again", err=True)
        typer.echo(value.token or "")
        typer.echo(
            f"id={value.id} scopes={','.join(s.value for s in value.scopes)} expires={value.expires_at}", err=True
        )

    st.emit(token, human=human)


@token_app.command("list", help="List tokens (values are never shown).")
def token_list(
    ctx: typer.Context,
    limit: LimitOpt = None,
    cursor: CursorOpt = None,
    all_: AllOpt = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    page = st.call(lambda c: collect_page(c.list_tokens, all_items=all_, limit=limit, cursor=cursor))
    rows = [t.model_copy(update={"token": None}) for t in page.items]
    st.emit(
        {"items": rows, "next_cursor": page.next_cursor},
        human=page_table(["id", "name", "principal_id", "expires_at", "revoked_at"]),
    )


@token_app.command("revoke", help="Revoke a token.")
def token_revoke(ctx: typer.Context, token_id: str, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.call(lambda c: c.revoke_token(token_id))
    st.emit({"id": token_id, "revoked": True})


# ------------------------------------------------------------------------------------------- identity
def me(ctx: typer.Context, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.me()))


def capabilities(ctx: typer.Context, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    caps = st.call(lambda c: c.get_capabilities())

    def human(value: Any) -> None:
        typer.echo(f"tool version {value.tool_version}")
        print_table([c.model_dump(mode="json") for c in value.components], ["component", "level", "detail"])

    st.emit(caps, human=human)


def register(app: typer.Typer) -> None:
    app.add_typer(project_app, name="project")
    app.add_typer(source_app, name="source")
    app.add_typer(artifact_app, name="artifact")
    app.add_typer(token_app, name="token")
    app.command("me", help="Show the authenticated principal and its roles.")(me)
    app.command("capabilities", help="Show server-side capability levels.")(capabilities)
