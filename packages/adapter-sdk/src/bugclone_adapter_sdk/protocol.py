# SPDX-License-Identifier: Apache-2.0
"""AdapterProtocol v1 (§19.4, FP-01): manifest checks, lifecycle contract and lifecycle driver.

Lifecycle: ``discover/validate -> prepare -> reset -> run/inspect -> collect sanitized evidence ->
cleanup``. Prepare must be reversible and cleanup idempotent. The :func:`run_lifecycle` driver
enforces the ordering, timeouts, cancellation, bounded retries (with a reset between attempts),
partial-prepare rollback and always-run (shielded) cleanup, and turns every failure into a typed
:class:`~bugclone_domain.models.platform.LifecycleError`.

Every adapter kind (app, datastore, dependency, device, ...) shares this protocol; kind-specific
operations (e.g. :class:`bugclone_domain.protocols.AppAdapter.inspect`) run as the lifecycle body.
"""

from __future__ import annotations

import asyncio
import platform
import shutil
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Generic, Protocol, TypeVar, runtime_checkable

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from bugclone_adapter_sdk.errors import AdapterLifecycleError, LifecycleErrorCode
from bugclone_adapter_sdk.secrets import redact
from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport, LifecycleError
from bugclone_domain.version import ADAPTER_PROTOCOL, TOOL_VERSION

T = TypeVar("T")

PROTOCOL_VERSION = ADAPTER_PROTOCOL
DEFAULT_STAGE_TIMEOUT_S = 120.0
CLEANUP_TIMEOUT_S = 60.0


class LifecycleStage(StrEnum):
    DISCOVER = "discover"
    VALIDATE = "validate"
    PREPARE = "prepare"
    RESET = "reset"
    RUN = "run"
    INSPECT = "inspect"
    COLLECT = "collect"
    CLEANUP = "cleanup"


