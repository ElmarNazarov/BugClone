# SPDX-License-Identifier: Apache-2.0
"""Run the UI part of an approved oracle plan on a device adapter (FP-18, FP-19, FP-20; Master §6.4, §7.6).

The oracle judges an ``ExecutionReceipt`` against the ``ExecutablePlan`` compiled from an approved
``OracleSpec``; the device adapters execute ``DeviceAction``s. This module is the bridge between them:

* :func:`compile_device_actions` turns every UI step of the plan into a device action that keeps the plan
  coordinates ``(phase, action_index, step_index)``, so the oracle maps each observation back to the step
  and its selector;
* :func:`run_plan` executes them on a started session and packages the observations as a receipt.

It never decides an outcome or a verdict: that is the deterministic oracle's and the verification gate's job
(Constitution I). Only UI and wait actions run on a device; HTTP, SQL, command and event actions are reported
as :class:`UnsupportedPlan` instead of being skipped silently.

Mapping (plan step -> device action): ``goto "/"`` -> ``launch`` (start the app's entry screen; deep links are
not mapped), ``click`` -> ``tap``, ``fill`` -> ``type_text``, ``press`` -> ``press_key``, ``expect_visible`` ->
``assert_visible``, ``expect_text`` -> ``assert_text``, ``wait_for`` -> ``wait_for`` (reports the element text),
``screenshot`` -> ``screenshot``. Selectors: ``testid`` -> Android resource id / Electron element id, ``text`` ->
exact text, ``css`` -> Electron only, ``nth`` -> index; ``role`` selectors are not available on devices.
"""

from __future__ import annotations

import uuid
from typing import Final

from bugclone_devices.base import DeviceAdapter
from bugclone_devices.models import DeviceAction, DeviceSelector, DeviceSession, Platform
from bugclone_domain.compile import ExecutablePlan, compile_executable_plan
from bugclone_domain.models.common import utcnow
from bugclone_domain.models.oracle import (
    ExecutionReceipt,
    InfraStatus,
    OracleSpec,
    Selector,
    UiAction,
    UiObservation,
    UiStep,
    WaitAction,
)

#: Action error codes that mean the device or its driver failed, not the app under test (T-11).
INFRA_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {
        "infra",
        "emulator_exited",
        "driver_exited",
        "driver_closed",
        "driver_timeout",
        "driver_start_failed",
        "not_running",
        "app_exited",
        "target_closed",
        "cdp_timeout",
        "invalid_serial",
    }
)
STEP_KINDS: Final[dict[str, str]] = {
    "goto": "launch",
    "click": "tap",
    "fill": "type_text",
    "press": "press_key",
    "expect_visible": "assert_visible",
    "expect_text": "assert_text",
    "wait_for": "wait_for",
    "screenshot": "screenshot",
}


class UnsupportedPlan(ValueError):
    """The plan contains a step or selector that a device runtime cannot execute faithfully."""


def device_selector(selector: Selector, platform: Platform) -> DeviceSelector:
    """Translate an oracle :class:`Selector` into a :class:`DeviceSelector` for ``platform``."""
    if selector.role is not None:
        raise UnsupportedPlan("role selectors are not available on device runtimes; use testid or text")
    if selector.css is not None and platform != "electron":
        raise UnsupportedPlan(f"css selectors are not available on {platform}; use testid or text")
    return DeviceSelector(
        resource_id=selector.testid,
        text=selector.text,
        css=selector.css,
        index=selector.nth or 0,
    )


