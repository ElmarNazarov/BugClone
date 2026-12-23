# SPDX-License-Identifier: Apache-2.0
"""Device runs through the product path (Master §19.8 native demo cases; FP-18..20, FT-14..16, FT-24).

API -> run -> worker -> device adapter -> oracle -> verification gate -> signed device capsule -> offline replay.
The device is a scripted adapter double of the synthetic "ship a quantity" app of ``examples/native-defect``:
the defect build reports ``Shipped: N-1``, the fixed build ``Shipped: N``. Everything else is the real stack.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
import threading
import zipfile
from pathlib import Path
from typing import Any

import pytest
from orch_testkit import REPO_ROOT
from sqlalchemy import func, select

from bugclone_api.db.models import Artifact, Capsule, OracleRun
from bugclone_api.services.artifacts import to_ref
from bugclone_devices.base import DeviceAdapter
from bugclone_devices.models import ActionOutcome, DeviceAction, DeviceConfig, DeviceSession, report
from bugclone_devices.target import build_digest
from bugclone_domain.enums import ExitCode, OracleOutcome, RunStatus, SupportLevel, Verdict
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport, DeviceProfile
from bugclone_orchestrator import replay_capsule
from bugclone_orchestrator.signing import public_key

ORACLE = json.loads((REPO_ROOT / "examples" / "native-defect" / "oracle.json").read_text(encoding="utf-8"))
APP_ID = "com.example.bugclone.warehouse"


class ShipAppAdapter(DeviceAdapter):
    """Scripted device: the variant comes from the installed build's bytes (``defect`` or ``fixed``)."""

    def __init__(self, config: DeviceConfig, *, platform: str = "android", blocked: bool = False) -> None:
        super().__init__(config)
        self.platform = platform  # type: ignore[assignment]
        self.blocked = blocked
        self.started: list[str] = []
        self.resets = 0
        self.stopped: list[str] = []
        self.state: dict[str, dict[str, Any]] = {}
        self.tool_versions = {"ship-app-double": "1"}
        self.threads: set[int | None] = set()
        self.fail_ship_at: set[int] = set()  # 1-based count of ship taps that fail (flaky device double)
        self.ship_taps = 0

    async def preflight(self, profile: DeviceProfile) -> list[CapabilityReport]:
        if self.blocked:
            return [report("fake-sdk", SupportLevel.BLOCKED, "the device SDK is not installed", "install the SDK")]
        return [report("fake-sdk", SupportLevel.SUPPORTED, "scripted device")]

    async def _start(self, profile: DeviceProfile, app_artifact: Path | None, session: DeviceSession) -> None:
        self.threads.add(threading.get_ident())
        path = app_artifact or Path(str(profile.image_ref))
        variant = (path if path.is_file() else path / "ship.js").read_text(encoding="utf-8").strip()
        data = session.artifacts_dir / "user-data"
        data.mkdir(parents=True)
        session.resources["user_data_dir"] = str(data)
        session.device_id = f"fake-{session.session_id}"
        self.state[session.session_id] = {"variant": variant}
        self.started.append(variant)

    async def perform(self, session: DeviceSession, action: DeviceAction, index: int) -> ActionOutcome:
        self.threads.add(threading.get_ident())
        state = self.state[session.session_id]
        target = action.selector.resource_id if action.selector is not None else None
        if action.kind == "type_text" and target == "qty":
            state["qty"] = int(action.text or "0")
        elif action.kind == "tap" and target == "ship":
            self.ship_taps += 1
            if self.ship_taps in self.fail_ship_at:
                return self.outcome(action, index, False, error="element_not_found: resource-id ship")
            qty = int(state.get("qty", 0))
            state["status"] = f"Shipped: {qty - 1 if state['variant'] == 'defect' else qty}"
        elif action.kind in ("wait_for", "assert_visible", "assert_text") and target == "status":
            return self.outcome(action, index, True, text=str(state.get("status", "")), visible=True)
        return self.outcome(action, index, True)

    async def collect_logs(self, session: DeviceSession) -> Path:
        return session.artifacts_dir

    async def reset(self, session: DeviceSession) -> None:
        self.resets += 1
        variant = self.state[session.session_id]["variant"]
        self.state[session.session_id] = {"variant": variant}

    async def stop(self, session: DeviceSession) -> None:
        if session.resources.get("user_data_dir"):
            shutil.rmtree(session.resources["user_data_dir"], ignore_errors=True)
        self.stopped.append(session.session_id)

    def manifest(self) -> AdapterManifest:
        return AdapterManifest(kind="device", name="ship-app-double", version="0.0.1")