class AdapterContext(BaseModel):
    """What the trusted caller grants an adapter for one lifecycle execution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str | None = None
    work_dir: str | None = None
    granted_capabilities: frozenset[str] = Field(default_factory=frozenset)
    host_features: frozenset[str] | None = Field(
        default=None, description="Detected host features; None means detect_host_features()"
    )
    tool_version: str = TOOL_VERSION
    attempt: int = Field(default=1, ge=1)


class StageRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: LifecycleStage
    ok: bool
    duration_ms: int = 0
    attempt: int = 1
    error: LifecycleError | None = None


@dataclass
class LifecycleOutcome(Generic[T]):
    """Result of :func:`run_lifecycle`. ``value`` is set only when ``ok``."""

    adapter: str
    ok: bool
    value: T | None = None
    error: LifecycleError | None = None
    attempts: int = 0
    stages: list[StageRecord] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    cleanup_ok: bool = True

    def stage_names(self) -> list[str]:
        return [s.stage.value for s in self.stages]


@runtime_checkable
class LifecycleAdapter(Protocol):
    """Common lifecycle every BugClone adapter implements (directly or via :class:`AdapterBase`)."""

    manifest: AdapterManifest

    async def validate(self, context: AdapterContext) -> list[CapabilityReport]: ...

    async def prepare(self, context: AdapterContext) -> None: ...

    async def reset(self, context: AdapterContext) -> None: ...

    async def collect(self, context: AdapterContext) -> dict[str, Any]: ...

    async def cleanup(self, context: AdapterContext) -> None: ...


class AdapterBase:
    """Default lifecycle implementation for adapters without external resources.

    ``prepare`` / ``reset`` / ``cleanup`` are no-ops (trivially reversible and idempotent);
    ``validate`` reports manifest compatibility and host requirements.
    """

    manifest: AdapterManifest

    async def validate(self, context: AdapterContext) -> list[CapabilityReport]:
        return manifest_capability_reports(self.manifest, context)

    async def prepare(self, context: AdapterContext) -> None:
        return None

    async def reset(self, context: AdapterContext) -> None:
        return None

    async def collect(self, context: AdapterContext) -> dict[str, Any]:
        return {}

    async def cleanup(self, context: AdapterContext) -> None:
        return None


# ------------------------------------------------------------------------------------------ checks
def parse_manifest(data: dict[str, Any], *, source: str = "adapter manifest") -> AdapterManifest:
    """Validate a raw manifest mapping. Unknown fields / wrong protocol -> ``schema_mismatch``."""
    try:
        return AdapterManifest.model_validate(data)
    except ValidationError as exc:
        raise AdapterLifecycleError("schema_mismatch", f"{source}: {describe_validation_error(exc)}") from None


def describe_validation_error(exc: ValidationError, *, limit: int = 5) -> str:
    """Summarize a pydantic error by location + message only (never echo input values)."""
    parts = []
    for err in exc.errors()[:limit]:
        loc = ".".join(str(p) for p in err.get("loc", ())) or "<root>"
        parts.append(f"{loc}: {err.get('msg', 'invalid')}")
    more = exc.error_count() - limit
    if more > 0:
        parts.append(f"... and {more} more")
    return "; ".join(parts)


def check_compatibility(manifest: AdapterManifest, *, tool_version: str = TOOL_VERSION) -> list[LifecycleError]:
    """Protocol + ``compatibility['bugclone']`` range check. Incompatible adapters are never activated."""
    problems: list[LifecycleError] = []
    if manifest.protocol_version != PROTOCOL_VERSION:
        problems.append(
            LifecycleError(
                code="incompatible_version",
                message=f"adapter speaks {manifest.protocol_version}, host requires {PROTOCOL_VERSION}",
            )
        )
    spec_text = manifest.compatibility.get("bugclone")
    if spec_text:
        try:
            spec = SpecifierSet(spec_text)
            version = Version(tool_version)
        except (InvalidSpecifier, InvalidVersion):
            problems.append(
                LifecycleError(
                    code="schema_mismatch",
                    message="compatibility['bugclone'] is not a valid version specifier",
                    remediation="use a PEP 440 range such as '>=0.9,<2'",
                )
            )
        else:
            if not spec.contains(version, prereleases=True):
                problems.append(
                    LifecycleError(
                        code="incompatible_version",
                        message=f"adapter {manifest.name} supports bugclone {spec_text}, host is {tool_version}",
                        remediation="install an adapter release compatible with this BugClone version",
                    )
                )
    return problems


def detect_host_features() -> frozenset[str]:
    """Best-effort host feature detection (presence only; nothing is executed)."""
    features: set[str] = set()
    system = platform.system().lower()
    features.add({"darwin": "macos"}.get(system, system))
    machine = platform.machine().lower()
    if machine:
        features.add({"amd64": "x86_64", "aarch64": "arm64"}.get(machine, machine))
    tools = {
        "docker": "docker",
        "git": "git",
        "node": "node",
        "java": "java",
        "dotnet": "dotnet",
        "tesseract": "tesseract",
        "ffmpeg": "ffmpeg",
        "runsc": "runsc",
        "adb": "android-sdk",
        "emulator": "android-emulator",
        "xcrun": "xcode",
        "kubectl": "kubernetes",
    }
    for exe, feature in tools.items():
        if shutil.which(exe):
            features.add(feature)
    return frozenset(features)


def check_host_requirements(manifest: AdapterManifest, host_features: Iterable[str]) -> list[LifecycleError]:
    available = set(host_features)
    missing = [req for req in manifest.required_host if req not in available]
    if not missing:
        return []
    return [
        LifecycleError(
            code="missing_dependency",
            message=f"adapter {manifest.name} requires host features not available: {', '.join(missing)}",
            remediation="install the missing tools on the worker or route the job to a capable worker pool",
        )
    ]


def check_capabilities(manifest: AdapterManifest, granted: Iterable[str]) -> list[LifecycleError]:
    allowed = set(granted)
    missing = [cap for cap in manifest.required_capabilities if cap not in allowed]
    if not missing:
        return []
    return [
        LifecycleError(
            code="permission_denied",
            message=f"adapter {manifest.name} needs capabilities that were not granted: {', '.join(missing)}",
            remediation="grant the capabilities through the project policy / approval flow",
        )
    ]


def manifest_capability_reports(manifest: AdapterManifest, context: AdapterContext) -> list[CapabilityReport]:
    """Capability reports for ``validate``: one SUPPORTED report or one BLOCKED report per problem."""
    host = context.host_features if context.host_features is not None else detect_host_features()
    problems = [
        *check_compatibility(manifest, tool_version=context.tool_version),
        *check_host_requirements(manifest, host),
    ]
    if not problems:
        return [
            CapabilityReport(
                component=f"adapter:{manifest.name}",
                level=SupportLevel.SUPPORTED,
                detail=f"{manifest.kind} adapter {manifest.version}",
                version=manifest.version,
            )
        ]
    return [
        CapabilityReport(
            component=f"adapter:{manifest.name}",
            level=SupportLevel.BLOCKED,
            detail=f"{p.code}: {p.message}",
            remediation=p.remediation,
            version=manifest.version,
        )
        for p in problems
    ]


def _report_problems(reports: list[CapabilityReport]) -> list[LifecycleError]:
    out: list[LifecycleError] = []
    for report in reports:
        if report.level in (SupportLevel.BLOCKED, SupportLevel.UNSUPPORTED):
            code: LifecycleErrorCode = (
                "unsupported" if report.level == SupportLevel.UNSUPPORTED else "missing_dependency"
            )
            detail = report.detail
            known_codes: tuple[LifecycleErrorCode, ...] = (
                "incompatible_version",
                "missing_dependency",
                "permission_denied",
                "schema_mismatch",
            )
            for known in known_codes:
                if detail.startswith(known + ":"):
                    code = known
                    detail = detail.split(":", 1)[1].strip()
                    break
            out.append(LifecycleError(code=code, message=detail or report.component, remediation=report.remediation))
    return out


# ------------------------------------------------------------------------------------------ driver
async def _timed[T](
    stages: list[StageRecord],
    stage: LifecycleStage,
    attempt: int,
    coro: Awaitable[T],
    timeout_s: float,
) -> T:
    started = time.monotonic()
    try:
        async with asyncio.timeout(timeout_s):
            value = await coro
    except TimeoutError:
        err = LifecycleError(code="timeout", message=f"{stage.value} exceeded {timeout_s:g}s")
        stages.append(StageRecord(stage=stage, ok=False, duration_ms=_ms(started), attempt=attempt, error=err))
        raise AdapterLifecycleError.from_error(err, stage=stage.value) from None
    except AdapterLifecycleError as exc:
        stages.append(StageRecord(stage=stage, ok=False, duration_ms=_ms(started), attempt=attempt, error=exc.error))
        raise
    stages.append(StageRecord(stage=stage, ok=True, duration_ms=_ms(started), attempt=attempt))
    return value


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


async def _cleanup(adapter: LifecycleAdapter, context: AdapterContext, stages: list[StageRecord]) -> bool:
    """Run cleanup shielded from cancellation; never raises."""
    started = time.monotonic()
    task = asyncio.ensure_future(adapter.cleanup(context))
    try:
        async with asyncio.timeout(CLEANUP_TIMEOUT_S):
            await asyncio.shield(task)
    except asyncio.CancelledError:
        # The caller is being cancelled again; let the shielded cleanup finish in the background.
        stages.append(StageRecord(stage=LifecycleStage.CLEANUP, ok=False, duration_ms=_ms(started)))
        raise
    except TimeoutError:
        task.cancel()
        err = LifecycleError(code="timeout", message=f"cleanup exceeded {CLEANUP_TIMEOUT_S:g}s")
        stages.append(StageRecord(stage=LifecycleStage.CLEANUP, ok=False, duration_ms=_ms(started), error=err))
        return False
    except AdapterLifecycleError as exc:
        stages.append(StageRecord(stage=LifecycleStage.CLEANUP, ok=False, duration_ms=_ms(started), error=exc.error))
        return False
    except Exception:
        err = LifecycleError(code="partial_prepare", message="cleanup raised an unexpected error")
        stages.append(StageRecord(stage=LifecycleStage.CLEANUP, ok=False, duration_ms=_ms(started), error=err))
        return False
    stages.append(StageRecord(stage=LifecycleStage.CLEANUP, ok=True, duration_ms=_ms(started)))
    return True


async def run_lifecycle[T](
    adapter: LifecycleAdapter,
    body: Callable[[AdapterContext], Awaitable[T]],
    context: AdapterContext | None = None,
    *,
    stage: LifecycleStage = LifecycleStage.RUN,
    timeout_s: float = DEFAULT_STAGE_TIMEOUT_S,
    retries: int = 0,
) -> LifecycleOutcome[T]:
    """Drive one full lifecycle around ``body`` (the run/inspect step).

    * validate: compatibility, host requirements, granted capabilities and the adapter's own
      ``validate`` reports. Problems stop the lifecycle before anything is prepared.
    * prepare: a failure triggers cleanup and is reported as ``partial_prepare``.
    * reset + body: up to ``retries`` additional attempts for retryable errors (timeouts); a reset
      runs before every attempt.
    * collect: evidence is sanitized (secret-looking keys/values redacted).
    * cleanup: always runs (also on cancellation, shielded) and must be idempotent.

    ``asyncio.CancelledError`` is re-raised after cleanup. Unexpected (untyped) exceptions are
    re-raised after cleanup as well: adapters must report expected failures with typed errors.
    """
    ctx = context or AdapterContext()
    manifest = adapter.manifest
    outcome: LifecycleOutcome[T] = LifecycleOutcome(adapter=manifest.name, ok=False)
    stages = outcome.stages

    # -------- validate (nothing to clean up yet)
    started = time.monotonic()
    host = ctx.host_features if ctx.host_features is not None else detect_host_features()
    problems = [
        *check_compatibility(manifest, tool_version=ctx.tool_version),
        *check_host_requirements(manifest, host),
        *check_capabilities(manifest, ctx.granted_capabilities),
    ]
    if not problems:
        try:
            async with asyncio.timeout(timeout_s):
                reports = await adapter.validate(ctx)
            problems = _report_problems(reports)
        except TimeoutError:
            problems = [LifecycleError(code="timeout", message=f"validate exceeded {timeout_s:g}s")]
        except AdapterLifecycleError as exc:
            problems = [exc.error]
    stages.append(
        StageRecord(
            stage=LifecycleStage.VALIDATE,
            ok=not problems,
            duration_ms=_ms(started),
            error=problems[0] if problems else None,
        )
    )
    if problems:
        outcome.error = problems[0]
        return outcome

    prepared = False
    try:
        try:
            await _timed(stages, LifecycleStage.PREPARE, 1, adapter.prepare(ctx), timeout_s)
            prepared = True
        except AdapterLifecycleError as exc:
            outcome.error = LifecycleError(
                code="partial_prepare",
                message=f"prepare failed ({exc.lifecycle_code}): {exc.message}",
                remediation=exc.remediation,
            )
            outcome.cleanup_ok = await _cleanup(adapter, ctx, stages)
            return outcome

        attempt = 0
        while True:
            attempt += 1
            outcome.attempts = attempt
            attempt_ctx = ctx.model_copy(update={"attempt": attempt})
            try:
                await _timed(stages, LifecycleStage.RESET, attempt, adapter.reset(attempt_ctx), timeout_s)
                outcome.value = await _timed(stages, stage, attempt, body(attempt_ctx), timeout_s)
                outcome.error = None
                break
            except AdapterLifecycleError as exc:
                outcome.error = exc.error
                if exc.retryable and attempt <= retries:
                    continue
                break

        try:
            evidence = await _timed(stages, LifecycleStage.COLLECT, attempt, adapter.collect(ctx), timeout_s)
            outcome.evidence = redact(evidence or {})
        except AdapterLifecycleError as exc:
            if outcome.error is None:
                outcome.error = exc.error
    except asyncio.CancelledError:
        outcome.error = LifecycleError(code="cancelled", message="lifecycle cancelled")
        if prepared:
            await _cleanup(adapter, ctx, stages)
        raise
    except BaseException:
        if prepared:
            await _cleanup(adapter, ctx, stages)
        raise

    outcome.cleanup_ok = await _cleanup(adapter, ctx, stages)
    outcome.ok = outcome.error is None and outcome.cleanup_ok
    if outcome.error is None and not outcome.cleanup_ok:
        outcome.error = next(
            (s.error for s in reversed(stages) if s.stage == LifecycleStage.CLEANUP and s.error),
            LifecycleError(code="partial_prepare", message="cleanup did not complete"),
        )
    if not outcome.ok:
        outcome.value = None
    return outcome
