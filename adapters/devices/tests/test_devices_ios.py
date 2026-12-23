# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import os
import plistlib
import sys
from pathlib import Path

import pytest

from bugclone_devices.base import ActionFailed
from bugclone_devices.ios import (
    IosSimulatorAdapter,
    XcuitestResult,
    parse_xcodebuild_output,
    parse_xcuitest_observations,
)
from bugclone_devices.models import DeviceAction, DeviceConfig, DeviceSelector, DeviceUnavailable
from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.platform import DeviceProfile

from .conftest import Call, FakeRunner, fail, ok

UDID = "6F2A1C3B-1D2E-4F5A-9B8C-7D6E5F4A3B2C"
RUNTIMES = {
    "runtimes": [
        {"identifier": "com.apple.CoreSimulator.SimRuntime.iOS-17-5", "version": "17.5", "isAvailable": True},
        {"identifier": "com.apple.CoreSimulator.SimRuntime.iOS-18-2", "version": "18.2", "isAvailable": False},
        {"identifier": "com.apple.CoreSimulator.SimRuntime.watchOS-10-5", "version": "10.5", "isAvailable": True},
    ]
}
DEVICE_TYPES = {
    "devicetypes": [
        {"name": "iPhone 15", "identifier": "com.apple.CoreSimulator.SimDeviceType.iPhone-15"},
        {"name": "iPad Air 11-inch (M2)", "identifier": "com.apple.CoreSimulator.SimDeviceType.iPad-Air-11-inch-M2"},
    ]
}
XCODEBUILD_OUT = """
Test Suite 'All tests' started at 2026-12-20 10:00:00.000.
Test Case '-[ShopUITests.CheckoutTests testConfirmShipment]' started.
Test Case '-[ShopUITests.CheckoutTests testConfirmShipment]' failed (3.210 seconds).
Test Case '-[ShopUITests.CheckoutTests testCartBadge]' passed (1.002 seconds).
** TEST FAILED **
"""


def profile(**kw: object) -> DeviceProfile:
    data: dict[str, object] = {
        "profile_id": "shop-ios",
        "platform": "ios",
        "os_version": "17.5",
        "app_identifier": "com.example.Shop",
        "automation_driver": "xcuitest",
        "locale": "de-DE",
        "timezone": "Europe/Berlin",
        "reset_policy": "fresh_snapshot",
        "architecture": "arm64",
    }
    data.update(kw)
    return DeviceProfile.model_validate(data)


def mac_runner() -> FakeRunner:
    runner = FakeRunner({"xcrun": "/usr/bin/xcrun", "xcodebuild": "/usr/bin/xcodebuild"})
    runner.on("xcrun", "--find simctl", ok("/Applications/Xcode.app/Contents/Developer/usr/bin/simctl\n"))
    runner.on("xcodebuild", "-version", ok("Xcode 16.2\nBuild version 16C5032a\n"))
    runner.on("xcrun", "simctl list runtimes --json", ok(json.dumps(RUNTIMES)))
    runner.on("xcrun", "simctl list devicetypes --json", ok(json.dumps(DEVICE_TYPES)))
    return runner


@pytest.mark.req("FP-19", "FT-15")
async def test_non_macos_host_is_blocked_with_remediation(tmp_path: Path) -> None:
    runner = FakeRunner()
    adapter = IosSimulatorAdapter(DeviceConfig(work_dir=tmp_path), runner, host="linux")
    reports = await adapter.preflight(profile())
    assert [(r.component, r.level) for r in reports] == [("ios-host", SupportLevel.BLOCKED)]
    assert "macOS" in (reports[0].remediation or "") and "redistribute" in (reports[0].remediation or "")
    with pytest.raises(DeviceUnavailable):
        await adapter.start(profile())
    assert runner.calls == []  # nothing was executed on an unsupported host


