# SPDX-License-Identifier: Apache-2.0
"""The bridge between approved oracle plans and device adapters (FP-18, FP-20, FT-14, FT-16)."""

from __future__ import annotations

from pathlib import Path

import pytest

from bugclone_devices.base import ActionFailed, DeviceAdapter
from bugclone_devices.models import (
    ActionOutcome,
    DeviceAction,
    DeviceConfig,
    DeviceSession,
    UiNode,
    find_node,
)
from bugclone_devices.oracle_plan import UnsupportedPlan, compile_device_actions, device_selector, run_plan
from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.oracle import OracleSpec, Selector
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport, DeviceProfile


def ship_spec(**kw: object) -> OracleSpec:
    data: dict[str, object] = {
        "oracle_id": "native-ship-quantity",
        "actions": [
            {
                "kind": "ui",
                "steps": [
                    {"action": "goto", "url": "/"},
                    {"action": "fill", "target": {"testid": "qty"}, "value": "3"},
                    {"action": "click", "target": {"testid": "ship"}},
                ],
            }
        ],
        "observe": [
            {"kind": "wait", "ms": 50},
            {"kind": "ui", "steps": [{"action": "wait_for", "target": {"testid": "status"}}]},
        ],
        "expected": [{"kind": "ui_text", "target": {"testid": "status"}, "equals": "Shipped: 3"}],
        "reference_failure": {
            "category": "ui_state",
            "predicate": "the status shows the shipped quantity",
            "failed_check_ids": ["rule-1"],
        },
    }
    data.update(kw)
    return OracleSpec.model_validate(data)


class ScreenAdapter(DeviceAdapter):
    """An in-memory device: one input, one button, one status line (``off_by`` is the defect)."""

    platform = "android"

    def __init__(self, tmp: Path, *, off_by: int = 0, crash_on: str | None = None) -> None:
        super().__init__(DeviceConfig(work_dir=tmp), host="linux")
        self.off_by = off_by
        self.crash_on = crash_on
        self.qty = ""
        self.status = ""
        self.performed: list[DeviceAction] = []
        self.sessions = 0
        self.resets = 0

    async def preflight(self, profile: DeviceProfile) -> list[CapabilityReport]:
        return [CapabilityReport(component="screen", level=SupportLevel.SUPPORTED, detail="in-memory device")]

    async def _start(self, profile: DeviceProfile, app_artifact: Path | None, session: DeviceSession) -> None:
        if app_artifact is not None:
            self.off_by = 1 if "defect" in app_artifact.name else 0
        self.qty = self.status = ""
        self.sessions += 1

    def nodes(self) -> list[UiNode]:
        return [
            UiNode(index=0, depth=0, resource_id="com.example.w:id/qty", text=self.qty),
            UiNode(index=1, depth=0, resource_id="com.example.w:id/ship", text="Ship"),
            UiNode(index=2, depth=0, resource_id="com.example.w:id/status", text=self.status),
        ]

    async def perform(self, session: DeviceSession, action: DeviceAction, index: int) -> ActionOutcome:
        self.performed.append(action)
        if self.crash_on == action.kind:
            raise ActionFailed("emulator_exited", "emulator exited with 1")
        node = find_node(self.nodes(), action.selector) if action.selector else None
        if action.kind == "type_text":
            self.qty = action.text or ""
        elif action.kind == "tap":
            self.status = f"Shipped: {int(self.qty) - self.off_by}"
        elif action.kind == "wait_for":
            return self.outcome(action, index, node is not None, text=node.text if node else None, visible=True)
        return self.outcome(action, index, True)

    async def collect_logs(self, session: DeviceSession) -> Path:
        return session.artifacts_dir / "log.txt"

    async def reset(self, session: DeviceSession) -> None:
        self.qty = self.status = ""
        self.resets += 1

    async def stop(self, session: DeviceSession) -> None:
        return None

    def manifest(self) -> AdapterManifest:
        raise NotImplementedError


