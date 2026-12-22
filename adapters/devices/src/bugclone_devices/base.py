# SPDX-License-Identifier: Apache-2.0
"""Common lifecycle of the device adapters (FP-18..FP-20)."""

from __future__ import annotations

import asyncio
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Sequence
from pathlib import Path

from bugclone_devices.commands import CommandRunner, SubprocessRunner, host_platform
from bugclone_devices.models import (
    ActionOutcome,
    DeviceAction,
    DeviceConfig,
    DeviceRunManifest,
    DeviceSession,
    DeviceUnavailable,
    Platform,
    overall_level,
)
from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.common import utcnow
from bugclone_domain.models.oracle import UiObservation
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport, DeviceProfile

USABLE = (SupportLevel.SUPPORTED, SupportLevel.EXPERIMENTAL)


class ActionFailed(Exception):
    """An action could not be carried out; ``code`` is a short machine-readable reason."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


class DeviceAdapter(ABC):
    platform: Platform

    def __init__(self, config: DeviceConfig, runner: CommandRunner | None = None, *, host: str | None = None) -> None:
        self.config = config
        self.runner: CommandRunner = runner or SubprocessRunner()
        self.host = host or host_platform()
        self.tool_versions: dict[str, str] = {}

    # ----------------------------------------------------------------------------------- lifecycle
    @abstractmethod
    async def preflight(self, profile: DeviceProfile) -> list[CapabilityReport]:
        """Validate host, tools and profile prerequisites before anything is started."""

    @abstractmethod
    async def _start(self, profile: DeviceProfile, app_artifact: Path | None, session: DeviceSession) -> None: ...

    @abstractmethod
    async def perform(self, session: DeviceSession, action: DeviceAction, index: int) -> ActionOutcome: ...

    @abstractmethod
    async def collect_logs(self, session: DeviceSession) -> Path: ...

    @abstractmethod
    async def reset(self, session: DeviceSession) -> None:
        """Return the app to a clean state according to the profile's reset policy."""

    @abstractmethod
    async def stop(self, session: DeviceSession) -> None:
        """Stop and delete every resource created for the session (idempotent)."""

    @abstractmethod
    def manifest(self) -> AdapterManifest: ...

    async def start(self, profile: DeviceProfile, app_artifact: Path | None = None) -> DeviceSession:
        """Provision a fresh device for ``profile`` (preflight first; nothing starts on a blocked host)."""
        if profile.platform != self.platform:
            raise ValueError(f"profile platform {profile.platform!r} does not match adapter {self.platform!r}")
        reports = await self.preflight(profile)
        if overall_level(reports) not in USABLE:
            raise DeviceUnavailable(reports)
        session_id = uuid.uuid4().hex[:12]
        artifacts = self.config.work_dir / f"{self.platform}-{session_id}"
        await asyncio.to_thread(artifacts.mkdir, parents=True, exist_ok=True)
        session = DeviceSession(
            session_id=session_id,
            profile_id=profile.profile_id,
            platform=self.platform,
            device_id="",
            app_identifier=profile.app_identifier,
            artifacts_dir=artifacts,
        )
        try:
            await self._start(profile, app_artifact, session)
        except BaseException:
            await self.stop(session)
            raise
        return session

    async def run_actions(
        self, session: DeviceSession, actions: Sequence[DeviceAction], *, continue_on_failure: bool = False
    ) -> list[UiObservation]:
        observations: list[UiObservation] = []
        for i, action in enumerate(actions):
            started = time.monotonic()
            try:
                outcome = await self.perform(session, action, i)
            except ActionFailed as exc:
                outcome = ActionOutcome(
                    action_index=plan_action_index(action, i),
                    step_index=action.step_index,
                    phase=action.phase,
                    action=action.kind,
                    ok=False,
                    error=str(exc)[:500],
                )
            except (OSError, TimeoutError) as exc:
                outcome = ActionOutcome(
                    action_index=plan_action_index(action, i),
                    step_index=action.step_index,
                    phase=action.phase,
                    action=action.kind,
                    ok=False,
                    error=f"infra: {type(exc).__name__}",
                )
            outcome = outcome.model_copy(update={"duration_ms": int((time.monotonic() - started) * 1000)})
            observations.append(outcome.to_observation(self.platform))
            if not outcome.ok and not continue_on_failure:
                break
        return observations

    async def run_manifest(
        self,
        session: DeviceSession,
        profile: DeviceProfile,
        reports: list[CapabilityReport],
        observations: list[UiObservation],
        artifacts: list[str] | None = None,
    ) -> DeviceRunManifest:
        return DeviceRunManifest(
            profile=profile,
            host_platform=self.host,
            tool_versions=dict(self.tool_versions),
            prerequisites=list(profile.prerequisites),
            capability=reports,
            reset_policy=profile.reset_policy,
            started_at=session.started_at,
            finished_at=utcnow(),
            observations=observations,
            artifacts=artifacts or [],
        )

    # ------------------------------------------------------------------------------------ helpers
    def outcome(self, action: DeviceAction, index: int, ok: bool, **kw: object) -> ActionOutcome:
        return ActionOutcome(
            action_index=plan_action_index(action, index),
            step_index=action.step_index,
            phase=action.phase,
            action=action.kind,
            ok=ok,
            **kw,  # type: ignore[arg-type]
        )

    def screenshot_path(self, session: DeviceSession, action: DeviceAction, index: int) -> Path:
        name = action.name or f"step-{index:03d}"
        return session.artifacts_dir / "screenshots" / f"{index:03d}-{name}.png"

    @staticmethod
    def relative_ref(session: DeviceSession, path: Path) -> str:
        return path.relative_to(session.artifacts_dir).as_posix()


def plan_action_index(action: DeviceAction, position: int) -> int:
    """The plan coordinate of an action: its planned ``action_index``, else its position in the list."""
    return action.action_index if action.action_index is not None else position


async def write_bytes(path: Path, data: bytes) -> None:
    def _write() -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    await asyncio.to_thread(_write)
