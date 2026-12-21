# SPDX-License-Identifier: Apache-2.0
"""Local lifecycle and diagnostics: init, up, down, status, doctor, gc, version, profiles, mcp."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

import anyio
import typer

from bugclone_cli import doctor as doctor_mod
from bugclone_cli import runtime
from bugclone_cli.core import JsonFlag
from bugclone_cli.state import CliState, fail, finish, get_state, print_table
from bugclone_domain.enums import ExitCode, RunProfile, SupportLevel
from bugclone_domain.version import CAPSULE_SCHEMA, TOOL_VERSION
from bugclone_sdk import NO_RETRY, BugCloneClient
from bugclone_sdk.config import resolve_api_url
from bugclone_sdk.errors import BugCloneAPIError

PROFILE_DESCRIPTIONS = {
    RunProfile.LOCAL_TRUSTED: "Single operator on a local machine: rootless Docker/Compose sandbox, loopback-only "
    "services, synthetic data by default. Do not use it for unknown repositories.",
    RunProfile.HARDENED: "Dedicated Linux runner with gVisor (runsc) or a VM; fails closed when the isolation "
    "runtime is unavailable (no silent fallback).",
    RunProfile.CLUSTER: "Team deployment: TLS + OIDC, stateless API replicas, Temporal, separate worker pools "
    "per project/trust class.",
}

ProfileOpt = Annotated[str, typer.Option("--profile", help="local-trusted | hardened | cluster")]


def parse_profile(value: str) -> RunProfile:
    try:
        return RunProfile(value.strip().lower().replace("-", "_"))
    except ValueError:
        raise typer.BadParameter(f"unknown profile {value!r}; choose local-trusted, hardened or cluster") from None


_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(token|secret|password|passwd|api[_-]?key|authorization)(\s*[:=]\s*|\s+)(bearer\s+)?[^\s'\",]{6,}"
)


def _redact(text: str, secrets: list[str]) -> str:
    """Remove known secret values and ``token=...``-style assignments from subprocess output."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return _SECRET_ASSIGNMENT.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)


def _token_secrets(home: Path) -> list[str]:
    try:
        token = (home / "token").read_text(encoding="utf-8").strip()
    except OSError:
        return []
    return [token] if token else []


def register(app: typer.Typer) -> None:
    app.command("init", help="Create {BUGCLONE_HOME}, the metadata DB and the bootstrap token.")(init)
    app.command("up", help="Start the local API and worker (lite) or the Compose stack (--compose).")(up)
    app.command("down", help="Stop what `bugclone up` started.")(down)
    app.command("status", help="Service status, or a run's status when RUN_ID is given.")(status)
    app.command("doctor", help="Check host capabilities (no secrets are printed).")(doctor)
    app.command("gc", help="Clean stale local state in {BUGCLONE_HOME}; dry-run by default.")(gc)
    app.command("version", help="Show CLI, capsule schema and API versions.")(version)


