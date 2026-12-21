# SPDX-License-Identifier: Apache-2.0
"""Browser runner file contract (implementation guide §6, FR-23, FP-07, FT-05).

The trusted launcher writes ``/in/ui-plan.json`` (:class:`UiPlan`) into a ``bugclone/browser-runner``
container; the runner always answers with ``/out/ui-result.json`` (:class:`UiResult`,
``bugclone.ui-result.v1``). ``base_urls``, ``items`` and ``artifacts_dir`` of the plan and
``observations``, ``infra`` and ``screenshots`` of the result are the binding guide keys; every other
key is optional and defaults to the runner's behaviour.

Strictness: everything executable (plan items, UI actions, browser profile, actor credentials) and the
observations that flow into the :class:`~bugclone_domain.models.oracle.ExecutionReceipt` reject unknown
fields. The plan and result envelopes and the diagnostic records ignore unknown keys, so a newer runner
or launcher can add metadata without breaking an older reader.

Actor credentials are synthetic test credentials minted at seed time. They exist only in the plan file
handed to one sandboxed runner and never in logs, receipts or capsules (their reprs are hidden).
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator

from bugclone_domain.models.common import LenientModel, StrictModel
from bugclone_domain.models.oracle import BrowserName, UiAction, UiObservation
from bugclone_domain.version import UI_RESULT_SCHEMA

UiPhase = Literal["setup", "actions", "observe"]
SelectorStrategy = Literal["role", "testid", "text", "css"]


def _http_origin_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("must be an absolute http(s) URL")
    if parts.username is not None or parts.password is not None:
        raise ValueError("URLs must not carry credentials")
    return value


# ------------------------------------------------------------------------------ plan
class BrowserProfile(StrictModel):
    """Deterministic context profile applied to every browser context of a UI run (FP-07, FT-05).

    The viewport always comes from the ``UiAction``; ``device`` only selects a Playwright device
    descriptor for user agent, scale factor and touch emulation.
    """

    locale: str = Field(default="en-US", min_length=2, max_length=35)
    timezone_id: str = Field(default="UTC", min_length=1, max_length=64)
    color_scheme: Literal["light", "dark", "no-preference"] = "light"
    reduced_motion: Literal["reduce", "no-preference"] = "reduce"
    forced_colors: Literal["active", "none"] = "none"
    device: str | None = Field(default=None, max_length=100, description="Playwright device descriptor name")
    device_scale_factor: float | None = Field(default=None, ge=0.5, le=4)
    user_agent: str | None = Field(default=None, max_length=500)
    is_mobile: bool | None = None
    has_touch: bool | None = None
    dialog_policy: Literal["accept", "dismiss"] = "accept"
    ignore_https_errors: bool = False
    fixed_time: datetime | None = Field(
        default=None, description="Freeze Date.now() at this ISO-8601 instant (with offset)"
    )

    @field_validator("fixed_time")
    @classmethod
    def _aware(cls, v: datetime | None) -> datetime | None:
        if v is not None and v.tzinfo is None:
            raise ValueError("fixed_time needs a UTC offset")
        return v


class UiHttpCredentials(StrictModel):
    username: str = Field(max_length=500, repr=False)
    password: str = Field(max_length=2000, repr=False)


class UiActorCredentials(StrictModel):
    """Synthetic credentials of one actor, injected by the trusted launcher (never logged)."""

    extra_http_headers: dict[str, str] = Field(default_factory=dict, repr=False)
    http_credentials: UiHttpCredentials | None = Field(default=None, repr=False)

    @field_validator("extra_http_headers")
    @classmethod
    def _headers(cls, v: dict[str, str]) -> dict[str, str]:
        for name, value in v.items():
            if not 1 <= len(name) <= 200 or len(value) > 8192:
                raise ValueError("header names must have 1..200 characters and values at most 8192")
            if any(c in name + value for c in ("\n", "\r", "\x00")):
                raise ValueError("header names and values may not contain line breaks or NUL")
        return v


class UiPlanItem(StrictModel):
    phase: UiPhase
    action_index: int = Field(ge=0)
    action: UiAction


class UiPlan(LenientModel):
    """``/in/ui-plan.json``: what one browser-runner container executes."""

    base_urls: dict[str, str] = Field(description="service -> sandbox-local base URL")
    items: list[UiPlanItem] = Field(max_length=500)
    artifacts_dir: str = "/out/artifacts"
    profile: BrowserProfile = Field(default_factory=BrowserProfile)
    actors: dict[str, UiActorCredentials] = Field(default_factory=dict, repr=False)
    allow_origins: list[str] = Field(default_factory=list, max_length=50)
    screenshot_on_failure: bool = True
    max_text_chars: int = Field(default=2000, ge=64, le=20_000)
    run_timeout_ms: int | None = Field(default=None, ge=1000, le=3_600_000)

    @field_validator("base_urls")
    @classmethod
    def _base_urls(cls, v: dict[str, str]) -> dict[str, str]:
        for service, url in v.items():
            if not 1 <= len(service) <= 100:
                raise ValueError("service names must have 1..100 characters")
            _http_origin_url(url)
        return v

    @field_validator("allow_origins")
    @classmethod
    def _origins(cls, v: list[str]) -> list[str]:
        for url in v:
            _http_origin_url(url)
        return v

    @field_validator("artifacts_dir")
    @classmethod
    def _artifacts_dir(cls, v: str) -> str:
        if ".." in v.replace("\\", "/").split("/"):
            raise ValueError("artifacts_dir must not contain '..'")
        return v

    @field_validator("actors")
    @classmethod
    def _actor_ids(cls, v: dict[str, UiActorCredentials]) -> dict[str, UiActorCredentials]:
        if any(not 1 <= len(actor) <= 100 for actor in v):
            raise ValueError("actor ids must have 1..100 characters")
        return v


# ------------------------------------------------------------------------------ result
class UiResultInfra(LenientModel):
    """Infrastructure status of the run; field names are those of ``InfraStatus``."""

    browser_available: bool
    errors: list[str] = Field(default_factory=list)
    timed_out: bool = False
    runner_ok: bool = True
    blocked_egress_attempts: int = Field(default=0, ge=0)


class UiScreenshot(LenientModel):
    name: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    path: str


class UiRunnerInfo(LenientModel):
    name: str
    version: str
    playwright_version: str | None = None


class UiSession(LenientModel):
    """The exact context profile one ``(browser, viewport, actor)`` session ran with."""

    key: str
    browser: BrowserName
    browser_version: str | None = None
    viewport: tuple[int, int]
    actor: str | None = None
    locale: str
    timezone_id: str
    color_scheme: str
    reduced_motion: str
    device: str | None = None
    is_mobile: bool = False
    service_workers: Literal["block", "allow"] = "block"


class UiStepDetail(LenientModel):
    """Per-step diagnostics in the same order as ``observations``."""

    phase: UiPhase
    action_index: int = Field(ge=0)
    step_index: int = Field(ge=0)
    value: str | None = None
    count: int | None = Field(default=None, ge=0)
    selector_strategy: SelectorStrategy | None = None
    http_status: int | None = None
    duration_ms: int = Field(default=0, ge=0)
    text_truncated: bool = False
    failure_screenshot: str | None = None


class UiPageEvent(LenientModel):
    phase: UiPhase | None = None
    action_index: int | None = None
    step_index: int | None = None
    browser: BrowserName


class UiConsoleError(UiPageEvent):
    kind: Literal["console", "pageerror"]
    message: str = Field(description="Masked and bounded by the runner")
    location: str | None = None


class UiFailedRequest(UiPageEvent):
    method: str
    url: str = Field(description="Redacted URL (secret query values, userinfo and fragments removed)")
    resource_type: str
    status: int | None = None
    failure: str | None = None
    blocked: bool = False


class UiDialog(UiPageEvent):
    type: str
    message: str = Field(description="Masked and bounded by the runner")
    handled: Literal["accepted", "dismissed"]


class UiResult(LenientModel):
    """``/out/ui-result.json`` (``bugclone.ui-result.v1``), written by the runner on every exit path.

    ``observations`` become ``ExecutionReceipt.ui`` entries; ``infra`` is merged into the receipt's
    ``InfraStatus``; ``screenshots`` are hashed runner-local files the launcher imports as artifacts.
    """

    schema_version: Literal["bugclone.ui-result.v1"] = UI_RESULT_SCHEMA
    observations: list[UiObservation] = Field(default_factory=list)
    infra: UiResultInfra
    screenshots: list[UiScreenshot] = Field(default_factory=list)
    runner: UiRunnerInfo | None = None
    browsers: dict[BrowserName, str] = Field(default_factory=dict, description="Exact browser versions")
    sessions: list[UiSession] = Field(default_factory=list)
    details: list[UiStepDetail] = Field(default_factory=list)
    console_errors: list[UiConsoleError] = Field(default_factory=list)
    failed_requests: list[UiFailedRequest] = Field(default_factory=list)
    dialogs: list[UiDialog] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int = Field(default=0, ge=0)