@pytest.mark.req("FP-19", "FT-15")
@pytest.mark.skipif(sys.platform == "darwin", reason="checks the honest BLOCKED result on non-macOS hosts")
async def test_this_host_reports_ios_blocked(tmp_path: Path) -> None:
    reports = await IosSimulatorAdapter(DeviceConfig(work_dir=tmp_path)).preflight(profile())
    assert reports[0].level == SupportLevel.BLOCKED and reports[0].component == "ios-host"


@pytest.mark.req("FP-19", "FT-15")
async def test_macos_preflight_checks_xcode_runtime_and_device_type(tmp_path: Path) -> None:
    runner = mac_runner()
    adapter = IosSimulatorAdapter(DeviceConfig(work_dir=tmp_path), runner, host="darwin")
    reports = {r.component: r for r in await adapter.preflight(profile())}
    assert reports["ios-xcode"].level == SupportLevel.SUPPORTED and reports["ios-xcode"].version == "16.2"
    assert reports["ios-runtime"].detail.endswith("iOS-17-5")
    assert reports["ios-device-type"].detail.endswith("iPhone-15")

    missing = {r.component: r for r in await adapter.preflight(profile(os_version="18.2", image_ref="iPhone 99"))}
    assert missing["ios-runtime"].level == SupportLevel.BLOCKED  # installed but unavailable
    assert "downloadPlatform" in (missing["ios-runtime"].remediation or "")
    assert missing["ios-device-type"].level == SupportLevel.UNSUPPORTED

    other = {r.component: r for r in await adapter.preflight(profile(automation_driver="appium", app_identifier="x"))}
    assert other["ios-driver"].level == SupportLevel.UNSUPPORTED and other["ios-app"].level == SupportLevel.UNSUPPORTED

    runner.on("xcodebuild", "-version", fail("You have not agreed to the Xcode license agreements", rc=69))
    blocked = {r.component: r for r in await adapter.preflight(profile())}
    assert blocked["ios-xcode"].level == SupportLevel.BLOCKED and "license" in (blocked["ios-xcode"].remediation or "")