@dataclasses.dataclass
class Devices:
    root: Path
    adapters: list[ShipAppAdapter] = dataclasses.field(default_factory=list)
    blocked: bool = False
    fail_ship_at: frozenset[int] = frozenset()

    def factory(self, profile: DeviceProfile, config: DeviceConfig) -> ShipAppAdapter:
        adapter = ShipAppAdapter(config, platform=profile.platform, blocked=self.blocked)
        adapter.fail_ship_at = set(self.fail_ship_at)
        self.adapters.append(adapter)
        return adapter

    @property
    def started(self) -> list[str]:
        return [v for a in self.adapters for v in a.started]


def make_builds(root: Path) -> None:
    (root / "android").mkdir(parents=True, exist_ok=True)
    (root / "android" / "defect.apk").write_text("defect\n", encoding="utf-8")
    (root / "android" / "fixed.apk").write_text("fixed\n", encoding="utf-8")


def device_target(
    root: Path, *, case: str = "android/defect.apk", control: str = "android/fixed.apk"
) -> dict[str, Any]:
    profile = {
        "profile_id": "native-defect-android",
        "platform": "android",
        "os_version": "34",
        "image_ref": "system-images;android-34;default;x86_64",
        "app_identifier": APP_ID,
        "automation_driver": "uiautomator2",
        "reset_policy": "wipe_data",
    }
    return {
        "profile": profile,
        "case_build": {"path": case, "sha256": build_digest(root / case)},
        "control_build": {"path": control, "sha256": build_digest(root / control)},
    }


async def device_stack(stack: Any, devices: Devices) -> None:
    config = dataclasses.replace(stack.ctx.config, device_builds_dir=str(devices.root))
    stack.ctx = stack.with_context(config=config, device_adapter_factory=devices.factory)


async def submit_device_plan(stack: Any, case_id: str, target: dict[str, Any], plan_id: str = "ship-plan") -> str:
    plan = {
        "plan_id": plan_id,
        "case_id": case_id,
        "oracle": ORACLE,
        "provenance": {"planner": "human"},
        "device": target,
    }
    out = await stack.post(f"/cases/{case_id}/plans", {"plan": plan})
    assert out["plan"]["device"]["case_build"]["sha256"] == target["case_build"]["sha256"]
    approval = await stack.get(f"/approvals/{out['plan_approval_id']}")
    assert approval is not None
    # the reviewed scope names the device host and both pinned build digests
    assert approval["scope"]["destinations"] == [f"device-host:{target['profile']['platform']}"]
    assert target["case_build"]["sha256"] in approval["scope"]["materials"]
    assert target["control_build"]["sha256"] in approval["scope"]["materials"]
    await stack.approve(str(out["plan_approval_id"]))
    return str(out["plan"]["plan_id"])


async def run_device_case(stack: Any, target: dict[str, Any]) -> tuple[str, str]:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    case = await stack.case(project, source)
    plan_id = await submit_device_plan(stack, case, target)
    run_id = await stack.start_run(case, plan_id=plan_id)
    await stack.drain()
    return case, run_id


