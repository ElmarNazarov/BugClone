# SPDX-License-Identifier: Apache-2.0
"""Bug Capsules: local inspect/verify/extract, API capsule operations, replay and verify-fix."""

from __future__ import annotations

import dataclasses
import functools
import importlib
import inspect
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import anyio
import typer
from pydantic import BaseModel

from bugclone_capsule import CapsuleInspection, extract_capsule, inspect_capsule, verify_capsule
from bugclone_cli.commands.runs import _follow, _human_run, emit_outcome
from bugclone_cli.core import ExpectOpt, JsonFlag, sub_app
from bugclone_cli.exit_codes import Expect, apply_expect, outcome_name, status_exit_code, verdict_exit_code
from bugclone_cli.helpers import parse_enum, parse_run_profile
from bugclone_cli.state import CliState, fail, finish, get_state, print_table
from bugclone_domain.enums import CapsuleVariant, ExitCode, RunStatus
from bugclone_domain.errors import ValidationFailedError
from bugclone_sdk import BugCloneClient, SignatureCheck, SignatureVerificationUnavailable, SigningKeyOut
from bugclone_sdk.signing import load_signing_key, verify_capsule_signature

capsule_app = sub_app("Bug Capsules (.bcz): inspect/verify/extract locally; request/download/replay via the API.")

PathArg = Annotated[Path, typer.Argument(help="Capsule .bcz file (or an extracted directory for inspect/verify).")]
PublicKeyOpt = Annotated[
    Path | None, typer.Option("--public-key", exists=True, dir_okay=False, help="Ed25519 public key (PEM).")
]
RequireSigOpt = Annotated[bool, typer.Option("--require-signature", help="Fail when the capsule is unsigned.")]
ManifestHashOpt = Annotated[
    str | None, typer.Option("--manifest-hash", help="Expected manifest hash (e.g. from `capsule show`).")
]
TimeoutOpt = Annotated[float, typer.Option("--timeout", min=1, help="Seconds before giving up (exit 15).")]


# ------------------------------------------------------------------------------------------- local
def _render_inspection(report: CapsuleInspection) -> Callable[[Any], None]:
    def human(_: Any) -> None:
        state = "VALID" if report.valid else "INVALID"
        typer.echo(f"{report.path}: {state} ({report.format})")
        summary = report.summary()
        for key in ("capsule_id", "case_id", "run_id", "variant", "verdict", "manifest_hash", "archive_sha256"):
            if summary.get(key):
                typer.echo(f"  {key}: {summary[key]}")
        verification = summary.get("verification") or {}
        if verification:
            typer.echo(
                f"  verification: {verification.get('matched_replays')}/{verification.get('total_replays')} replays, "
                f"negative control {verification.get('negative_control')}"
            )
        typer.echo(f"  signed: {report.signed}; signature verified: {report.signature_verified}")
        typer.echo(f"  files: {len(report.files)}; executable: {', '.join(report.executable_files) or '-'}")
        for item in report.requirements:
            typer.echo(f"  requires: {item}")
        if report.issues:
            print_table([i.model_dump(mode="json") for i in report.issues], ["severity", "code", "path", "message"])

    return human


def _emit_inspection(st: CliState, report: CapsuleInspection) -> None:
    st.emit(report.summary(), human=_render_inspection(report))
    finish(ExitCode.OK if report.valid else ExitCode.DENIED)


def _ensure_exists(path: Path) -> None:
    if not path.exists():
        fail(f"{path} does not exist", exit_code=ExitCode.INFRA_OR_CONFIG)