@pytest.mark.req("FP-19", "FT-15")
async def test_simulator_lifecycle_xcuitest_reset_and_delete(tmp_path: Path) -> None:
    runner = mac_runner()
    app = tmp_path / "Shop.app"
    app.mkdir()
    container = tmp_path / "container" / "Shop.app"
    container.mkdir(parents=True)
    (container / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "Shop"}))
    xctestrun = tmp_path / "ShopUITests.xctestrun"
    xctestrun.write_text("<plist/>", encoding="utf-8")
    runner.on("xcrun", "simctl create bugclone-shop-ios-", ok(UDID + "\n"))
    runner.on("xcrun", f"simctl boot {UDID}", ok())
    runner.on("xcrun", f"simctl bootstatus {UDID} -b", ok("Device already booted\n"))
    runner.on("xcrun", f"simctl install {UDID}", ok())
    runner.on("xcrun", "simctl launch --terminate-running-process", ok("com.example.Shop: 4711\n"))
    runner.on("xcrun", f"simctl terminate {UDID}", fail("found nothing to terminate"))
    runner.on("xcrun", f"simctl io {UDID} screenshot --type=png", ok("Wrote screenshot\n"))
    runner.on("xcrun", f"simctl openurl {UDID} shop://orders/1", ok())
    runner.on("xcrun", f"simctl get_app_container {UDID} com.example.Shop app", ok(str(container) + "\n"))
    runner.on("xcrun", f"simctl spawn {UDID} log show", ok("10:00:00 Shop[4711] shipment confirmed\n"))
    runner.on("xcrun", f"simctl shutdown {UDID}", ok())
    runner.on("xcrun", f"simctl erase {UDID}", ok())
    runner.on("xcrun", f"simctl uninstall {UDID}", ok())
    runner.on("xcrun", f"simctl delete {UDID}", ok())
    runner.on("xcodebuild", "test-without-building", ok(XCODEBUILD_OUT, rc=65))

    adapter = IosSimulatorAdapter(DeviceConfig(work_dir=tmp_path / "work"), runner, host="darwin")
    session = await adapter.start(profile(), app)
    assert session.device_id == UDID
    assert runner.find("simctl install")[0].argv[-1] == str(app)

    obs = await adapter.run_actions(
        session,
        [
            DeviceAction(kind="launch"),
            DeviceAction(kind="open_url", url="shop://orders/1"),
            DeviceAction(kind="screenshot", name="orders"),
            DeviceAction(kind="terminate"),
            DeviceAction(kind="tap", selector=DeviceSelector(text="Confirm")),
        ],
    )
    assert [o.ok for o in obs] == [True, True, True, True, False]
    assert obs[4].error is not None and obs[4].error.startswith("requires_xcuitest")
    launch: Call = runner.find("simctl launch")[0]
    assert launch.argv[-4:] == ("-AppleLanguages", "(de)", "-AppleLocale", "de_DE")
    assert launch.env == {"SIMCTL_CHILD_TZ": "Europe/Berlin"}
    assert obs[2].screenshot_ref == "screenshots/002-orders.png"

    result = await adapter.run_xcuitest(session, xctestrun, only_testing=["ShopUITests/CheckoutTests"])
    assert not result.succeeded and result.exit_code == 65
    assert result.failed == ["ShopUITests.CheckoutTests/testConfirmShipment"]
    assert result.passed == ["ShopUITests.CheckoutTests/testCartBadge"]
    cmd = runner.find("test-without-building")[0].argv
    assert f"id={UDID}" in cmd and "-only-testing:ShopUITests/CheckoutTests" in cmd
    with pytest.raises(ActionFailed):
        await adapter.run_xcuitest(session, xctestrun, only_testing=["Shop; rm -rf ~"])

    log = await adapter.collect_logs(session)
    assert "shipment confirmed" in log.read_text(encoding="utf-8")
    assert runner.find("log show")[0].argv[-2:] == ("--predicate", 'process == "Shop"')

    await adapter.reset(session)  # fresh_snapshot: shutdown + erase + boot + reinstall
    order = [c.argv[2] for c in runner.calls if c.argv[:2] == ("xcrun", "simctl")]
    tail = order[order.index("erase") - 1 :]
    assert tail[:4] == ["shutdown", "erase", "boot", "bootstatus"] and tail[4] == "install"

    await adapter.stop(session)
    assert runner.find(f"simctl delete {UDID}") and "udid" not in session.resources
    calls = len(runner.calls)
    await adapter.stop(session)
    assert len(runner.calls) == calls  # idempotent


@pytest.mark.req("FP-19")
def test_xcodebuild_output_parsing_handles_swift_testing_names() -> None:
    passed, failed = parse_xcodebuild_output(
        XCODEBUILD_OUT + "Test case 'CheckoutSpec.confirmsOnce()' passed on 'iPhone 15' (0.1 seconds)\n"
    )
    assert "CheckoutSpec/confirmsOnce" in passed and failed == ["ShopUITests.CheckoutTests/testConfirmShipment"]


XCODEBUILD_EXECUTE_OUT = """
Test Suite 'All tests' started at 2026-12-22 10:00:00.000.
Test Case '-[CartUITests.CartUITests testTotalAfterDiscount]' started.
BUGCLONE_OBSERVATION cartTotal=81.00
    t =     3.10s BUGCLONE_OBSERVATION cartTotal=81.00
Test Case '-[CartUITests.CartUITests testTotalAfterDiscount]' passed (4.120 seconds).
** TEST EXECUTE SUCCEEDED **
"""


@pytest.mark.req("FP-19", "FT-15")
def test_xcuitest_observations_are_parsed_bounded_and_validated() -> None:
    noisy = (
        XCODEBUILD_EXECUTE_OUT
        + "BUGCLONE_OBSERVATION bad key=1\n"
        + "BUGCLONE_OBSERVATION 9lives=1\n"
        + "BUGCLONE_OBSERVATION huge="
        + "x" * 500
        + "\n"
        + "BUGCLONE_OBSERVATION subtotal=100.00  \r\n"
    )
    assert parse_xcuitest_observations(noisy) == {"cartTotal": "81.00", "subtotal": "100.00"}
    many = "".join(f"BUGCLONE_OBSERVATION k{i}=v\n" for i in range(100))
    assert len(parse_xcuitest_observations(many)) == 32  # bounded
    assert parse_xcuitest_observations("no markers here") == {}


