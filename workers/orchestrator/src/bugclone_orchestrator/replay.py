# SPDX-License-Identifier: Apache-2.0
"""Capsule replay and fix verification (Master §7.7, §11, INTERFACES §3, FR-29..FR-31, T-18).

Replay: verify the capsule (hashes, optional signature, expected manifest hash), extract it into a
private jail, provision the application from the capsule's AppSpec (the launch template must match
it), then run the oracle N times on fresh database resets plus the negative control and aggregate
with ``bugclone_oracle.aggregate_verification``.

Fix verification: the same failing bundle must still fail on the bugged source, pass N times on the
patched source, and the negative control must pass on the patch; ``bugclone_oracle.fix_verdict``
decides. Missing hosts backends (Docker, runner image, approvals for build egress) produce honest
FAILED/blocked results with remediation; nothing reports success without the oracle.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import shutil
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from bugclone_capsule import PortabilityDocument, extract_capsule, read_portability, verify_capsule
from bugclone_capsule import ensure_valid as ensure_capsule_valid
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ApprovalType, ExitCode, FixVerdict, RunProfile, SandboxState, Verdict
from bugclone_domain.errors import (
    BackendUnavailableError,
    BugCloneError,
    IntegrityError,
    PolicyDeniedError,
    UnsupportedError,
    ValidationFailedError,
)
from bugclone_domain.ids import new_id
from bugclone_domain.models.app import ApprovedLaunchManifest, AppSpec, LaunchManifest, LeaseToken, RuntimeRef
from bugclone_domain.models.capsule import CapsuleManifest
from bugclone_domain.models.oracle import OracleResult, OracleSpec, ReferenceSignature, VerificationSummary
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_oracle import DefaultOracleEvaluator, aggregate_verification, explain_fix_verdict, is_strict_match
from bugclone_orchestrator.config import OrchestratorConfig
from bugclone_orchestrator.context import decode_value, encode_value
from bugclone_orchestrator.evaluation import NEGATIVE_ORACLE_FILE
from bugclone_orchestrator.logs import get_logger
from bugclone_orchestrator.metrics import WorkerMetrics
from bugclone_orchestrator.models import FixVerificationResult, ReplayResult
from bugclone_orchestrator.portability import check_prerequisites, summarize_missing
from bugclone_orchestrator.snapshots import cached_snapshot, extract_regular_files, resolve_app_dir, safe_member_parts
from bugclone_orchestrator.source_check import SOURCE_MISMATCH, SourceMismatchError, check_explicit_source
from bugclone_orchestrator.workflow.target import (
    BuildNeedsEgress,
    auth_declaration,
    compile_manifest,
    compile_oracle,
    is_postgres,
    make_evaluator,
    schema_sql_of,
)

log = get_logger("replay")
REMEDIATION_EGRESS = (
    "the application image build needs dependency downloads; re-run with allow_dependency_egress=True "
    "(CLI: approve ENABLE_DEPENDENCY_EGRESS on the server or replay there) or pre-build the images"
)
CAPSULE_FILES = ("app/", "fixtures/", "tests/", "evidence/", "reports/")


# ---------------------------------------------------------------------------------------- capsule
@dataclass
class CapsuleBundle:
    root: Path
    manifest: CapsuleManifest
    manifest_hash: str
    signature_verified: bool | None
    app_spec: AppSpec
    launch_template: LaunchManifest
    schema_sql: str
    fixture_sql: str
    negative_sql: str | None
    oracle: OracleSpec
    reference: ReferenceSignature | None
    source_lock: dict[str, Any] = field(default_factory=dict)
    portability: PortabilityDocument | None = None
    negative_oracle: OracleSpec | None = None  # a sequence negative control (tests/negative-control/oracle.json)

    @property
    def source_archive(self) -> Path | None:
        path = self.root / "app" / "source.tar.gz"
        return path if path.is_file() else None


def _read_text(root: Path, rel: str) -> str | None:
    path = root.joinpath(*rel.split("/"))
    return path.read_text(encoding="utf-8") if path.is_file() else None


def _yaml(root: Path, rel: str) -> Any:
    text = _read_text(root, rel)
    if text is None:
        raise IntegrityError("capsule file is missing", details={"file": rel})
    return yaml.safe_load(text)


def _copy_listed(src: Path, dest: Path, manifest: CapsuleManifest) -> None:
    """Copy only the files the manifest lists (plus manifest/checksums/README) into the jail."""
    names = {"manifest.json", "checksums.sha256", "README.md", *(f.path for f in manifest.files)}
    root = src.resolve()
    for name in sorted(names):
        parts = safe_member_parts(name)
        if parts is None:
            raise IntegrityError("capsule lists an unsafe path", details={"file": name[:120]})
        source = root.joinpath(*parts)
        if source.is_symlink() or not source.is_file():
            if name == "README.md":
                continue
            raise IntegrityError("capsule file is missing or not a regular file", details={"file": name[:120]})
        if root not in source.resolve().parents:
            raise IntegrityError("capsule file escapes the capsule directory", details={"file": name[:120]})
        target = dest.joinpath(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def verify_and_extract(
    path: Path,
    jail: Path,
    *,
    public_key_pem: bytes | None = None,
    require_signature: bool = False,
    expected_manifest_hash: str | None = None,
) -> tuple[Path, Any]:
    """Verify a ``.bcz`` (or a capsule directory) and extract it into ``jail/capsule``; nothing is executed."""
    path = Path(path)
    dest = jail / "capsule"
    if path.is_dir():
        report = ensure_capsule_valid(
            verify_capsule(
                path,
                public_key_pem=public_key_pem,
                require_signature=require_signature,
                expected_manifest_hash=expected_manifest_hash,
            )
        )
        assert report.manifest is not None
        dest.mkdir(parents=True, exist_ok=False)
        _copy_listed(path, dest, report.manifest)
        report = ensure_capsule_valid(
            verify_capsule(
                dest,
                public_key_pem=public_key_pem,
                require_signature=require_signature,
                expected_manifest_hash=expected_manifest_hash,
            )
        )
    elif path.is_file():
        report = ensure_capsule_valid(
            verify_capsule(
                path,
                public_key_pem=public_key_pem,
                require_signature=require_signature,
                expected_manifest_hash=expected_manifest_hash,
            )
        )
        extract_capsule(
            path,
            dest,
            public_key_pem=public_key_pem,
            require_signature=require_signature,
            expected_manifest_hash=expected_manifest_hash,
        )
    else:
        raise ValidationFailedError("capsule path does not exist")
    return dest, report


def is_device_capsule(root: Path) -> bool:
    """A device capsule (FP-18..20) carries ``app/device-target.json`` and replays through a device adapter."""
    return (root / "app" / "device-target.json").is_file()


def open_capsule(
    path: Path,
    jail: Path,
    *,
    public_key_pem: bytes | None = None,
    require_signature: bool = False,
    expected_manifest_hash: str | None = None,
) -> CapsuleBundle:
    """Verify and extract a ``.bcz`` (or a capsule directory) into ``jail``; nothing is executed."""
    dest, report = verify_and_extract(
        path,
        jail,
        public_key_pem=public_key_pem,
        require_signature=require_signature,
        expected_manifest_hash=expected_manifest_hash,
    )
    return parse_capsule(dest, report)


def parse_capsule(dest: Path, report: Any) -> CapsuleBundle:
    """The container capsule extracted at ``dest`` (device capsules replay through the device adapter)."""
    if is_device_capsule(dest):
        raise UnsupportedError(
            "this is a device capsule: it replays through the device adapter on a device host",
            details={
                "remediation": "python -m bugclone_orchestrator replay <capsule>.bcz --device-builds <build root> "
                "on a host with the capsule's device prerequisites"
            },
        )
    manifest = report.manifest
    assert manifest is not None
    app_spec = AppSpec.model_validate(_yaml(dest, "app/resolved-appspec.yaml"))
    template_raw = _yaml(dest, "app/launch-template.yaml")
    launch = LaunchManifest.model_validate(template_raw)
    oracle = OracleSpec.model_validate(_yaml(dest, "tests/oracle.yaml"))
    reference_text = _read_text(dest, "evidence/normalized-reference.json")
    reference = ReferenceSignature.model_validate_json(reference_text) if reference_text else None
    lock_text = _read_text(dest, "app/source.lock.json")
    lock = json.loads(lock_text) if lock_text else {}
    if content_hash(app_spec) != launch.app_spec_hash:
        raise IntegrityError("the launch template was not compiled from the capsule's AppSpec")
    return CapsuleBundle(
        root=dest,
        manifest=manifest,
        manifest_hash=report.manifest_hash or manifest.manifest_hash(),
        signature_verified=report.signature_verified,
        app_spec=app_spec,
        launch_template=launch,
        schema_sql=_read_text(dest, "fixtures/schema.sql") or "",
        fixture_sql=_read_text(dest, "fixtures/synthetic-data.sql") or "",
        negative_sql=_read_text(dest, "tests/negative-control/synthetic-data.sql"),
        oracle=oracle,
        reference=reference,
        source_lock=lock if isinstance(lock, dict) else {},
        portability=read_portability(dest),
        negative_oracle=_negative_oracle(dest),
    )


def _negative_oracle(root: Path) -> OracleSpec | None:
    text = _read_text(root, f"tests/negative-control/{NEGATIVE_ORACLE_FILE}")
    if text is None:
        return None
    try:
        return OracleSpec.model_validate_json(text)
    except ValueError as exc:
        raise IntegrityError("the capsule's negative-control oracle is invalid") from exc


def directory_digest(root: Path) -> str:
    """Deterministic digest of the regular files below ``root`` (identifies a local source tree)."""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(root).as_posix()
        if rel.startswith((".git/", ".bugclone/")) or "/__pycache__/" in f"/{rel}":
            continue
        digest.update(rel.encode("utf-8") + b"\0")
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        digest.update(b"\0")
    return digest.hexdigest()


def _patched_app_dir(root: Path, subdir: Any) -> Path:
    if not root.is_dir():
        raise ValidationFailedError("patched source directory does not exist")
    if isinstance(subdir, str) and subdir and (root / subdir).is_dir():
        return resolve_app_dir(root, subdir)
    return root


def resolve_source(
    bundle: CapsuleBundle, source: Path | None, *, home: Path, jail: Path
) -> tuple[Path | None, str, bool]:
    """``(app_dir, description, verified)`` for the capsule's bugged source.

    Precedence: an explicit directory; the capsule's own source archive (SOURCE_INCLUDED); the
    snapshot cache of this BugClone home (``{home}/snapshots/<sha256>``, verified by digest).
    An explicit directory that is not the recorded revision raises :class:`SourceMismatchError`
    before anything runs (see :mod:`bugclone_orchestrator.source_check`).
    """
    subdir = bundle.source_lock.get("subdir") if isinstance(bundle.source_lock.get("subdir"), str) else None
    if source is not None:
        root = Path(source)
        if not root.is_dir():
            raise ValidationFailedError("source directory does not exist")
        if subdir:
            candidate = resolve_app_dir(root, subdir) if (root / subdir).is_dir() else root
        else:
            candidate = root
        content = bundle.source_lock.get("content_sha256")
        check = check_explicit_source(
            root,
            candidate,
            commit=bundle.manifest.source.commit,
            content_sha256=content if isinstance(content, str) else None,
        )
        return candidate, "explicit-directory", check.verified
    archive = bundle.source_archive
    if archive is not None:
        target = jail / "source"
        extract_regular_files(archive, target)
        return target, "capsule-source-archive", True
    sha = bundle.manifest.source.snapshot_sha256
    if sha:
        cached = cached_snapshot(home, sha)
        if cached is not None:
            return resolve_app_dir(cached, subdir), "snapshot-cache", True
    return None, "unavailable", False


# ---------------------------------------------------------------------------------------- runtime
REPLAY_WORKER_ID = "replay-local"
_WORKER_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.")


def replay_worker_id() -> str:
    """The id that labels standalone replay sandboxes and leases: ``BUGCLONE_WORKER_ID`` when set (so
    a host's worker and its replays are told apart), else ``replay-local``. Characters outside
    ``[A-Za-z0-9._-]`` become ``_`` (the id is a Docker label value and a lease holder)."""
    raw = (os.environ.get("BUGCLONE_WORKER_ID") or "").strip()
    if not raw:
        return REPLAY_WORKER_ID
    return "".join(ch if ch in _WORKER_ID_CHARS else "_" for ch in raw)[:63]


class StandaloneContext:
    """What the evaluator needs outside the worker: the oracle, metrics and pass-through activities."""

    def __init__(self, home: Path, config: OrchestratorConfig | None = None) -> None:
        self.home = home
        self.config = config or OrchestratorConfig.from_env()
        self.oracle = DefaultOracleEvaluator()
        self.metrics = WorkerMetrics()

    async def activity(
        self,
        run_id: str | None,
        logical_key: str,
        fn: Callable[[], Awaitable[Any]],
        *,
        result_type: Any = None,
        **_: Any,
    ) -> Any:
        return decode_value(encode_value(await fn()), result_type)


Acquire = Callable[[ApprovedLaunchManifest, Path], Awaitable[RuntimeRef]]
Release = Callable[[str], Awaitable[None]]
Grants = Callable[[AppSpec], Awaitable[set[ApprovalType]]]


@dataclass
class ReplayRuntime:
    """Sandbox access for one replay (standalone: the runner directly; worker: SandboxManager)."""

    ctx: Any
    run_id: str
    runner: Any
    acquire: Acquire
    release: Release
    grants: Grants
    checkpoint: Callable[[], Awaitable[None]] | None = None
    on_ready: Callable[[], Awaitable[None]] | None = None
    record: bool = False


def static_grants(granted: set[ApprovalType]) -> Grants:
    async def grants(_app: AppSpec) -> set[ApprovalType]:
        return set(granted)

    return grants


def standalone_runtime(
    ctx: StandaloneContext, runner: Any, run_id: str, granted: set[ApprovalType] | None = None
) -> ReplayRuntime:
    async def acquire(approved: ApprovedLaunchManifest, snapshot_dir: Path) -> RuntimeRef:
        ttl = approved.manifest.runtime.ttl_seconds
        lease = LeaseToken(
            lease_id=new_id(), holder=replay_worker_id(), expires_at=datetime.now(UTC) + timedelta(seconds=ttl)
        )
        try:
            ref: RuntimeRef = await runner.provision(approved, lease, snapshot_dir=snapshot_dir)
        except ValidationFailedError as exc:
            m = approved.manifest
            if (exc.details or {}).get("build_network") == "none" and not m.build_egress_allowed:
                services = sorted(s.name for s in m.services if s.build_context_ref)
                raise BuildNeedsEgress(services, m.app_spec_hash) from exc
            raise
        if ref.status != SandboxState.READY:
            await runner.cleanup(ref.runtime_id, "unhealthy")
            raise BackendUnavailableError(
                "the application did not become healthy in the sandbox",
                details={"remediation": "check the service health checks and the sandbox logs"},
            )
        return ref

    async def release(runtime_id: str) -> None:
        with contextlib.suppress(Exception):
            await asyncio.shield(runner.cleanup(runtime_id, "replay_finished"))

    return ReplayRuntime(
        ctx=ctx,
        run_id=run_id,
        runner=runner,
        acquire=acquire,
        release=release,
        grants=static_grants(granted or set()),
    )


def replay_app(app: AppSpec, profile: RunProfile | None) -> AppSpec:
    if profile is None or app.runtime.profile == profile:
        return app
    return app.model_copy(update={"runtime": app.runtime.model_copy(update={"profile": profile})})


async def run_bundle(
    rt: ReplayRuntime,
    bundle: CapsuleBundle,
    *,
    app: AppSpec,
    app_dir: Path,
    project_id: str,
    policy: ProjectPolicy,
    repetitions: int,
    key_prefix: str,
    with_negative: bool,
    schema_sql: str | None = None,
    event_plans: dict[str, Any] | None = None,
) -> tuple[list[OracleResult], OracleResult | None]:
    """Provision ``app`` from ``app_dir`` and run the capsule's failing bundle ``repetitions`` times
    (fresh reset + load each time), then the negative control when requested."""
    granted = await rt.grants(app)
    manifest = compile_manifest(
        rt.ctx,
        app=app,
        project_id=project_id,
        run_id=rt.run_id,
        policy=policy,
        granted=granted,
        fault_proxies=bundle.oracle.fault_proxies,
    )
    approved = ApprovedLaunchManifest(manifest=manifest, approval_id=None, scope_hash=bundle.manifest_hash)
    ref = await rt.acquire(approved, app_dir)
    try:
        if rt.on_ready is not None:
            await rt.on_ready()
        db_service = app.database_service if is_postgres(app) else None
        oracle = compile_oracle(bundle.oracle)
        auth = await asyncio.to_thread(auth_declaration, app_dir, app)
        evaluator = make_evaluator(
            rt.ctx,
            run_id=rt.run_id,
            runner=rt.runner,
            ref=ref,
            oracle=oracle,
            schema_sql=(schema_sql or bundle.schema_sql) if db_service else None,
            dataset_schema=None,
            db_service=db_service,
            checkpoint=rt.checkpoint,
            record=rt.record,
            auth=auth,
            event_plans=event_plans,
        )
        fixture_hash = bundle.manifest.fixture_hash or content_hash(bundle.fixture_sql)
        results: list[OracleResult] = []
        for index in range(1, repetitions + 1):
            rec = await evaluator.evaluate(
                key=f"{key_prefix}:replay:{index}:{fixture_hash}",
                fixture=None,
                fixture_sql=bundle.fixture_sql,
                candidate_hash=fixture_hash,
                reference=bundle.reference,
                run_index=index,
            )
            if rec.result is None:
                raise ValidationFailedError(
                    "the capsule dataset did not load into the application database",
                    details={"error_class": rec.load_error},
                )
            results.append(rec.result)
        negative: OracleResult | None = None
        if with_negative and bundle.negative_sql:
            neg_hash = content_hash(bundle.negative_sql)
            negative_evaluator = evaluator
            if bundle.negative_oracle is not None:
                compiled = compile_oracle(bundle.negative_oracle)
                negative_evaluator = evaluator.with_oracle(compiled.spec, compiled.executable)
            rec = await negative_evaluator.evaluate(
                key=f"{key_prefix}:negative:{neg_hash}",
                fixture=None,
                fixture_sql=bundle.negative_sql,
                candidate_hash=neg_hash,
                reference=bundle.reference,
                run_index=repetitions + 1,
                negative=True,
            )
            negative = rec.result
        return results, negative
    finally:
        await rt.release(ref.runtime_id)


def replay_policy(profile: RunProfile) -> ProjectPolicy:
    return ProjectPolicy(default_profile=RunProfile.LOCAL_TRUSTED, allowed_profiles=[profile])


def summarize_replay(
    bundle: CapsuleBundle, results: list[OracleResult], negative: OracleResult | None, repetitions: int
) -> VerificationSummary:
    return aggregate_verification(
        results,
        negative,
        required=repetitions,
        has_reference=bundle.reference is not None,
        symptom_only=bundle.oracle.symptom_only,
    )


def baseline_fails(results: list[OracleResult]) -> bool | None:
    """True when every baseline run matched strictly, False when any run passed, else unknown."""
    if not results:
        return None
    if all(is_strict_match(r) for r in results):
        return True
    if any(r.outcome.value == "PASS" for r in results):
        return False
    return None


# ---------------------------------------------------------------------------------------- public API
def _resolve_home(home: Path | None) -> Path:
    if home is not None:
        return Path(home)
    env = os.environ.get("BUGCLONE_HOME")
    return Path(env) if env else Path.home() / ".bugclone"


def _default_runner(home: Path) -> Any:
    from bugclone_api.settings import Settings
    from bugclone_orchestrator.offline_build import FailFastOfflineDocker
    from bugclone_runner import DockerRunner

    settings = Settings(home=home)
    return DockerRunner(
        home=home,
        executor_id=replay_worker_id(),
        runner_image=settings.runner_image,
        browser_image=settings.browser_image,
        docker=FailFastOfflineDocker(),
    )


@contextlib.contextmanager
def _work_dir(work_dir: Path | None, home: Path) -> Any:
    if work_dir is not None:
        root = Path(work_dir) / f"replay-{new_id()}"
        root.mkdir(parents=True, exist_ok=False)
        try:
            yield root
        finally:
            shutil.rmtree(root, ignore_errors=True)
        return
    root = home / "tmp" / f"replay-{new_id()}"
    root.mkdir(parents=True, exist_ok=False)
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _failure(cls: type[Any], exc: BaseException, **base: Any) -> Any:
    if isinstance(exc, BuildNeedsEgress):
        return cls(
            status="FAILED",
            blocked=True,
            error_code="APPROVAL_REQUIRED",
            message=str(exc),
            remediation=REMEDIATION_EGRESS,
            exit_code=int(ExitCode.INFRA_OR_CONFIG),
            **base,
        )
    if isinstance(exc, IntegrityError):
        return cls(
            status="POLICY_DENIED",
            error_code="INTEGRITY_ERROR",
            message=exc.message,
            reasons=[str(v) for v in (exc.details or {}).get("issues", [])],
            exit_code=int(ExitCode.DENIED),
            **base,
        )
    if isinstance(exc, SourceMismatchError):
        return cls(
            status="POLICY_DENIED",
            error_code=SOURCE_MISMATCH,
            message=exc.message,
            reasons=[exc.message],
            remediation=(exc.details or {}).get("remediation"),
            exit_code=int(ExitCode.DENIED),
            **base,
        )
    if isinstance(exc, PolicyDeniedError):
        return cls(
            status="POLICY_DENIED",
            error_code=exc.code.value if exc.code else "POLICY_DENIED",
            message=exc.message,
            remediation=(exc.details or {}).get("remediation"),
            exit_code=int(ExitCode.DENIED),
            **base,
        )
    if isinstance(exc, TimeoutError):
        return cls(
            status="CANCELLED",
            error_code="TIMEOUT",
            message="replay exceeded its time limit",
            exit_code=int(ExitCode.TIMEOUT_OR_CANCELLED),
            **base,
        )
    if isinstance(exc, BackendUnavailableError | UnsupportedError):
        details = exc.details or {}
        return cls(
            status="FAILED",
            blocked=True,
            error_code=exc.code.value if exc.code else "BACKEND_UNAVAILABLE",
            message=exc.message,
            remediation=details.get("remediation") or "start Docker and build the runner image (just images)",
            exit_code=int(ExitCode.INFRA_OR_CONFIG),
            **base,
        )
    if isinstance(exc, BugCloneError):
        return cls(
            status="FAILED",
            error_code=exc.code.value if exc.code else "ERROR",
            message=exc.message,
            remediation=(exc.details or {}).get("remediation"),
            exit_code=int(ExitCode.INFRA_OR_CONFIG),
            **base,
        )
    return cls(
        status="FAILED",
        error_code="INTERNAL",
        message=f"{type(exc).__name__}",
        exit_code=int(ExitCode.INFRA_OR_CONFIG),
        **base,
    )


def _replay_exit(verdict: Verdict) -> int:
    if verdict == Verdict.VERIFIED_REPRODUCTION:
        return int(ExitCode.DEFECT_REPRODUCED)
    if verdict == Verdict.NO_REPRODUCTION:
        return int(ExitCode.PASSED_WHERE_FAILURE_EXPECTED)
    return int(ExitCode.DIFFERENT_OR_UNKNOWN)


def _fix_exit(verdict: FixVerdict) -> int:
    if verdict == FixVerdict.VERIFIED_ON_PATCH:
        return int(ExitCode.OK)
    if verdict == FixVerdict.REGRESSION_FOUND:
        return int(ExitCode.DEFECT_REPRODUCED)
    return int(ExitCode.DIFFERENT_OR_UNKNOWN)


async def _with_timeout(coro: Awaitable[Any], timeout_seconds: float | None) -> Any:
    if timeout_seconds is None or timeout_seconds <= 0:
        return await coro
    async with asyncio.timeout(timeout_seconds):
        return await coro


async def replay_capsule(
    path: Path,
    *,
    repetitions: int | None = None,
    profile: RunProfile | None = None,
    work_dir: Path | None = None,
    home: Path | None = None,
    timeout_seconds: float | None = None,
    public_key_pem: bytes | None = None,
    require_signature: bool = False,
    expected_manifest_hash: str | None = None,
    source: Path | None = None,
    allow_dependency_egress: bool = False,
    runner: Any | None = None,
    device_builds: Path | None = None,
    device_adapter_factory: Any | None = None,
) -> ReplayResult:
    """Replay a capsule locally (``.bcz`` or directory). Never raises for replay outcomes.

    A device capsule (FP-18..20) replays through the device adapter on this host against the pinned builds under
    ``device_builds`` (default: ``BUGCLONE_ORCHESTRATOR_DEVICE_BUILDS_DIR`` or ``{home}/device-builds``)."""
    started = time.monotonic()
    home_dir = _resolve_home(home)
    base: dict[str, Any] = {}
    with _work_dir(work_dir, home_dir) as jail:
        try:
            dest, report = await asyncio.to_thread(
                verify_and_extract,
                Path(path),
                jail,
                public_key_pem=public_key_pem,
                require_signature=require_signature,
                expected_manifest_hash=expected_manifest_hash,
            )
            if is_device_capsule(dest):
                from bugclone_orchestrator.device_replay import replay_device_capsule

                device_result: ReplayResult = await _with_timeout(
                    replay_device_capsule(
                        dest,
                        report,
                        jail=jail,
                        home=home_dir,
                        device_builds=device_builds,
                        repetitions=repetitions,
                        adapter_factory=device_adapter_factory,
                        started=started,
                    ),
                    timeout_seconds,
                )
                return device_result
            bundle = await asyncio.to_thread(parse_capsule, dest, report)
            base = {
                "capsule_id": bundle.manifest.capsule_id,
                "manifest_hash": bundle.manifest_hash,
                "capsule_verdict": bundle.manifest.verdict,
                "signature_verified": bundle.signature_verified,
            }
            app_dir, source_desc, verified = await asyncio.to_thread(
                resolve_source, bundle, source, home=home_dir, jail=jail
            )
            base.update(source=source_desc, source_verified=verified)
            if app_dir is None:
                return ReplayResult(
                    status="FAILED",
                    blocked=True,
                    error_code="SOURCE_REQUIRED",
                    message="the capsule references its source; an authorized checkout is required",
                    remediation="pass source=<checkout of the recorded commit> (CLI: --source) or replay on the "
                    "BugClone host that holds the snapshot",
                    duration_ms=int((time.monotonic() - started) * 1000),
                    **base,
                )
            reps = max(repetitions or bundle.oracle.repetitions, 3)
            ctx = StandaloneContext(home_dir)
            granted = {ApprovalType.ENABLE_DEPENDENCY_EGRESS} if allow_dependency_egress else set()
            the_runner = runner or _default_runner(home_dir)
            rt = standalone_runtime(ctx, the_runner, f"replay-{new_id()}", granted)
            app = replay_app(bundle.app_spec, profile)
            prerequisites = None
            if bundle.portability is not None:
                prerequisites = await check_prerequisites(
                    bundle.portability,
                    root=bundle.root,
                    app=bundle.app_spec,
                    app_dir=app_dir,
                    manifest_snapshot=bundle.manifest.source.snapshot_sha256,
                    source_verified=verified,
                    runner=the_runner,
                    profile=app.runtime.profile,
                )
                base.update(prerequisites=prerequisites.checks, limitations=prerequisites.limitations)
                missing = prerequisites.missing
                if missing:
                    remediation = "; ".join(dict.fromkeys(c.remediation for c in missing if c.remediation))
                    return ReplayResult(
                        status="FAILED",
                        blocked=True,
                        error_code="PREREQUISITES_MISSING",
                        message=f"{len(missing)} capsule prerequisite(s) are missing on this host",
                        reasons=[summarize_missing(missing)],
                        remediation=remediation or None,
                        duration_ms=int((time.monotonic() - started) * 1000),
                        **base,
                    )
            results, negative = await _with_timeout(
                run_bundle(
                    rt,
                    bundle,
                    app=app,
                    app_dir=app_dir,
                    project_id=bundle.launch_template.project_id,
                    policy=replay_policy(app.runtime.profile),
                    repetitions=reps,
                    key_prefix="replay",
                    with_negative=True,
                    event_plans=prerequisites.event_plans if prerequisites is not None else None,
                ),
                timeout_seconds,
            )
            summary = summarize_replay(bundle, results, negative, reps)
            return ReplayResult(
                status="COMPLETED",
                verdict=summary.verdict,
                repetitions=reps,
                verification=summary,
                results=results,
                negative_control=negative,
                matches_capsule=summary.verdict == bundle.manifest.verdict,
                reasons=summary.reasons,
                exit_code=_replay_exit(summary.verdict),
                duration_ms=int((time.monotonic() - started) * 1000),
                **base,
            )
        except (BugCloneError, BuildNeedsEgress, TimeoutError) as exc:
            log.info("replay did not complete", extra={"error": type(exc).__name__})
            result: ReplayResult = _failure(ReplayResult, exc, **base)
            return result.model_copy(update={"duration_ms": int((time.monotonic() - started) * 1000)})


async def verify_fix_capsule(
    path: Path,
    *,
    source: Path,
    repetitions: int | None = None,
    profile: RunProfile | None = None,
    work_dir: Path | None = None,
    home: Path | None = None,
    timeout_seconds: float | None = None,
    public_key_pem: bytes | None = None,
    require_signature: bool = False,
    expected_manifest_hash: str | None = None,
    baseline_source: Path | None = None,
    allow_dependency_egress: bool = False,
    runner: Any | None = None,
) -> FixVerificationResult:
    """Run the capsule's failing bundle on the bugged baseline and on the patched ``source``."""
    from bugclone_orchestrator.workflow.inputs import inspect_app

    started = time.monotonic()
    home_dir = _resolve_home(home)
    base: dict[str, Any] = {}
    with _work_dir(work_dir, home_dir) as jail:
        try:
            bundle = await asyncio.to_thread(
                open_capsule,
                Path(path),
                jail,
                public_key_pem=public_key_pem,
                require_signature=require_signature,
                expected_manifest_hash=expected_manifest_hash,
            )
            base = {
                "capsule_id": bundle.manifest.capsule_id,
                "manifest_hash": bundle.manifest_hash,
                "capsule_verdict": bundle.manifest.verdict,
                "signature_verified": bundle.signature_verified,
            }
            patched_dir = await asyncio.to_thread(_patched_app_dir, Path(source), bundle.source_lock.get("subdir"))
            baseline_dir, source_desc, verified = await asyncio.to_thread(
                resolve_source, bundle, baseline_source, home=home_dir, jail=jail
            )
            base.update(source=source_desc, source_verified=verified)
            reps = max(repetitions or bundle.oracle.repetitions, 3)
            ctx = StandaloneContext(home_dir)
            run_runner = runner or _default_runner(home_dir)
            granted = {ApprovalType.ENABLE_DEPENDENCY_EGRESS} if allow_dependency_egress else set()
            outcome = await _with_timeout(
                _verify_fix(
                    ctx,
                    run_runner,
                    bundle,
                    baseline_dir=baseline_dir,
                    patched_dir=patched_dir,
                    profile=profile,
                    granted=granted,
                    repetitions=reps,
                    inspect=inspect_app,
                ),
                timeout_seconds,
            )
            return FixVerificationResult(
                status="COMPLETED",
                exit_code=_fix_exit(outcome["verdict"]),
                duration_ms=int((time.monotonic() - started) * 1000),
                **outcome,
                **base,
            )
        except (BugCloneError, BuildNeedsEgress, TimeoutError) as exc:
            log.info("fix verification did not complete", extra={"error": type(exc).__name__})
            result: FixVerificationResult = _failure(FixVerificationResult, exc, **base)
            return result.model_copy(update={"duration_ms": int((time.monotonic() - started) * 1000)})


async def _verify_fix(
    ctx: Any,
    runner: Any,
    bundle: CapsuleBundle,
    *,
    baseline_dir: Path | None,
    patched_dir: Path,
    profile: RunProfile | None,
    granted: set[ApprovalType],
    repetitions: int,
    inspect: Any,
    runtime_factory: Callable[[str], ReplayRuntime] | None = None,
    policy: ProjectPolicy | None = None,
) -> dict[str, Any]:
    def runtime(label: str) -> ReplayRuntime:
        if runtime_factory is not None:
            return runtime_factory(label)
        return standalone_runtime(ctx, runner, f"fix-{label}-{new_id()}", granted)

    limitations: list[str] = []
    baseline: list[OracleResult] = []
    still_fails: bool | None = None
    project_id = bundle.launch_template.project_id
    if baseline_dir is not None:
        app = replay_app(bundle.app_spec, profile)
        baseline, _ = await run_bundle(
            runtime("baseline"),
            bundle,
            app=app,
            app_dir=baseline_dir,
            project_id=project_id,
            policy=policy or replay_policy(app.runtime.profile),
            repetitions=1,
            key_prefix="fix:baseline",
            with_negative=False,
        )
        still_fails = baseline_fails(baseline)
    else:
        limitations.append("the bugged baseline source is not available; the baseline was not re-checked")
    patched_app = await inspect(
        patched_dir,
        source_id="patched",
        commit=None,
        snapshot_sha256=await asyncio.to_thread(directory_digest, patched_dir),
        adapter_id=bundle.app_spec.adapter,
        profile=profile or bundle.app_spec.runtime.profile,
    )
    patched_schema = schema_sql_of(patched_app, patched_dir) or bundle.schema_sql
    on_patch, control = await run_bundle(
        runtime("patch"),
        bundle,
        app=patched_app,
        app_dir=patched_dir,
        project_id=project_id,
        policy=policy or replay_policy(patched_app.runtime.profile),
        repetitions=repetitions,
        key_prefix="fix:patch",
        with_negative=True,
        schema_sql=patched_schema,
    )
    if bundle.negative_sql is None:
        limitations.append("the capsule has no negative-control dataset; the patch control was not run")
    verdict, reasons = explain_fix_verdict(on_patch, control, still_fails)
    return {
        "verdict": verdict,
        "reasons": reasons,
        "baseline_still_fails": still_fails,
        "baseline": baseline,
        "on_patch": on_patch,
        "patch_control": control,
        "repetitions": repetitions,
        "limitations": limitations,
    }


__all__ = [
    "CapsuleBundle",
    "ReplayRuntime",
    "StandaloneContext",
    "baseline_fails",
    "directory_digest",
    "is_device_capsule",
    "open_capsule",
    "parse_capsule",
    "replay_capsule",
    "resolve_source",
    "run_bundle",
    "summarize_replay",
    "verify_and_extract",
    "verify_fix_capsule",
]