# ------------------------------------------------------------------------------------------- init
def init(
    ctx: typer.Context,
    profile: ProfileOpt = "local-trusted",
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    selected = parse_profile(profile)
    home = st.home
    if not runtime.module_available("bugclone_api"):
        fail(
            "bugclone_api is not installed; `init` delegates bootstrap to it",
            exit_code=ExitCode.INFRA_OR_CONFIG,
            remediation="run `uv sync --all-packages` (source checkout) or install the bugclone-api package",
            code="BACKEND_UNAVAILABLE",
        )
    home.mkdir(parents=True, exist_ok=True)
    runtime.logs_dir(home).mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        home.chmod(0o700)
    argv = runtime.python_argv("bugclone_api", "bootstrap", "--home", str(home))
    env = runtime.python_child_env(home, {"BUGCLONE_PROFILE": selected.value})
    st.progress(f"bootstrapping {home} (profile {selected.value}) ...")
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=600, check=False
        )
    except subprocess.TimeoutExpired:
        fail("bootstrap timed out after 600 s", exit_code=ExitCode.TIMEOUT_OR_CANCELLED)
    if result.returncode != 0:
        tail = "\n".join((result.stderr or "").strip().splitlines()[-20:])
        if tail:
            typer.echo(_redact(tail, _token_secrets(home)), err=True)
        fail(
            f"`python -m bugclone_api bootstrap` failed with exit code {result.returncode}",
            exit_code=ExitCode.INFRA_OR_CONFIG,
            remediation=f"see the output above; rerun `{' '.join(argv[1:])}` for details",
        )
    token_file = home / "token"
    if not token_file.is_file():
        fail(
            f"bootstrap finished but did not write {token_file}",
            exit_code=ExitCode.INFRA_OR_CONFIG,
            remediation="check the bugclone_api version; it must write the bootstrap token to {BUGCLONE_HOME}/token",
        )
    st.emit(
        {
            "home": str(home),
            "profile": selected.value,
            "token_file": str(token_file),
            "token_present": True,
            "next": "bugclone up",
        }
    )


# ------------------------------------------------------------------------------------------- up/down
def _api_endpoint(st: CliState, host: str | None, port: int | None) -> tuple[str, str, int]:
    base = urlsplit(resolve_api_url(st.api_url))
    use_host = host or base.hostname or "127.0.0.1"
    use_port = port or base.port or (443 if base.scheme == "https" else 7460)
    return f"http://{use_host}:{use_port}", use_host, use_port


def _readiness(api_url: str, token: str | None, home: Path) -> dict[str, Any] | None:
    async def probe() -> dict[str, Any]:
        async with BugCloneClient(api_url, token, home=home, retry=NO_RETRY, timeout=3.0) as client:
            ready = await client.readyz()
            return {"ready": ready.ready, "dependencies": ready.dependencies}

    try:
        return anyio.run(probe)
    except BugCloneAPIError:
        return None


