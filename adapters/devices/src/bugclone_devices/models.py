# SPDX-License-Identifier: Apache-2.0
"""Device-adapter models that are not (yet) shared domain contracts (see README "Contract gaps")."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.common import StrictModel, utcnow
from bugclone_domain.models.oracle import UiObservation
from bugclone_domain.models.platform import CapabilityReport, DeviceProfile

Platform = Literal["android", "ios", "electron"]
Phase = Literal["setup", "actions", "observe"]

ActionKind = Literal[
    "launch",
    "terminate",
    "tap",
    "type_text",
    "press_key",
    "swipe",
    "back",
    "home",
    "wait_for",
    "assert_visible",
    "assert_text",
    "screenshot",
    "open_url",
    "sleep",
]

MAX_TEXT = 2000


class DeviceSelector(StrictModel):
    """Locates one UI element. Android uses the uiautomator fields, Electron uses ``css`` (or text)."""

    resource_id: str | None = Field(default=None, max_length=300)
    text: str | None = Field(default=None, max_length=500)
    text_contains: str | None = Field(default=None, max_length=500)
    content_desc: str | None = Field(default=None, max_length=500)
    class_name: str | None = Field(default=None, max_length=200)
    css: str | None = Field(default=None, max_length=500)
    index: int = Field(default=0, ge=0, le=1000, description="n-th match in document order")

    @model_validator(mode="after")
    def _one_criterion(self) -> DeviceSelector:
        if not any((self.resource_id, self.text, self.text_contains, self.content_desc, self.class_name, self.css)):
            raise ValueError("a selector needs at least one criterion")
        return self

    def describe(self) -> str:
        """Criterion names only (selectors may contain user data)."""
        names = [
            n
            for n in ("resource_id", "text", "text_contains", "content_desc", "class_name", "css")
            if getattr(self, n) is not None
        ]
        return "+".join(names)


class DeviceAction(StrictModel):
    kind: ActionKind
    selector: DeviceSelector | None = None
    text: str | None = Field(default=None, max_length=MAX_TEXT)
    key: str | None = Field(default=None, max_length=64)
    point: tuple[int, int] | None = None
    to_point: tuple[int, int] | None = None
    url: str | None = Field(default=None, max_length=2000)
    duration_ms: int = Field(default=300, ge=0, le=60_000)
    timeout_ms: int = Field(default=10_000, ge=0, le=300_000)
    name: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.\-]{1,64}$", description="screenshot name")
    step_index: int = 0
    phase: Phase = "actions"
    action_index: int | None = Field(
        default=None,
        ge=0,
        description="Index of the plan action within its phase (oracle plan coordinates); "
        "defaults to the position in the device action list",
    )

    @model_validator(mode="after")
    def _shape(self) -> DeviceAction:
        needs_selector = {"wait_for", "assert_visible", "assert_text"}
        if self.kind in needs_selector and self.selector is None:
            raise ValueError(f"{self.kind} needs a selector")
        if self.kind == "tap" and self.selector is None and self.point is None:
            raise ValueError("tap needs a selector or a point")
        if self.kind in ("type_text", "assert_text") and self.text is None:
            raise ValueError(f"{self.kind} needs text")
        if self.kind == "press_key" and not self.key:
            raise ValueError("press_key needs key")
        if self.kind == "swipe" and (self.point is None or self.to_point is None):
            raise ValueError("swipe needs point and to_point")
        if self.kind == "open_url" and not self.url:
            raise ValueError("open_url needs url")
        return self


class UiNode(StrictModel):
    """One node of an Android uiautomator hierarchy (flattened, document order)."""

    index: int
    depth: int
    class_name: str = ""
    package: str = ""
    resource_id: str = ""
    text: str = ""
    content_desc: str = ""
    bounds: tuple[int, int, int, int] = (0, 0, 0, 0)
    clickable: bool = False
    enabled: bool = True
    focused: bool = False
    checked: bool = False
    visible: bool = True

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return ((x1 + x2) // 2, (y1 + y2) // 2)

    def matches(self, sel: DeviceSelector) -> bool:
        if sel.resource_id is not None and self.resource_id != sel.resource_id:
            # allow the short form "id/name" without the package prefix
            if not (
                self.resource_id.endswith(":" + sel.resource_id) or self.resource_id.endswith("/" + sel.resource_id)
            ):
                return False
        if sel.text is not None and self.text != sel.text:
            return False
        if sel.text_contains is not None and sel.text_contains not in self.text:
            return False
        if sel.content_desc is not None and self.content_desc != sel.content_desc:
            return False
        if sel.class_name is not None and self.class_name != sel.class_name:
            return False
        return sel.css is None


def find_node(nodes: list[UiNode], sel: DeviceSelector) -> UiNode | None:
    hits = [n for n in nodes if n.matches(sel)]
    return hits[sel.index] if len(hits) > sel.index else None


class DeviceConfig(StrictModel):
    """Host-side settings of a device adapter instance."""

    work_dir: Path
    boot_timeout_s: float = Field(default=300.0, ge=5, le=3600)
    command_timeout_s: float = Field(default=60.0, ge=1, le=3600)
    install_timeout_s: float = Field(default=300.0, ge=5, le=3600)
    max_log_bytes: int = Field(default=1024 * 1024, ge=1024, le=64 * 1024 * 1024)
    lab_proxy: str | None = Field(
        default=None,
        pattern=r"^http://[A-Za-z0-9.\-]+:\d{1,5}$",
        description="Lab-network HTTP proxy; without it Electron external traffic goes to a discard address",
    )


class DeviceSession(StrictModel):
    session_id: str
    profile_id: str
    platform: Platform
    device_id: str = Field(description="adb serial / simulator UDID / driver pid")
    started_at: datetime = Field(default_factory=utcnow)
    app_identifier: str
    artifacts_dir: Path
    resources: dict[str, str] = Field(default_factory=dict, description="names of created AVDs / sims / dirs")


class ActionOutcome(StrictModel):
    """Result of a single action; converted to the domain ``UiObservation`` for receipts."""

    action_index: int
    step_index: int
    phase: Phase
    action: str
    ok: bool
    error: str | None = None
    text: str | None = None
    visible: bool | None = None
    url: str | None = None
    screenshot_ref: str | None = None
    duration_ms: int = 0

    def to_observation(self, platform: Platform) -> UiObservation:
        return UiObservation(
            phase=self.phase,
            action_index=self.action_index,
            step_index=self.step_index,
            action=self.action,
            ok=self.ok,
            error=self.error,
            text=self.text,
            visible=self.visible,
            url=self.url,
            screenshot_ref=self.screenshot_ref,
            browser=platform,
        )


class DeviceRunManifest(StrictModel):
    """Exported run manifest (FP-18/19/20): exact prerequisites and versions, without SDK redistribution."""

    schema_version: Literal["bugclone.device-run.v1"] = "bugclone.device-run.v1"
    profile: DeviceProfile
    host_platform: str
    tool_versions: dict[str, str] = Field(default_factory=dict)
    prerequisites: list[str] = Field(default_factory=list)
    capability: list[CapabilityReport] = Field(default_factory=list)
    reset_policy: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    observations: list[UiObservation] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def overall_level(reports: list[CapabilityReport]) -> SupportLevel:
    order = [SupportLevel.BLOCKED, SupportLevel.UNSUPPORTED, SupportLevel.EXPERIMENTAL, SupportLevel.SUPPORTED]
    for level in order:
        if any(r.level == level for r in reports):
            return level
    return SupportLevel.BLOCKED


class DeviceUnavailable(Exception):
    """Raised when an operation needs a capability that preflight reported as not usable."""

    def __init__(self, reports: list[CapabilityReport]) -> None:
        bad = [r for r in reports if r.level in (SupportLevel.BLOCKED, SupportLevel.UNSUPPORTED)]
        super().__init__("; ".join(f"{r.component}: {r.detail}" for r in bad) or "device unavailable")
        self.reports = reports


ANDROID_PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")
ANDROID_COMPONENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+/\.?[A-Za-z][A-Za-z0-9_.$]*$")
BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)+$")


def safe_name(value: str, *, prefix: str = "bugclone") -> str:
    """A filesystem / AVD / simulator safe name derived from an id."""
    cleaned = re.sub(r"[^A-Za-z0-9_\-]", "-", value)[:40].strip("-") or "x"
    return f"{prefix}-{cleaned}"


class ToolInfo(StrictModel):
    name: str
    path: str | None = None
    version: str | None = None
    detail: str = ""


def report(
    component: str,
    level: SupportLevel,
    detail: str,
    remediation: str | None = None,
    *,
    version: str | None = None,
) -> CapabilityReport:
    return CapabilityReport(component=component, level=level, detail=detail, remediation=remediation, version=version)