async def capsule_file(stack: Any, run_id: str, dest: Path) -> Path:
    async with stack.ctx.database.session() as session:
        capsule = (await session.execute(select(Capsule).where(Capsule.run_id == run_id))).scalar_one()
        assert capsule.capsule_artifact_id is not None, await stack.explain(run_id)
        artifact = await session.get(Artifact, capsule.capsule_artifact_id)
        assert artifact is not None
        ref = to_ref(artifact)
    bcz = dest / "device.bcz"
    await stack.ctx.artifacts.copy_to_path(ref, bcz)
    return bcz


@pytest.mark.req("FP-18", "FR-21", "FR-25", "FR-29", "FT-14", "FT-24")
async def test_device_case_is_verified_packaged_and_replayed_offline(stack_factory: Any, short_tmp: Path) -> None:
    devices = Devices(short_tmp / "builds")
    make_builds(devices.root)
    async with stack_factory() as stack:
        await device_stack(stack, devices)
        _, run_id = await run_device_case(stack, device_target(devices.root))
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
        assert devices.started == ["defect", "fixed"]  # case session, then the control build
        assert devices.adapters[0].resets == 3  # a reset before each independent replay
        # device work runs off the worker's event loop, so a slow or blocking device tool cannot starve the run
        # lease renewal (a lost lease restarts the run while the old driver still holds the device)
        assert threading.main_thread().ident not in devices.adapters[0].threads
        report_body = await stack.get(f"/runs/{run_id}/report")
        assert report_body is not None
        async with stack.ctx.database.session() as session:
            oracle_runs = (
                await session.execute(select(func.count()).select_from(OracleRun).where(OracleRun.run_id == run_id))
            ).scalar_one()
        assert oracle_runs == 5  # baseline, three replays, negative control

        bcz = await capsule_file(stack, run_id, short_tmp)
        with zipfile.ZipFile(bcz) as zf:
            names = set(zf.namelist())
            target = json.loads(zf.read("app/device-target.json"))
            readme = zf.read("README.md").decode("utf-8")
        assert {"tests/oracle.yaml", "evidence/normalized-reference.json", "app/launch-template.yaml"} <= names
        assert target["case_build"]["path"] == "android/defect.apk"
        assert not any(name.endswith(".apk") for name in names)  # builds stay on the device host
        assert "--device-builds" in readme
        replayed = Devices(devices.root)
        pub = public_key(stack.home)
        assert pub is not None
        replay = await replay_capsule(
            bcz,
            home=stack.home,
            public_key_pem=pub,
            require_signature=True,
            device_builds=devices.root,
            device_adapter_factory=replayed.factory,
        )
        assert replay.status == "COMPLETED", replay.message
        assert replay.verdict == Verdict.VERIFIED_REPRODUCTION
        assert replay.matches_capsule is True and replay.signature_verified is True
        assert [r.outcome for r in replay.results] == [OracleOutcome.MATCHED_FAILURE] * 3
        assert replay.negative_control is not None and replay.negative_control.outcome == OracleOutcome.PASS
        assert replay.exit_code == int(ExitCode.DEFECT_REPRODUCED)
        assert replayed.started == ["defect", "fixed"]
        assert all(check.ok for check in replay.prerequisites)


@pytest.mark.req("FP-18", "FR-25", "FT-14")
async def test_fixed_build_as_the_case_is_no_reproduction_without_a_capsule(
    stack_factory: Any, short_tmp: Path
) -> None:
    devices = Devices(short_tmp / "builds")
    make_builds(devices.root)
    async with stack_factory() as stack:
        await device_stack(stack, devices)
        target = device_target(devices.root, case="android/fixed.apk")
        _, run_id = await run_device_case(stack, target)
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.COMPLETED.value, await stack.explain(run_id)
        assert run["verdict"] == Verdict.NO_REPRODUCTION.value, await stack.explain(run_id)
        async with stack.ctx.database.session() as session:
            capsule = (await session.execute(select(Capsule).where(Capsule.run_id == run_id))).scalar_one_or_none()
        assert capsule is None