def _step_action(step: UiStep, platform: Platform, phase: str, action_index: int, step_index: int) -> DeviceAction:
    kind = STEP_KINDS.get(step.action)
    where = f"{phase}[{action_index}].steps[{step_index}]"
    if kind is None:
        raise UnsupportedPlan(f"{where}: the UI step {step.action!r} is not available on device runtimes")
    if step.action == "goto" and step.url != "/":
        raise UnsupportedPlan(f"{where}: goto supports only '/' (the app's entry screen) on device runtimes")
    if step.action in ("fill", "press", "expect_text") and step.value is None:
        raise UnsupportedPlan(f"{where}: {step.action} needs a value")
    selector = device_selector(step.target, platform) if step.target is not None else None
    return DeviceAction(
        kind=kind,
        selector=selector,
        text=step.value if step.action in ("fill", "expect_text") else None,
        key=step.value if step.action == "press" else None,
        timeout_ms=step.timeout_ms,
        name=f"{phase}-{action_index}-{step_index}" if step.action == "screenshot" else None,
        phase=phase,
        action_index=action_index,
        step_index=step_index,
    )


def compile_device_actions(spec: OracleSpec, platform: Platform) -> tuple[ExecutablePlan, list[DeviceAction]]:
    """Compile ``spec`` and translate its UI and wait actions into device actions (plan coordinates kept)."""
    _, plan = compile_executable_plan(spec)
    actions: list[DeviceAction] = []
    for phase, phase_actions in plan.phases():
        for action_index, action in enumerate(phase_actions):
            if isinstance(action, UiAction):
                actions += [
                    _step_action(step, platform, phase, action_index, step_index)
                    for step_index, step in enumerate(action.steps)
                ]
            elif isinstance(action, WaitAction):
                actions.append(
                    DeviceAction(
                        kind="sleep", duration_ms=action.ms, phase=phase, action_index=action_index, step_index=0
                    )
                )
            else:
                raise UnsupportedPlan(
                    f"{phase}[{action_index}]: {action.kind} actions do not run on device runtimes "
                    "(only ui and wait actions)"
                )
    return plan, actions


def _error_code(error: str | None) -> str:
    return (error or "").split(":", 1)[0].strip()


async def run_plan(
    adapter: DeviceAdapter,
    session: DeviceSession,
    spec: OracleSpec,
    *,
    run_id: str,
    candidate_hash: str | None = None,
) -> ExecutionReceipt:
    """Execute the plan's UI steps on ``session`` and return the (still untrusted) execution receipt.

    The run stops at the first failed step (later steps would act on an unknown state). Device and driver
    failures are reported in ``infra.errors``, so the oracle classifies them as infrastructure outcomes
    that never count as a reproduction.
    """
    plan, actions = compile_device_actions(spec, adapter.platform)
    steps = {
        (phase, ai, si): step
        for phase, phase_actions in plan.phases()
        for ai, action in enumerate(phase_actions)
        if isinstance(action, UiAction)
        for si, step in enumerate(action.steps)
    }
    started = utcnow()
    observations = await adapter.run_actions(session, actions)
    finished = utcnow()
    ui: list[UiObservation] = []
    errors: list[str] = []
    for obs in observations:
        step = steps.get((obs.phase, obs.action_index, obs.step_index))
        if step is None:  # a wait action: no UI observation in the receipt
            continue
        ui.append(obs.model_copy(update={"selector": step.target}))
        if not obs.ok and _error_code(obs.error) in INFRA_ERROR_CODES:
            errors.append(f"{obs.phase}[{obs.action_index}].steps[{obs.step_index}]: {_error_code(obs.error)}")
    driven = [key for key in steps if key[0] in ("setup", "actions")]
    reached = sum(1 for u in ui if u.phase in ("setup", "actions"))
    return ExecutionReceipt(
        receipt_id=f"receipt-{run_id}-{uuid.uuid4().hex[:8]}",
        run_id=run_id,
        runtime_id=f"{adapter.platform}:{session.session_id}",
        candidate_hash=candidate_hash,
        started_at=started,
        finished_at=finished,
        infra=InfraStatus(runner_ok=not errors, browser_available=not errors, errors=errors),
        ui=ui,
        reached_actions=reached,
        total_actions=len(driven),
        evidence_refs=[u.screenshot_ref for u in ui if u.screenshot_ref],
    )