@capsule_app.command("inspect", help="Inspect a capsule offline: layout, hashes, claims, privacy gate (no execution).")
def capsule_inspect(ctx: typer.Context, path: PathArg, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    _ensure_exists(path)
    _emit_inspection(st, inspect_capsule(path))


@capsule_app.command("verify", help="Verify integrity (and optionally the signature) of a capsule; exit 14 if invalid.")
def capsule_verify(
    ctx: typer.Context,
    path: PathArg,
    public_key: PublicKeyOpt = None,
    require_signature: RequireSigOpt = False,
    manifest_hash: ManifestHashOpt = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    _ensure_exists(path)
    report = verify_capsule(
        path,
        public_key_pem=public_key.read_bytes() if public_key else None,
        require_signature=require_signature,
        expected_manifest_hash=manifest_hash,
    )
    _emit_inspection(st, report)


@capsule_app.command("extract", help="Verify, then safely extract a .bcz into an empty directory.")
def capsule_extract(
    ctx: typer.Context,
    path: PathArg,
    dest: Annotated[Path, typer.Argument(help="Destination directory (absent or empty).")],
    public_key: PublicKeyOpt = None,
    require_signature: RequireSigOpt = False,
    manifest_hash: ManifestHashOpt = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    _ensure_exists(path)
    out = extract_capsule(
        path,
        dest,
        public_key_pem=public_key.read_bytes() if public_key else None,
        require_signature=require_signature,
        expected_manifest_hash=manifest_hash,
    )
    files = sorted(str(p.relative_to(out)).replace("\\", "/") for p in out.rglob("*") if p.is_file())
    st.emit(
        {"path": str(path), "destination": str(out), "files": files},
        human=lambda v: typer.echo(f"extracted {len(files)} files to {out}"),
    )


# ------------------------------------------------------------------------------------------- API
@capsule_app.command("show", help="Show a capsule record (status, manifest hash, artifact).")
def capsule_show(ctx: typer.Context, capsule_id: str, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_capsule(capsule_id)))


@capsule_app.command("manifest", help="Show a capsule manifest from the API.")
def capsule_manifest(ctx: typer.Context, capsule_id: str, json_: JsonFlag = False) -> None:
    st = get_state(ctx, json_)
    st.emit(st.call(lambda c: c.get_capsule_manifest(capsule_id)))


@capsule_app.command("signing-key", help="Show (and optionally pin to a file) the deployment's capsule signing key.")
def capsule_signing_key(
    ctx: typer.Context,
    output: Annotated[
        Path | None, typer.Option("--output", "-o", help="Write the key JSON here to verify capsules offline later.")
    ] = None,
    overwrite: Annotated[bool, typer.Option("--overwrite")] = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    if output is not None and output.exists() and not overwrite:
        fail(f"{output} exists; pass --overwrite to replace it", exit_code=ExitCode.INFRA_OR_CONFIG)
    key = st.call(lambda c: c.get_signing_key())
    try:
        load_signing_key(key)
    except SignatureVerificationUnavailable as exc:
        st.progress(f"fingerprint not re-checked locally: {exc.message}")
    except ValidationFailedError as exc:
        fail(
            f"the API served an inconsistent signing key: {exc.message}",
            exit_code=ExitCode.DENIED,
            code="INTEGRITY_ERROR",
        )
    if output is not None:
        output.write_text(key.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
        st.progress(f"signing key {key.key_id} written to {output}")

    def human(value: Any) -> None:
        typer.echo(f"key id: {value.key_id} ({value.algorithm})")
        typer.echo(value.public_key_pem.rstrip())

    st.emit(key, human=human)


def _signing_key_file(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        fail(f"cannot read the signing key file {path}", exit_code=ExitCode.INFRA_OR_CONFIG)


@capsule_app.command(
    "verify-signature",
    help="Verify a capsule manifest signature with the deployment's signing key (offline with --key); exit 14 if "
    "it does not verify.",
)
def capsule_verify_signature(
    ctx: typer.Context,
    target: Annotated[str, typer.Argument(help="A .bcz file / extracted directory, or a capsule id (API).")],
    key: Annotated[
        Path | None,
        typer.Option(
            "--key",
            exists=True,
            dir_okay=False,
            help="Pinned key: JSON from `capsule signing-key -o` or an Ed25519 PEM (default: fetched from the API).",
        ),
    ] = None,
    manifest_hash: ManifestHashOpt = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    pinned: str | SigningKeyOut | None = _signing_key_file(key) if key is not None else None
    path = Path(target)
    try:
        if path.exists():
            if pinned is None:
                pinned = st.call(lambda c: c.get_signing_key())
            check = verify_capsule_signature(path, pinned, expected_manifest_hash=manifest_hash)
        else:
            if manifest_hash is not None:
                fail(
                    "--manifest-hash applies to local capsules; the API's recorded hash is used for ids",
                    exit_code=ExitCode.INFRA_OR_CONFIG,
                )
            check = st.call(lambda c: c.verify_capsule_signature(target, key=pinned))
    except SignatureVerificationUnavailable as exc:
        fail(
            exc.message,
            exit_code=ExitCode.INFRA_OR_CONFIG,
            remediation=SignatureVerificationUnavailable.remediation,
            code="BACKEND_UNAVAILABLE",
        )
    except ValidationFailedError as exc:
        fail(exc.message, exit_code=ExitCode.DENIED, code="INTEGRITY_ERROR")
    _emit_signature(st, target, check)


def _emit_signature(st: CliState, target: str, check: SignatureCheck) -> None:
    def human(_: Any) -> None:
        typer.echo(f"{target}: {'SIGNATURE VERIFIED' if check.valid else 'NOT VERIFIED'} ({check.reason})")
        typer.echo(f"  {check.message}")
        typer.echo(f"  manifest hash: {check.manifest_hash}")
        typer.echo(f"  expected key: {check.expected_key_id}")

    st.emit({"target": target, **check.as_dict()}, human=human)
    finish(ExitCode.OK if check.valid else ExitCode.DENIED)


@capsule_app.command("request", help="Request a capsule for a run (may need a human export approval).")
def capsule_request(
    ctx: typer.Context,
    run_id: str,
    variant: Annotated[str | None, typer.Option("--variant", help="source-reference | source-included")] = None,
    include_source: Annotated[bool | None, typer.Option("--include-source/--no-include-source")] = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    capsule_variant = parse_enum(CapsuleVariant, variant, "capsule variant")
    capsule = st.call(lambda c: c.request_capsule(run_id, variant=capsule_variant, include_source=include_source))
    if capsule.pending_approval_id:
        st.progress(f"export needs approval: bugclone approval review {capsule.pending_approval_id}")
    st.emit(capsule)


@capsule_app.command("download", help="Download a ready capsule .bcz.")
def capsule_download(
    ctx: typer.Context,
    capsule_id: str,
    output: Annotated[Path, typer.Option("--output", "-o")],
    overwrite: Annotated[bool, typer.Option("--overwrite")] = False,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)

    async def run(c: BugCloneClient) -> tuple[Any, Path]:
        capsule = await c.get_capsule(capsule_id)
        return capsule, await c.download_capsule(capsule_id, output, overwrite=overwrite)

    capsule, path = st.call(run)
    report = verify_capsule(path, expected_manifest_hash=capsule.manifest_hash)
    if not report.valid:
        path.unlink(missing_ok=True)
        codes = sorted({i.code for i in report.errors})
        fail(
            f"downloaded capsule failed verification ({', '.join(codes)}); file removed",
            exit_code=ExitCode.DENIED,
            code="INTEGRITY_ERROR",
        )
    st.emit({"capsule_id": capsule_id, "path": str(path), "archive_sha256": report.archive_sha256, "valid": True})


@capsule_app.command("replay", help="Replay a stored capsule on the server (same as `bugclone replay <capsule-id>`).")
def capsule_replay(
    ctx: typer.Context,
    capsule_id: str,
    source: Annotated[str | None, typer.Option("--source", help="Approved source id.")] = None,
    repetitions: Annotated[int | None, typer.Option("--repetitions", min=1)] = None,
    profile: Annotated[str | None, typer.Option("--profile")] = None,
    no_wait: Annotated[bool, typer.Option("--no-wait", help="Return the run handle immediately.")] = False,
    timeout: TimeoutOpt = 3600.0,
    expect: ExpectOpt = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    _remote_replay(st, capsule_id, source, repetitions, profile, not no_wait, timeout, expect)


def _remote_replay(
    st: CliState,
    capsule_id: str,
    source: str | None,
    repetitions: int | None,
    profile: str | None,
    wait: bool,
    timeout: float,
    expect: Expect | None,
) -> None:
    run_profile = parse_run_profile(profile)

    async def run(c: BugCloneClient) -> Any:
        started = await c.replay_capsule(capsule_id, profile=run_profile, source_id=source, repetitions=repetitions)
        st.progress(f"replay run {started.id} {started.status.value}")
        return await _follow(st, c, started.id, timeout) if wait else started

    result = st.call(run)
    if wait:
        emit_outcome(st, result, expect)
    else:
        st.emit(result, human=_human_run)


# ------------------------------------------------------------------------------------------- replay
def _load_replay_fn() -> Callable[..., Any]:
    try:
        module = importlib.import_module("bugclone_orchestrator")
        fn = module.replay_capsule
    except (ImportError, AttributeError, OSError) as exc:
        fail(
            f"local replay needs bugclone_orchestrator.replay_capsule, which is not available ({type(exc).__name__})",
            exit_code=ExitCode.INFRA_OR_CONFIG,
            remediation="install the bugclone-orchestrator package (or `uv sync --all-packages` in a checkout); "
            "to replay on a server instead, pass the capsule id: bugclone replay <capsule-id>",
            code="BACKEND_UNAVAILABLE",
        )
    if not callable(fn):
        fail("bugclone_orchestrator.replay_capsule is not callable", exit_code=ExitCode.INFRA_OR_CONFIG)
    return fn  # type: ignore[no-any-return]


def _supported_kwargs(fn: Callable[..., Any], candidates: dict[str, Any]) -> dict[str, Any]:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    return {k: v for k, v in candidates.items() if v is not None and k in params}


def _to_dict(result: Any) -> dict[str, Any]:
    if isinstance(result, BaseModel):
        return result.model_dump(mode="json")
    if dataclasses.is_dataclass(result) and not isinstance(result, type):
        return dataclasses.asdict(result)
    if isinstance(result, dict):
        return result
    return {"result": str(result)}


def _find(data: dict[str, Any], key: str) -> Any:
    if data.get(key) is not None:
        return data[key]
    for nested in ("report", "run", "result", "verification"):
        inner = data.get(nested)
        if isinstance(inner, dict) and inner.get(key) is not None:
            return inner[key]
    return None


def local_replay_exit(result: dict[str, Any], expect: Expect | None) -> ExitCode:
    status = _find(result, "status")
    if status is not None:
        try:
            run_status = RunStatus(str(status).upper())
        except ValueError:
            run_status = None
        if run_status is not None and run_status != RunStatus.COMPLETED:
            return status_exit_code(run_status)
    verdict = _find(result, "verdict")
    try:
        code = verdict_exit_code(verdict)
    except ValueError:
        code = ExitCode.DIFFERENT_OR_UNKNOWN
    return apply_expect(code, expect)


#: Keyword arguments of ``replay_capsule`` that change what is replayed: refused (never dropped) when the
#: installed orchestrator does not accept them.
_REQUIRED_REPLAY_KWARGS = ("source", "allow_dependency_egress")


def replay(
    ctx: typer.Context,
    capsule: Annotated[
        str, typer.Argument(help="A .bcz file / extracted directory (local replay) or a capsule id (server).")
    ],
    repetitions: Annotated[int | None, typer.Option("--repetitions", min=1, help="Fresh replays (default 3).")] = None,
    profile: Annotated[str | None, typer.Option("--profile")] = None,
    source: Annotated[
        str | None,
        typer.Option(
            "--source",
            help="Local replay: directory with the application source (workspace-snapshot capsules without a "
            "source archive); server replay: approved source id.",
        ),
    ] = None,
    allow_dependency_egress: Annotated[
        bool,
        typer.Option(
            "--allow-dependency-egress",
            help="Local replay only: allow network access for dependency downloads while the application image is "
            "built (your explicit consent; the replay itself stays offline).",
        ),
    ] = False,
    work_dir: Annotated[Path | None, typer.Option("--work-dir", help="Local replay working directory.")] = None,
    public_key: PublicKeyOpt = None,
    require_signature: RequireSigOpt = False,
    timeout: TimeoutOpt = 3600.0,
    expect: ExpectOpt = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    path = Path(capsule)
    if not path.exists():
        if any(sep in capsule for sep in ("/", "\\")) or capsule.endswith(".bcz"):
            fail(f"{capsule} does not exist", exit_code=ExitCode.INFRA_OR_CONFIG)
        if allow_dependency_egress:
            fail(
                "--allow-dependency-egress applies to local replays only",
                exit_code=ExitCode.INFRA_OR_CONFIG,
                remediation="server replays get dependency egress only through a human-approved "
                "ENABLE_DEPENDENCY_EGRESS approval of the project",
            )
        _remote_replay(st, capsule, source, repetitions, profile, True, timeout, expect)
        return
    source_dir: Path | None = None
    if source is not None:
        source_dir = Path(source)
        if not source_dir.is_dir():
            fail(
                f"--source {source} is not a directory",
                exit_code=ExitCode.INFRA_OR_CONFIG,
                remediation="for a local replay pass the directory that holds the application source",
            )
    report = verify_capsule(
        path, public_key_pem=public_key.read_bytes() if public_key else None, require_signature=require_signature
    )
    if not report.valid:
        codes = sorted({i.code for i in report.errors})
        fail(
            f"capsule failed verification; refusing to replay ({', '.join(codes)})",
            exit_code=ExitCode.DENIED,
            code="INTEGRITY_ERROR",
            details={"issues": codes, "capsule": str(path)},
        )
    fn = _load_replay_fn()
    run_profile = parse_run_profile(profile)
    requested = {
        "source": source_dir.resolve() if source_dir is not None else None,
        "allow_dependency_egress": allow_dependency_egress or None,
    }
    kwargs = _supported_kwargs(
        fn,
        {
            "repetitions": repetitions,
            "profile": run_profile,
            "work_dir": work_dir,
            "home": st.home,
            "timeout": timeout,
            "timeout_seconds": timeout,
            "public_key_pem": public_key.read_bytes() if public_key else None,
            "require_signature": require_signature or None,
            "expected_manifest_hash": report.manifest_hash,
            **requested,
        },
    )
    unsupported = [name for name in _REQUIRED_REPLAY_KWARGS if requested[name] is not None and name not in kwargs]
    if unsupported:
        flags = ", ".join("--" + name.replace("_", "-") for name in unsupported)
        fail(
            f"the installed bugclone-orchestrator does not support {flags} for local replay",
            exit_code=ExitCode.INFRA_OR_CONFIG,
            remediation="upgrade bugclone-orchestrator (uv sync --all-packages in a checkout)",
            code="BACKEND_UNAVAILABLE",
        )
    if allow_dependency_egress:
        st.progress("dependency egress allowed for the image build of this replay (--allow-dependency-egress)")
    st.progress(f"replaying {path} locally (capsule {report.capsule_id}) ...")
    if inspect.iscoroutinefunction(fn):
        raw = anyio.run(functools.partial(fn, path, **kwargs))
    else:
        raw = fn(path, **kwargs)
        if inspect.isawaitable(raw):

            async def _await() -> Any:
                return await raw

            raw = anyio.run(_await)
    result = _to_dict(raw)
    code = local_replay_exit(result, expect)
    payload = {
        "capsule": str(path),
        "capsule_id": report.capsule_id,
        "mode": "local",
        "result": result,
        "outcome": outcome_name(local_replay_exit(result, None)),
        "expect": expect.value if expect else None,
        "exit_code": int(code),
    }

    def human(_: Any) -> None:
        verdict = _find(result, "verdict")
        typer.echo(
            f"replay of {report.capsule_id}: verdict {verdict or 'unknown'}; "
            f"outcome {payload['outcome']} (exit {int(code)})"
        )
        if result.get("source"):
            typer.echo(f"source: {result['source']} (verified: {bool(result.get('source_verified'))})")

    if result.get("blocked") or result.get("error_code"):
        reason = result.get("message") or result.get("error_code") or "replay blocked"
        st.progress(f"replay blocked: {reason}" if result.get("blocked") else f"replay failed: {reason}")
        if result.get("remediation"):
            st.progress(f"remediation: {result['remediation']}")
    st.emit(payload, human=human)
    finish(code)


def verify_fix(
    ctx: typer.Context,
    capsule: Annotated[str, typer.Argument(help="Capsule .bcz file (its id is read from the manifest) or capsule id.")],
    source: Annotated[str, typer.Option("--source", help="Approved patched source id.")],
    no_wait: Annotated[bool, typer.Option("--no-wait", help="Return the run handle immediately.")] = False,
    timeout: TimeoutOpt = 3600.0,
    expect: ExpectOpt = None,
    json_: JsonFlag = False,
) -> None:
    st = get_state(ctx, json_)
    capsule_id = capsule
    path = Path(capsule)
    if path.exists():
        report = verify_capsule(path)
        if not report.valid or not report.capsule_id:
            fail(
                "capsule failed verification ("
                + ", ".join(sorted({i.code for i in report.errors}) or ["NO_CAPSULE_ID"])
                + ")",
                exit_code=ExitCode.DENIED,
                code="INTEGRITY_ERROR",
            )
        capsule_id = report.capsule_id

    async def run(c: BugCloneClient) -> Any:
        started = await c.verify_fix(capsule_id, source)
        st.progress(f"verify-fix run {started.id} {started.status.value}")
        return started if no_wait else await _follow(st, c, started.id, timeout)

    result = st.call(run)
    if no_wait:
        st.emit(result, human=_human_run)
        return
    emit_outcome(st, result, expect)


def register(app: typer.Typer) -> None:
    app.add_typer(capsule_app, name="capsule")
    app.command("replay", help="Replay a capsule: locally from a .bcz (no API, no LLM) or on the server by id.")(replay)
    app.command("verify-fix", help="Verify an approved patched source against a capsule (0 only on a verified fix).")(
        verify_fix
    )