@pytest.mark.req("FP-19", "FT-15")
def test_xcuitest_result_becomes_a_command_observation_for_the_oracle() -> None:
    result = XcuitestResult(
        exit_code=0,
        succeeded=True,
        passed=["CartUITests.CartUITests/testTotalAfterDiscount"],
        observations={"cartTotal": "81.00"},
    )
    obs = result.to_command_observation("xcuitest")
    assert obs.phase == "actions" and obs.command == "xcuitest" and obs.exit_code == 0 and not obs.timed_out
    assert obs.json_body == {
        "succeeded": True,
        "passed": ["CartUITests.CartUITests/testTotalAfterDiscount"],
        "failed": [],
        "observations": {"cartTotal": "81.00"},
    }
    assert obs.stdout_excerpt == "" and obs.stderr_excerpt == ""  # no raw simulator output in receipts
    timed_out = XcuitestResult(exit_code=None, succeeded=False, timed_out=True).to_command_observation("xcuitest")
    assert timed_out.timed_out and timed_out.exit_code is None


@pytest.mark.req("FP-19", "FT-15")
async def test_run_xcuitest_returns_the_observations_reported_by_the_ui_test(tmp_path: Path) -> None:
    runner = mac_runner()
    app = tmp_path / "Cart.app"
    app.mkdir()
    xctestrun = tmp_path / "Cart.xctestrun"
    xctestrun.write_text("<plist/>", encoding="utf-8")
    runner.on("xcrun", "simctl create bugclone-cart-ios-", ok(UDID + "\n"))
    runner.on("xcrun", f"simctl boot {UDID}", ok())
    runner.on("xcrun", f"simctl bootstatus {UDID} -b", ok())
    runner.on("xcrun", f"simctl install {UDID}", ok())
    runner.on("xcrun", f"simctl shutdown {UDID}", ok())
    runner.on("xcrun", f"simctl delete {UDID}", ok())
    runner.on("xcodebuild", "test-without-building", ok(XCODEBUILD_EXECUTE_OUT))
    adapter = IosSimulatorAdapter(DeviceConfig(work_dir=tmp_path / "work"), runner, host="darwin")
    session = await adapter.start(profile(profile_id="cart-ios", app_identifier="test.bugclone.cart"), app)
    try:
        result = await adapter.run_xcuitest(session, xctestrun)
    finally:
        await adapter.stop(session)
    assert result.observations == {"cartTotal": "81.00"}
    assert result.passed == ["CartUITests.CartUITests/testTotalAfterDiscount"] and result.failed == []


@pytest.mark.req("FP-19", "FT-15")
async def test_test_without_building_success_banner_counts_as_success(tmp_path: Path) -> None:
    """Real ``xcodebuild test-without-building`` ends with ``** TEST EXECUTE SUCCEEDED **`` (seen on macos-15)."""
    runner = mac_runner()
    app = tmp_path / "Cart.app"
    app.mkdir()
    xctestrun = tmp_path / "Cart.xctestrun"
    xctestrun.write_text("<plist/>", encoding="utf-8")
    for needle in ("simctl boot", "simctl bootstatus", "simctl install", "simctl shutdown", "simctl delete"):
        runner.on("xcrun", needle, ok())
    runner.on("xcrun", "simctl create bugclone-cart-ios-", ok(UDID + "\n"))
    adapter = IosSimulatorAdapter(DeviceConfig(work_dir=tmp_path / "work"), runner, host="darwin")
    session = await adapter.start(profile(profile_id="cart-ios", app_identifier="test.bugclone.cart"), app)
    try:
        runner.on("xcodebuild", "test-without-building", ok(XCODEBUILD_EXECUTE_OUT))
        assert (await adapter.run_xcuitest(session, xctestrun)).succeeded
        failed_banner = XCODEBUILD_EXECUTE_OUT.replace("** TEST EXECUTE SUCCEEDED **", "** TEST EXECUTE FAILED **")
        runner.on("xcodebuild", "test-without-building", ok(failed_banner, rc=65))
        assert not (await adapter.run_xcuitest(session, xctestrun)).succeeded
        runner.on("xcodebuild", "test-without-building", ok(XCODEBUILD_EXECUTE_OUT.replace("** TEST", "** BUILD")))
        assert not (await adapter.run_xcuitest(session, xctestrun)).succeeded  # no success banner at all
    finally:
        await adapter.stop(session)


