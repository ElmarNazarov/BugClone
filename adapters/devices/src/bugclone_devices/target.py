# SPDX-License-Identifier: Apache-2.0
"""Device targets of approved plans (FP-18..20, FT-14..16): pinned builds on the device host and one attempt.

A plan's ``DeviceTarget`` names two owner-provided builds by a path relative to the device worker's build root
and their content digest. :func:`resolve_build` refuses a build that is missing, escapes the root or whose bytes
differ from the approved digest, before any device starts. :func:`run_attempt` executes one attempt of the
approved oracle on a running session and returns the (still untrusted) ``ExecutionReceipt``; verdicts are left
to the oracle and the verification gate.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path

from bugclone_devices.base import DeviceAdapter
from bugclone_devices.models import DeviceSession
from bugclone_devices.oracle_plan import run_plan
from bugclone_domain.models.common import utcnow
from bugclone_domain.models.oracle import ExecutionReceipt, InfraStatus, OracleSpec
from bugclone_domain.models.platform import DeviceBuild, DeviceProfile, DeviceTarget

#: Directories that are runtime dependencies of an Electron app (a host prerequisite), not part of the build.
EXCLUDED_DIRS = frozenset({"node_modules"})
DEFAULT_XCUITEST_TIMEOUT_S = 1800.0


class BuildRefused(ValueError):
    """A pinned build cannot be used; ``code`` is one of build_missing, build_outside_root, digest_mismatch."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def build_digest(path: Path) -> str:
    """``sha256:<hex>`` of a file, or of a directory's regular files (relative path, NUL, bytes) in path order.

    ``node_modules`` is skipped (the Electron runtime is a host prerequisite with its own recorded version);
    symbolic links are skipped, so the digest only covers bytes that live inside the build directory.
    """
    digest = hashlib.sha256()
    if path.is_file():
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
        return "sha256:" + digest.hexdigest()
    files = sorted(
        p
        for p in path.rglob("*")
        if p.is_file() and not p.is_symlink() and not EXCLUDED_DIRS.intersection(p.relative_to(path).parts)
    )
    for item in files:
        digest.update(item.relative_to(path).as_posix().encode())
        digest.update(b"\0")
        with item.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                digest.update(chunk)
    return "sha256:" + digest.hexdigest()


@dataclass(frozen=True)
class ResolvedBuild:
    """A pinned build located on this host and checked against its digest."""

    build: DeviceBuild
    path: Path
    app_bundle: Path | None = None
    xctestrun: Path | None = None

    @property
    def candidate_hash(self) -> str:
        return str(self.build.sha256)


def _inside(root: Path, rel: str) -> Path:
    resolved_root = root.resolve()
    candidate = (resolved_root / rel).resolve()
    if candidate != resolved_root and resolved_root not in candidate.parents:
        raise BuildRefused("build_outside_root", f"{rel} resolves outside the device build root")
    return candidate


def resolve_build(root: Path, build: DeviceBuild) -> ResolvedBuild:
    """Locate ``build`` under ``root`` and verify its digest (blocking I/O: call it in a thread)."""
    path = _inside(root, build.path)
    if not path.exists():
        raise BuildRefused("build_missing", f"{build.path} is not present under the device build root")
    app_bundle = _inside(path, build.app_bundle) if build.app_bundle else None
    xctestrun = _inside(path, build.xctestrun) if build.xctestrun else None
    for name, item in (("app_bundle", app_bundle), ("xctestrun", xctestrun)):
        if item is not None and not item.exists():
            raise BuildRefused("build_missing", f"{name} of {build.path} is missing")
    found = build_digest(path)
    if found != build.sha256:
        raise BuildRefused(
            "digest_mismatch", f"{build.path} has {found[:19]}..., the approved plan pins {build.sha256[:19]}..."
        )
    return ResolvedBuild(build=build, path=path, app_bundle=app_bundle, xctestrun=xctestrun)


def session_profile(target: DeviceTarget, build: ResolvedBuild) -> DeviceProfile:
    """The profile a session of ``build`` starts with (Electron: ``image_ref`` is the app directory)."""
    if target.profile.platform == "electron":
        return target.profile.model_copy(update={"image_ref": str(build.path)})
    return target.profile


def install_artifact(target: DeviceTarget, build: ResolvedBuild) -> Path | None:
    """What the adapter installs: the APK (Android), the .app (iOS); Electron runs the directory itself."""
    if target.profile.platform == "android":
        return build.path
    if target.profile.platform == "ios":
        return build.app_bundle or build.path
    return None


def command_id(spec: OracleSpec) -> str:
    """The command the oracle's first command action names (the XCUITest observations land there)."""
    for action in spec.actions:
        name = getattr(action, "command", None)
        if getattr(action, "kind", None) == "command" and isinstance(name, str):
            return name
    raise ValueError("an xcuitest plan needs an oracle with a command action")


async def run_attempt(
    adapter: DeviceAdapter,
    session: DeviceSession,
    spec: OracleSpec,
    target: DeviceTarget,
    build: ResolvedBuild,
    *,
    run_id: str,
    xcuitest_timeout_s: float = DEFAULT_XCUITEST_TIMEOUT_S,
) -> ExecutionReceipt:
    """One attempt of the approved oracle on ``session`` (no reset here: the caller decides independence)."""
    if target.driver == "oracle_ui":
        return await run_plan(adapter, session, spec, run_id=run_id, candidate_hash=build.candidate_hash)
    run_xcuitest = getattr(adapter, "run_xcuitest", None)
    if run_xcuitest is None or build.xctestrun is None:
        raise ValueError("the xcuitest driver needs the iOS adapter and the build's xctestrun")
    name = command_id(spec)
    started = utcnow()
    result = await run_xcuitest(session, build.xctestrun, timeout_s=xcuitest_timeout_s)
    finished = utcnow()
    errors = [result.infra_error] if result.infra_error else []
    return ExecutionReceipt(
        receipt_id=f"receipt-{run_id}-{uuid.uuid4().hex[:8]}",
        run_id=run_id,
        runtime_id=f"{adapter.platform}:{session.session_id}",
        candidate_hash=build.candidate_hash,
        started_at=started,
        finished_at=finished,
        infra=InfraStatus(runner_ok=not errors, errors=errors),
        commands=[result.to_command_observation(name)],
        reached_actions=1,
        total_actions=1,
    )


__all__ = [
    "BuildRefused",
    "ResolvedBuild",
    "build_digest",
    "command_id",
    "install_artifact",
    "resolve_build",
    "run_attempt",
    "session_profile",
]