def _wait_ready(
    st: CliState, api_url: str, timeout: float, procs: dict[str, subprocess.Popen[bytes]]
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        for name, proc in procs.items():
            if proc.poll() is not None:
                fail(
                    f"{name} exited during startup with code {proc.returncode}",
                    exit_code=ExitCode.INFRA_OR_CONFIG,
                    remediation=f"see {runtime.log_path(st.home, name)}",
                )
        last = _readiness(api_url, st.token, st.home)
        if last is not None and last["ready"]:
            return last
        time.sleep(0.5)
    detail = "not reachable" if last is None else f"not ready ({last['dependencies']})"
    fail(
        f"API at {api_url} {detail} after {timeout:.0f} s",
        exit_code=ExitCode.TIMEOUT_OR_CANCELLED,
        remediation=f"see logs in {runtime.logs_dir(st.home)}",
    )


def up(
    ctx: typer.Context,
    compose: Annotated[bool, typer.Option("--compose", help="Use docker compose instead of local processes.")] = False,
    compose_file: Annotated[
        Path | None, typer.Option("--compose-file", help="Default: infrastructure/compose/compose.local.yaml.")
    ] = None,
    host: Annotated[str | None, typer.Option("--host", help="Bind address (lite). Default from --api-url.")] = None,
    port: Annotated[int | None, typer.Option("--port", min=1, max=65535, help="API port (lite).")] = None,
    api_only: Annotated[bool, typer.Option("--api-only", help="Start only the API (no run worker).")] = False,
    timeout: Annotated[float, typer.Option("--timeout", min=1, help="Seconds to wait for /readyz.")] = 90.0,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    if compose:
        _compose_up(st, compose_file, timeout)
        return
    api_url, bind_host, bind_port = _api_endpoint(st, host, port)
    home = st.home
    missing = [m for m in ("bugclone_api",) if not runtime.module_available(m)]
    if not api_only and not runtime.module_available("bugclone_orchestrator"):
        missing.append("bugclone_orchestrator")
    if missing:
        fail(
            f"cannot start the local runtime: {', '.join(missing)} not installed",
            exit_code=ExitCode.INFRA_OR_CONFIG,
            remediation="run `uv sync --all-packages`; use --api-only to start the API without a run worker "
            "(runs then stay queued), or use --compose",
            code="BACKEND_UNAVAILABLE",
        )
    home.mkdir(parents=True, exist_ok=True)
    started: dict[str, subprocess.Popen[bytes]] = {}
    existing = runtime.read_record(home, "api")
    if existing and runtime.record_alive(existing):
        st.progress(f"api already running (pid {existing.pid})")
        api_url = existing.api_url or api_url
    else:
        if runtime.port_in_use(bind_host, bind_port):
            fail(
                f"port {bind_port} on {bind_host} is already in use by another process",
                exit_code=ExitCode.INFRA_OR_CONFIG,
                remediation="stop the other process or pass --port",
            )
        argv = runtime.python_argv("bugclone_api", "serve", "--host", bind_host, "--port", str(bind_port))
        proc = runtime.spawn(
            argv,
            log_file=runtime.log_path(home, "api"),
            env=runtime.python_child_env(home, {"BUGCLONE_API_URL": api_url}),
            cwd=home,
        )
        runtime.write_record(home, runtime.new_record("api", proc, argv, api_url))
        started["api"] = proc
        st.progress(f"api starting (pid {proc.pid}) on {api_url}; log {runtime.log_path(home, 'api')}")
    if not api_only:
        worker = runtime.read_record(home, "worker")
        if worker and runtime.record_alive(worker):
            st.progress(f"worker already running (pid {worker.pid})")
        else:
            argv = runtime.python_argv("bugclone_orchestrator", "worker")
            proc = runtime.spawn(
                argv,
                log_file=runtime.log_path(home, "worker"),
                env=runtime.python_child_env(home, {"BUGCLONE_API_URL": api_url}),
                cwd=home,
            )
            runtime.write_record(home, runtime.new_record("worker", proc, argv, api_url))
            started["worker"] = proc
            st.progress(f"worker starting (pid {proc.pid}); log {runtime.log_path(home, 'worker')}")
    try:
        ready = _wait_ready(st, api_url, timeout, started)
    except BaseException:
        for name, proc in started.items():
            runtime.terminate(proc.pid)
            runtime.remove_record(home, name)
        raise
    st.emit({"mode": "lite", "api_url": api_url, "readiness": ready, "services": _lite_services(home)})


def _lite_services(home: Path) -> list[dict[str, Any]]:
    out = []
    for name in runtime.SERVICES:
        record = runtime.read_record(home, name)
        out.append(
            {
                "service": name,
                "pid": record.pid if record else None,
                "running": bool(record and runtime.record_alive(record)),
                "started_at": record.started_at if record else None,
                "log": str(runtime.log_path(home, name)),
            }
        )
    return out


def down(
    ctx: typer.Context,
    compose: Annotated[bool, typer.Option("--compose", help="Stop the Compose stack.")] = False,
    compose_file: Annotated[Path | None, typer.Option("--compose-file")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    if compose:
        _compose(st, compose_file, ["down"], timeout=600)
        st.emit({"mode": "compose", "stopped": True})
        return
    home = st.home
    results: list[dict[str, object]] = []
    for name in reversed(runtime.SERVICES):
        record = runtime.read_record(home, name)
        if record is None:
            results.append({"service": name, "action": "not_running"})
            continue
        if not runtime.record_alive(record):
            runtime.remove_record(home, name)
            results.append({"service": name, "pid": record.pid, "action": "stale_pid_file_removed"})
            continue
        stopped = runtime.terminate(record.pid)
        if stopped:
            runtime.remove_record(home, name)
        results.append({"service": name, "pid": record.pid, "action": "stopped" if stopped else "still_running"})
        st.progress(f"{name}: {'stopped' if stopped else 'did not stop'} (pid {record.pid})")
    st.emit(
        {"mode": "lite", "services": results}, human=lambda v: print_table(v["services"], ["service", "pid", "action"])
    )
    if any(r["action"] == "still_running" for r in results):
        finish(ExitCode.INFRA_OR_CONFIG)


# ------------------------------------------------------------------------------------------- compose
def _compose_file(explicit: Path | None) -> Path:
    path = runtime.find_compose_file(explicit)
    if path is None:
        fail(
            "compose file not found (infrastructure/compose/compose.local.yaml)",
            exit_code=ExitCode.INFRA_OR_CONFIG,
            remediation="run from a BugClone checkout or pass --compose-file",
        )
    return path


def _compose(st: CliState, explicit: Path | None, args: list[str], *, timeout: float) -> str:
    ok, detail = runtime.docker_compose_available()
    if not ok:
        fail(detail, exit_code=ExitCode.INFRA_OR_CONFIG, remediation="install Docker with the Compose v2 plugin")
    path = _compose_file(explicit)
    docker = shutil.which("docker") or "docker"
    argv = [docker, "compose", "-f", str(path), *args]
    st.progress("$ " + " ".join(["docker", "compose", "-f", str(path), *args]))
    try:
        result = runtime.run_tool(argv, timeout=timeout, cwd=path.parent)
    except subprocess.TimeoutExpired:
        fail(f"docker compose {args[0]} timed out", exit_code=ExitCode.TIMEOUT_OR_CANCELLED)
    if result.stderr.strip():
        typer.echo(result.stderr.rstrip(), err=True)
    if result.returncode != 0:
        fail(f"docker compose {args[0]} failed (exit {result.returncode})", exit_code=ExitCode.INFRA_OR_CONFIG)
    return result.stdout


def _compose_up(st: CliState, explicit: Path | None, timeout: float) -> None:
    _compose(st, explicit, ["up", "-d"], timeout=1800)
    api_url = resolve_api_url(st.api_url)
    ready = _wait_ready(st, api_url, timeout, {})
    st.emit({"mode": "compose", "api_url": api_url, "readiness": ready})


def _compose_ps(st: CliState, explicit: Path | None) -> list[dict[str, Any]]:
    import json

    raw = _compose(st, explicit, ["ps", "--all", "--format", "json"], timeout=60).strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        rows = parsed if isinstance(parsed, list) else [parsed]
    except ValueError:
        rows = [json.loads(line) for line in raw.splitlines() if line.strip().startswith("{")]
    return [
        {"service": r.get("Service"), "state": r.get("State"), "health": r.get("Health") or None, "name": r.get("Name")}
        for r in rows
    ]


# ------------------------------------------------------------------------------------------- status
def status(
    ctx: typer.Context,
    run_id: Annotated[str | None, typer.Argument(help="Show this run instead of the services.")] = None,
    compose: Annotated[bool, typer.Option("--compose", help="Report the Compose stack.")] = False,
    compose_file: Annotated[Path | None, typer.Option("--compose-file")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    if run_id:
        from bugclone_cli.commands.runs import show_run

        show_run(st, run_id)
        return
    api_url = resolve_api_url(st.api_url)
    readiness = _readiness(api_url, st.token, st.home)
    payload: dict[str, Any] = {"api_url": api_url, "readiness": readiness, "reachable": readiness is not None}
    if compose:
        payload["mode"] = "compose"
        payload["services"] = _compose_ps(st, compose_file)
    else:
        payload["mode"] = "lite"
        payload["services"] = _lite_services(st.home)

    def human(value: dict[str, Any]) -> None:
        state = (
            "ready"
            if value["readiness"] and value["readiness"]["ready"]
            else ("not ready" if value["reachable"] else "not reachable")
        )
        typer.echo(f"API {value['api_url']}: {state}")
        if value["readiness"]:
            for dep, ok in sorted(value["readiness"]["dependencies"].items()):
                typer.echo(f"  {dep}: {'ok' if ok else 'DOWN'}")
        columns = ["service", "pid", "running", "log"] if value["mode"] == "lite" else ["service", "state", "health"]
        print_table(value["services"], columns)

    st.emit(payload, human=human)
    finish(ExitCode.OK if readiness and readiness["ready"] else ExitCode.INFRA_OR_CONFIG)


# ------------------------------------------------------------------------------------------- doctor
def doctor(ctx: typer.Context, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    checks = doctor_mod.run_doctor(st.home, st.api_url, st.token)
    rows = [c.as_dict() for c in checks]
    failed = [c.component for c in checks if c.failed]

    def human(_: Any) -> None:
        print_table(rows, ["component", "level", "detail"])
        for c in checks:
            if c.remediation and c.level != SupportLevel.SUPPORTED:
                typer.echo(f"  {c.component}: {c.remediation}", err=True)
        if failed:
            typer.echo(f"required capabilities missing: {', '.join(failed)}", err=True)

    st.emit({"tool_version": TOOL_VERSION, "components": rows, "ok": not failed}, human=human)
    finish(ExitCode.INFRA_OR_CONFIG if failed else ExitCode.OK)


# ------------------------------------------------------------------------------------------- gc
def _age_days(path: Path, now: float) -> float:
    try:
        return (now - path.lstat().st_mtime) / 86400
    except OSError:
        return 0.0


def _size(path: Path) -> int:
    if path.is_symlink() or path.is_file():
        try:
            return path.lstat().st_size
        except OSError:
            return 0
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += (Path(root) / name).lstat().st_size
            except OSError:
                continue
    return total


def _remove(path: Path, home: Path) -> None:
    resolved_home = home.resolve()
    parent = path.parent.resolve()
    if parent != resolved_home and resolved_home not in parent.parents:
        raise ValueError("refusing to delete outside BUGCLONE_HOME")
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def gc(
    ctx: typer.Context,
    execute: Annotated[
        bool, typer.Option("--execute/--dry-run", help="Delete (only with --execute); default is a dry run.")
    ] = False,
    older_than: Annotated[float, typer.Option("--older-than", min=0, help="Age threshold in days.")] = 14.0,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    home = st.home
    now = time.time()
    candidates: list[dict[str, Any]] = []
    skipped: list[str] = []
    running = {
        name
        for name in runtime.SERVICES
        if (r := runtime.read_record(home, name)) is not None and runtime.record_alive(r)
    }
    logs = runtime.logs_dir(home)
    for name in runtime.SERVICES:
        record = runtime.read_record(home, name)
        path = runtime.pid_path(home, name)
        if path.exists() and (record is None or not runtime.record_alive(record)):
            candidates.append({"path": path, "kind": "stale_pid_file"})
    if logs.is_dir():
        active_logs = {runtime.log_path(home, n).name for n in running}
        for entry in sorted(logs.iterdir()):
            if entry.suffix == ".pid" or entry.name in active_logs or not entry.is_file():
                continue
            if ".log" in entry.name and _age_days(entry, now) >= older_than:
                candidates.append({"path": entry, "kind": "old_log"})
    for folder, kind in (("sandboxes", "stale_sandbox"), ("snapshots", "old_snapshot")):
        base = home / folder
        if not base.is_dir():
            continue
        if running:
            skipped.append(f"{folder}/: services are running ({', '.join(sorted(running))}); stop them first")
            continue
        for entry in sorted(base.iterdir()):
            if _age_days(entry, now) >= older_than:
                candidates.append({"path": entry, "kind": kind})
    skipped.append("docker resources: managed by the runner's own cleanup/reaper, not by `bugclone gc`")
    freed = 0
    errors: list[str] = []
    for item in candidates:
        item["bytes"] = _size(item["path"])
        item["age_days"] = round(_age_days(item["path"], now), 2)
        if execute:
            try:
                _remove(item["path"], home)
                freed += item["bytes"]
                item["deleted"] = True
            except (OSError, ValueError) as exc:
                item["deleted"] = False
                errors.append(f"{item['path']}: {type(exc).__name__}")
    result = {
        "home": str(home),
        "dry_run": not execute,
        "older_than_days": older_than,
        "candidates": candidates,
        "reclaimable_bytes": sum(i["bytes"] for i in candidates),
        "freed_bytes": freed,
        "skipped": skipped,
        "errors": errors,
    }

    def human(value: dict[str, Any]) -> None:
        print_table(value["candidates"], ["kind", "path", "bytes", "age_days"], empty="nothing to clean")
        verb = "freed" if execute else "would free (run with --execute)"
        typer.echo(f"{verb}: {value['freed_bytes'] if execute else value['reclaimable_bytes']} bytes")
        for note in value["skipped"]:
            typer.echo(f"skipped: {note}", err=True)

    st.emit(result, human=human)
    finish(ExitCode.INFRA_OR_CONFIG if errors else ExitCode.OK)


# ------------------------------------------------------------------------------------------- version
def version(ctx: typer.Context, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    info: dict[str, Any] = {
        "cli": TOOL_VERSION,
        "capsule_schema": CAPSULE_SCHEMA,
        "python": sys.version.split()[0],
        "api_url": resolve_api_url(st.api_url),
        "api": None,
    }

    async def probe(client: BugCloneClient) -> str:
        return (await client.healthz()).build_version

    try:
        info["api"] = st.call(probe)
    except BugCloneAPIError as exc:
        info["api_error"] = exc.raw_code or "unreachable"
    st.emit(info)


# ------------------------------------------------------------------------------------------- profiles
profiles_app = typer.Typer(
    help="Run isolation profiles.", no_args_is_help=True, rich_markup_mode=None, add_completion=False
)


@profiles_app.command("list", help="List run profiles and what they guarantee.")
def profiles_list(ctx: typer.Context, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    rows = [
        {"profile": p.value, "name": p.value.replace("_", "-"), "description": d}
        for p, d in PROFILE_DESCRIPTIONS.items()
    ]
    st.emit({"items": rows}, human=lambda v: print_table(v["items"], ["name", "description"]))


# ------------------------------------------------------------------------------------------- mcp
mcp_app = typer.Typer(
    help="Model Context Protocol server.", no_args_is_help=True, rich_markup_mode=None, add_completion=False
)


@mcp_app.command("serve", help="Run the BugClone MCP server (stdio, or Streamable HTTP on loopback).")
def mcp_serve(
    ctx: typer.Context,
    transport: Annotated[str, typer.Option("--transport", help="stdio | http")] = "stdio",
    host: Annotated[str, typer.Option("--host")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", min=1, max=65535)] = 7462,
) -> None:
    st = get_state(ctx)
    if transport not in {"stdio", "http"}:
        raise typer.BadParameter("transport must be stdio or http")
    if not runtime.module_available("bugclone_mcp"):
        fail(
            "bugclone_mcp is not installed",
            exit_code=ExitCode.INFRA_OR_CONFIG,
            remediation="install the bugclone-mcp package (or `uv sync --all-packages` in a checkout)",
            code="BACKEND_UNAVAILABLE",
        )
    argv = runtime.python_argv("bugclone_mcp", "serve", "--transport", transport)
    if transport == "http":
        argv += ["--host", host, "--port", str(port)]
    extra = {"BUGCLONE_API_URL": resolve_api_url(st.api_url)}
    if st.token:
        extra["BUGCLONE_TOKEN"] = st.token  # passed via environment, never argv
    result = subprocess.run(argv, env=runtime.python_child_env(st.home, extra), check=False)
    finish(ExitCode.OK if result.returncode == 0 else ExitCode.INFRA_OR_CONFIG)