@pytest.mark.req("FP-19", "FT-15", "FR-25")
async def test_xcodebuild_failing_before_any_test_result_is_an_infrastructure_error(tmp_path: Path) -> None:
    """Seen on macos-15-intel: ``Testing started``, then exit 65 and no test case result at all."""
    runner = mac_runner()
    app = tmp_path / "Cart.app"
    app.mkdir()
    xctestrun = tmp_path / "Cart.xctestrun"
    xctestrun.write_text("<plist/>", encoding="utf-8")
    for needle in ("simctl boot", "simctl bootstatus", "simctl install", "simctl shutdown", "simctl delete"):
        runner.on("xcrun", needle, ok())
    runner.on("xcrun", "simctl create bugclone-cart-ios-", ok(UDID + "\n"))
    adapter = IosSimulatorAdapter(DeviceConfig(work_dir=tmp_path / "work"), runner, host="darwin")
    session = await adapter.start(profile(profile_id="cart-ios", app_identifier="test.bugclone.cart"), app)
    try:
        runner.on("xcodebuild", "test-without-building", ok("Running tests...\n\nTesting started\n", rc=65))
        lost = await adapter.run_xcuitest(session, xctestrun)
        assert not lost.succeeded and lost.passed == [] and lost.failed == []
        assert lost.infra_error is not None and "65" in lost.infra_error
        failed_case = XCODEBUILD_EXECUTE_OUT.replace("passed", "failed").replace(
            "** TEST EXECUTE SUCCEEDED **", "** TEST EXECUTE FAILED **"
        )
        runner.on("xcodebuild", "test-without-building", ok(failed_case, rc=65))
        judged = await adapter.run_xcuitest(session, xctestrun)
        assert judged.failed and judged.infra_error is None  # a failing test is a result, not infrastructure
        runner.on("xcodebuild", "test-without-building", ok(XCODEBUILD_EXECUTE_OUT))
        assert (await adapter.run_xcuitest(session, xctestrun)).infra_error is None
    finally:
        await adapter.stop(session)


UI_QUERY_TIMEOUT_OUT = """\
Test Case '-[CartUITests.CartUITests testTotalAfterDiscount]' started.
    t =    63.45s Waiting 60.0s for "cart.subtotal" StaticText to exist
/Users/runner/CartUITests.swift:22: error: -[CartUITests.CartUITests testTotalAfterDiscount] : \
Failed to get matching snapshots: Timed out while evaluating UI query.
Test Case '-[CartUITests.CartUITests testTotalAfterDiscount]' failed (108.965 seconds).
** TEST EXECUTE FAILED **
"""