@pytest.mark.req("FP-18", "FP-28", "FT-24")
async def test_device_replay_refuses_missing_builds_before_any_device_starts(
    stack_factory: Any, short_tmp: Path
) -> None:
    devices = Devices(short_tmp / "builds")
    make_builds(devices.root)
    async with stack_factory() as stack:
        await device_stack(stack, devices)
        _, run_id = await run_device_case(stack, device_target(devices.root))
        bcz = await capsule_file(stack, run_id, short_tmp)
        other = Devices(short_tmp / "elsewhere")
        (other.root / "android").mkdir(parents=True)
        (other.root / "android" / "defect.apk").write_text("defect, rebuilt\n", encoding="utf-8")
        replay = await replay_capsule(
            bcz, home=stack.home, device_builds=other.root, device_adapter_factory=other.factory
        )
        assert replay.status == "FAILED" and replay.blocked is True
        assert replay.error_code == "PREREQUISITES_MISSING"
        failed = {c.name: c.found for c in replay.prerequisites if not c.ok}
        assert failed == {
            "case_build:android/defect.apk": "digest_mismatch",
            "control_build:android/fixed.apk": "build_missing",
        }
        assert other.started == []


@pytest.mark.req("FP-18", "FR-25", "FT-14")
async def test_a_build_that_differs_from_the_approved_digest_fails_before_the_device(
    stack_factory: Any, short_tmp: Path
) -> None:
    devices = Devices(short_tmp / "builds")
    make_builds(devices.root)
    async with stack_factory() as stack:
        await device_stack(stack, devices)
        target = device_target(devices.root)
        (devices.root / "android" / "defect.apk").write_text("defect, rebuilt after approval\n", encoding="utf-8")
        _, run_id = await run_device_case(stack, target)
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.FAILED.value, await stack.explain(run_id)
        assert "digest_mismatch" in await stack.explain(run_id)
        assert devices.adapters == []  # no adapter was even created


@pytest.mark.req("FP-18", "FT-14")
async def test_an_unsupported_device_host_fails_with_remediation_never_simulated(
    stack_factory: Any, short_tmp: Path
) -> None:
    devices = Devices(short_tmp / "builds", blocked=True)
    make_builds(devices.root)
    async with stack_factory() as stack:
        await device_stack(stack, devices)
        _, run_id = await run_device_case(stack, device_target(devices.root))
        run = await stack.run(run_id)
        assert run["status"] == RunStatus.FAILED.value, await stack.explain(run_id)
        explained = await stack.explain(run_id)
        assert "install the SDK" in explained
        assert devices.started == []


@pytest.mark.req("FP-18", "FR-25", "FR-29", "FT-14")
async def test_a_device_replay_that_does_not_complete_explains_the_failed_action(
    stack_factory: Any, short_tmp: Path
) -> None:
    devices = Devices(short_tmp / "builds")
    make_builds(devices.root)
    async with stack_factory() as stack:
        await device_stack(stack, devices)
        _, run_id = await run_device_case(stack, device_target(devices.root))
        bcz = await capsule_file(stack, run_id, short_tmp)
        flaky = Devices(devices.root, fail_ship_at=frozenset({2}))  # the second replay's tap does not land
        replay = await replay_capsule(
            bcz,
            home=stack.home,
            public_key_pem=public_key(stack.home),
            require_signature=True,
            device_builds=devices.root,
            device_adapter_factory=flaky.factory,
        )
    assert replay.status == "COMPLETED"
    assert replay.verdict == Verdict.CANDIDATE  # 2/3: the gate refuses to verify, nothing is retried silently
    assert replay.matches_capsule is False
    assert [r.outcome for r in replay.results] == [
        OracleOutcome.MATCHED_FAILURE,
        OracleOutcome.INCONCLUSIVE,
        OracleOutcome.MATCHED_FAILURE,
    ]
    explained = [line for line in replay.limitations if "element_not_found" in line]
    assert len(explained) == 1 and "INCONCLUSIVE" in explained[0], replay.limitations