def session(tmp: Path) -> DeviceSession:
    return DeviceSession(
        session_id="s1",
        profile_id="p",
        platform="android",
        device_id="emulator-5556",
        app_identifier="com.example.w",
        artifacts_dir=tmp,
    )


@pytest.mark.req("FP-18", "FP-20")
def test_plan_steps_compile_to_device_actions_with_plan_coordinates() -> None:
    plan, actions = compile_device_actions(ship_spec(), "android")
    assert plan.has_ui
    assert [(a.kind, a.phase, a.action_index, a.step_index) for a in actions] == [
        ("launch", "actions", 0, 0),
        ("type_text", "actions", 0, 1),
        ("tap", "actions", 0, 2),
        ("sleep", "observe", 0, 0),
        ("wait_for", "observe", 1, 0),
    ]
    assert actions[1].selector is not None and actions[1].selector.resource_id == "qty"
    assert actions[1].text == "3"
    assert actions[3].duration_ms == 50


@pytest.mark.req("FP-18", "FP-20", "TH-01")
def test_selectors_and_unsupported_steps_are_typed() -> None:
    assert device_selector(Selector(testid="qty", nth=1), "android").model_dump(exclude_none=True) == {
        "resource_id": "qty",
        "index": 1,
    }
    assert device_selector(Selector(css="#qty"), "electron").css == "#qty"
    assert device_selector(Selector(text="Ship"), "electron").text == "Ship"
    with pytest.raises(UnsupportedPlan, match="css"):
        device_selector(Selector(css="#qty"), "android")
    with pytest.raises(UnsupportedPlan, match="role"):
        device_selector(Selector(role="button", name="Ship"), "android")
    deep_link = ship_spec(actions=[{"kind": "ui", "steps": [{"action": "goto", "url": "/orders/1"}]}])
    with pytest.raises(UnsupportedPlan, match="goto"):
        compile_device_actions(deep_link, "android")
    select = ship_spec(actions=[{"kind": "ui", "steps": [{"action": "select", "target": {"testid": "x"}}]}])
    with pytest.raises(UnsupportedPlan, match="select"):
        compile_device_actions(select, "electron")
    http = ship_spec(
        requests={"get": {"path": "/api/orders"}},
        actions=[{"kind": "http", "request": "get"}],
    )
    with pytest.raises(UnsupportedPlan, match="http"):
        compile_device_actions(http, "android")


@pytest.mark.req("FP-18", "FT-14")
async def test_run_plan_returns_a_receipt_the_oracle_can_map_back_to_plan_steps(tmp_path: Path) -> None:
    adapter = ScreenAdapter(tmp_path, off_by=1)
    receipt = await run_plan(adapter, session(tmp_path), ship_spec(), run_id="run-a", candidate_hash="c1")
    assert receipt.run_id == "run-a" and receipt.candidate_hash == "c1"
    assert receipt.total_actions == 3 and receipt.reached_actions == 3
    assert [(u.phase, u.action_index, u.step_index, u.action) for u in receipt.ui] == [
        ("actions", 0, 0, "launch"),
        ("actions", 0, 1, "type_text"),
        ("actions", 0, 2, "tap"),
        ("observe", 1, 0, "wait_for"),
    ]  # the wait action produces no UI observation
    status = receipt.ui[-1]
    assert status.text == "Shipped: 2" and status.browser == "android"
    assert status.selector == Selector(testid="status")
    assert receipt.infra.runner_ok and receipt.infra.errors == []


@pytest.mark.req("FP-18", "FT-14", "T-11")
async def test_device_infrastructure_failures_are_reported_as_infrastructure(tmp_path: Path) -> None:
    adapter = ScreenAdapter(tmp_path, crash_on="tap")
    receipt = await run_plan(adapter, session(tmp_path), ship_spec(), run_id="run-b")
    assert receipt.reached_actions == 3 and receipt.total_actions == 3
    assert not receipt.ui[-1].ok
    assert receipt.infra.errors == ["actions[0].steps[2]: emulator_exited"]
    assert [a.kind for a in adapter.performed] == ["launch", "type_text", "tap"]  # stops at the failure