@pytest.mark.req("FP-19", "FT-15", "FR-25")
async def test_xctest_automation_timeouts_are_infrastructure_errors(tmp_path: Path) -> None:
    """Seen on macos-15-intel: XCTest cannot snapshot the UI or synthesize a tap; the app was not judged."""
    runner = mac_runner()
    app = tmp_path / "Cart.app"
    app.mkdir()
    xctestrun = tmp_path / "Cart.xctestrun"
    xctestrun.write_text("<plist/>", encoding="utf-8")
    for needle in ("simctl boot", "simctl bootstatus", "simctl install", "simctl shutdown", "simctl delete"):
        runner.on("xcrun", needle, ok())
    runner.on("xcrun", "simctl create bugclone-cart-ios-", ok(UDID + "\n"))
    adapter = IosSimulatorAdapter(DeviceConfig(work_dir=tmp_path / "work"), runner, host="darwin")
    session = await adapter.start(profile(profile_id="cart-ios", app_identifier="test.bugclone.cart"), app)
    try:
        runner.on("xcodebuild", "test-without-building", ok(UI_QUERY_TIMEOUT_OUT, rc=65))
        lost = await adapter.run_xcuitest(session, xctestrun)
        assert lost.failed and not lost.succeeded and lost.observations == {}
        assert lost.infra_error is not None and "evaluating UI query" in lost.infra_error
        # A tap XCTest could not synthesize after a first observation: the scenario did not reach its action.
        tap = UI_QUERY_TIMEOUT_OUT.replace("    t =", "BUGCLONE_OBSERVATION cartSubtotal=100.00\n    t =", 1).replace(
            "Failed to get matching snapshots: Timed out while evaluating UI query.",
            'Failed to tap "cart.applyDiscount" Button: Timed out while synthesizing event.',
        )
        runner.on("xcodebuild", "test-without-building", ok(tap, rc=65))
        untapped = await adapter.run_xcuitest(session, xctestrun)
        assert untapped.observations == {"cartSubtotal": "100.00"}
        assert untapped.infra_error is not None and "synthesizing event" in untapped.infra_error
        # Any other failure reason is a result, with or without observations.
        for prefix in ("", "BUGCLONE_OBSERVATION cartSubtotal=100.00\n"):
            asserted = UI_QUERY_TIMEOUT_OUT.replace("    t =", prefix + "    t =", 1).replace(
                "Failed to get matching snapshots: Timed out while evaluating UI query.", "the cart did not render"
            )
            runner.on("xcodebuild", "test-without-building", ok(asserted, rc=65))
            assert (await adapter.run_xcuitest(session, xctestrun)).infra_error is None
        mixed = UI_QUERY_TIMEOUT_OUT.replace(
            "** TEST EXECUTE FAILED **",
            "/Users/runner/CartUITests.swift:30: error: the total is missing\n** TEST EXECUTE FAILED **",
        )
        runner.on("xcodebuild", "test-without-building", ok(mixed, rc=65))
        assert (await adapter.run_xcuitest(session, xctestrun)).infra_error is None
    finally:
        await adapter.stop(session)


@pytest.mark.e2e
@pytest.mark.slow
@pytest.mark.req("FP-19", "FT-15")
async def test_real_ios_simulator_clean_case(tmp_path: Path) -> None:
    """Runs only on an authorized macOS worker with BUGCLONE_TEST_IOS_APP (a simulator .app build)."""
    app = os.environ.get("BUGCLONE_TEST_IOS_APP")
    bundle = os.environ.get("BUGCLONE_TEST_IOS_BUNDLE", "com.example.Shop")
    os_version = os.environ.get("BUGCLONE_TEST_IOS_VERSION", "17.5")
    adapter = IosSimulatorAdapter(DeviceConfig(work_dir=tmp_path))
    prof = profile(app_identifier=bundle, os_version=os_version, locale="en-US", timezone="UTC")
    reports = await adapter.preflight(prof)
    blocked = [f"{r.component}: {r.detail}" for r in reports if r.level != SupportLevel.SUPPORTED]
    if blocked or not app:
        pytest.skip("real iOS simulator unavailable: " + ("; ".join(blocked) or "BUGCLONE_TEST_IOS_APP not set"))
    session = await adapter.start(prof, Path(app))
    try:
        obs = await adapter.run_actions(session, [DeviceAction(kind="launch"), DeviceAction(kind="screenshot")])
        assert all(o.ok for o in obs)
        await adapter.reset(session)
    finally:
        await adapter.stop(session)
