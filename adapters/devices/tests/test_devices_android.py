# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from bugclone_devices.android import (
    AndroidEmulatorAdapter,
    escape_input_text,
    parse_ui_dump,
    resolve_keycode,
    system_image_package,
)
from bugclone_devices.base import ActionFailed
from bugclone_devices.commands import SubprocessRunner
from bugclone_devices.models import DeviceAction, DeviceConfig, DeviceSelector, DeviceUnavailable, find_node
from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.platform import DeviceProfile

from .conftest import PNG, Call, FakeRunner, fail, ok

UI_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0">
  <node index="0" text="" resource-id="" class="android.widget.FrameLayout" package="com.example.shop"
        content-desc="" clickable="false" enabled="true" focused="false" bounds="[0,0][1080,2400]">
    <node index="0" text="Order quantity" resource-id="com.example.shop:id/qty" class="android.widget.EditText"
          package="com.example.shop" content-desc="" clickable="true" enabled="true" focused="false"
          bounds="[100,400][980,520]" />
    <node index="1" text="Confirm shipment" resource-id="com.example.shop:id/confirm"
          class="android.widget.Button" package="com.example.shop" content-desc="confirm" clickable="true"
          enabled="true" focused="false" bounds="[100,600][500,700]" />
    <node index="2" text="Shipped: 1" resource-id="com.example.shop:id/status" class="android.widget.TextView"
          package="com.example.shop" content-desc="" clickable="false" enabled="true" focused="false"
          bounds="[100,800][980,860]" />
  </node>
</hierarchy>
UI hierarchy dumped to: /sdcard/bugclone_ui.xml"""


def profile(**kw: object) -> DeviceProfile:
    data: dict[str, object] = {
        "profile_id": "shop-android",
        "platform": "android",
        "os_version": "14",
        "app_identifier": "com.example.shop",
        "automation_driver": "uiautomator2",
        "locale": "de-DE",
        "timezone": "Europe/Berlin",
        "viewport": (1080, 2400),
        "reset_policy": "wipe_data",
    }
    data.update(kw)
    return DeviceProfile.model_validate(data)


def fake_sdk(tmp_path: Path, *, image: bool = True) -> tuple[Path, FakeRunner]:
    sdk = tmp_path / "sdk"
    (sdk / "platform-tools").mkdir(parents=True)
    if image:
        (sdk / "system-images" / "android-34" / "google_apis" / "x86_64").mkdir(parents=True)
    runner = FakeRunner(
        {
            "adb": sdk / "platform-tools" / "adb",
            "emulator": sdk / "emulator" / "emulator",
            "avdmanager": sdk / "cmdline-tools" / "latest" / "bin" / "avdmanager",
            "sdkmanager": sdk / "cmdline-tools" / "latest" / "bin" / "sdkmanager",
        }
    )
    runner.on("adb", "version", ok("Android Debug Bridge version 1.0.41\nVersion 35.0.2-12147458\n"))
    runner.on("emulator", "-version", ok("INFO | Android emulator version 35.2.10.0 (build_id 12414864)\n"))
    runner.on("emulator", "-accel-check", ok("accel:\n0\nWHPX(10.0.26100) is installed and usable.\naccel\n"))
    return sdk, runner


@pytest.mark.req("FP-18", "FT-14")
async def test_preflight_is_blocked_with_remediation_on_a_host_without_sdk(tmp_path: Path) -> None:
    runner = SubprocessRunner(path_override=str(tmp_path))  # nothing on PATH, no ANDROID_HOME
    adapter = AndroidEmulatorAdapter(DeviceConfig(work_dir=tmp_path), runner, env={})
    reports = await adapter.preflight(profile())
    sdk = next(r for r in reports if r.component == "android-sdk")
    assert sdk.level == SupportLevel.BLOCKED and "ANDROID_HOME" in (sdk.remediation or "")
    with pytest.raises(DeviceUnavailable) as exc:
        await adapter.start(profile())
    assert any(r.component == "android-sdk" for r in exc.value.reports)
    assert os.listdir(tmp_path) == []  # nothing was provisioned


@pytest.mark.req("FP-18")
def test_system_image_resolution() -> None:
    assert system_image_package(profile()) == "system-images;android-34;google_apis;x86_64"
    assert system_image_package(profile(os_version="35", architecture="arm64")).endswith(
        "android-35;google_apis;arm64-v8a"
    )
    assert system_image_package(profile(image_ref="system-images;android-33;default;x86_64")).endswith("default;x86_64")
    with pytest.raises(ValueError):
        system_image_package(profile(image_ref="system-images;android-33;default;x86_64;rm -rf"))
    with pytest.raises(ValueError):
        system_image_package(profile(os_version="Cupcake"))


@pytest.mark.req("FP-18", "FT-14")
async def test_preflight_reports_each_prerequisite(tmp_path: Path) -> None:
    sdk, runner = fake_sdk(tmp_path)
    adapter = AndroidEmulatorAdapter(DeviceConfig(work_dir=tmp_path / "w"), runner, env={"ANDROID_HOME": str(sdk)})
    reports = {r.component: r for r in await adapter.preflight(profile())}
    assert reports["android-sdk"].level == SupportLevel.SUPPORTED
    assert reports["android-sdk"].version == "adb 35.0.2-12147458, emulator 35.2.10.0"
    assert reports["android-system-image"].level == SupportLevel.SUPPORTED
    assert reports["android-acceleration"].level == SupportLevel.SUPPORTED

    runner.on("emulator", "-accel-check", fail("WHPX is not installed", rc=1))
    reports = {r.component: r for r in await adapter.preflight(profile(os_version="35", automation_driver="appium"))}
    assert reports["android-acceleration"].level == SupportLevel.BLOCKED
    assert reports["android-system-image"].level == SupportLevel.BLOCKED
    assert 'sdkmanager "system-images;android-35;google_apis;x86_64"' in (
        reports["android-system-image"].remediation or ""
    )
    assert reports["android-driver"].level == SupportLevel.UNSUPPORTED
    bad = {r.component: r for r in await adapter.preflight(profile(app_identifier="not a package"))}
    assert bad["android-app"].level == SupportLevel.UNSUPPORTED


@pytest.mark.req("FP-18", "FT-14")
async def test_preflight_names_the_tool_that_failed_to_run(tmp_path: Path) -> None:
    """A blocked SDK report must say which tool failed and how, so the worker can be fixed (no opaque BLOCKED)."""
    sdk, runner = fake_sdk(tmp_path)
    runner.on("emulator", "-version", fail("PANIC: Missing emulator engine program for 'x86_64' CPU.", rc=1))
    adapter = AndroidEmulatorAdapter(DeviceConfig(work_dir=tmp_path / "w"), runner, env={"ANDROID_HOME": str(sdk)})
    reports = {r.component: r for r in await adapter.preflight(profile())}
    detail = reports["android-sdk"].detail
    assert reports["android-sdk"].level == SupportLevel.BLOCKED
    assert "emulator -version exited 1" in detail and "Missing emulator engine program" in detail
    assert "adb" not in detail.split(":")[0]

    def slow(call: Call) -> object:
        from bugclone_devices.commands import CommandResult

        return CommandResult(argv=(), returncode=None, timed_out=True)

    runner.on("adb", "version", slow)  # type: ignore[arg-type]
    reports = {r.component: r for r in await adapter.preflight(profile())}
    assert "adb version timed out" in reports["android-sdk"].detail


def scripted_device(runner: FakeRunner) -> dict[str, int]:
    state = {"boot_polls": 0, "dumps": 0, "cleared": 0}

    def boot(call: Call) -> object:
        state["boot_polls"] += 1
        return ok("1\n" if state["boot_polls"] >= 2 else "\n")

    def clear(call: Call) -> object:
        state["cleared"] += 1
        return ok("Success\n")

    runner.on("avdmanager", "create avd", ok("Auto-selecting single ABI x86_64\n"))
    runner.on("avdmanager", "delete avd", ok("AVD deleted\n"))
    runner.on("adb", "devices", ok("List of devices attached\nemulator-5554\tdevice\n"))
    runner.on("adb", "getprop sys.boot_completed", boot)  # type: ignore[arg-type]
    runner.on("adb", "getprop persist.sys.locale", ok("de-DE\n"))
    runner.on("adb", "pidof system_server", ok("2435\n"))
    runner.on("adb", "pm path android", ok("package:/system/framework/framework-res.apk\n"))
    runner.on("adb", "settings put global", ok())
    runner.on("adb", "install -r -g", ok("Performing Streamed Install\nSuccess\n"))
    runner.on(
        "adb",
        "cmd package resolve-activity --brief com.example.shop",
        ok("priority=0\ncom.example.shop/.MainActivity\n"),
    )
    runner.on("adb", "am start -W -n com.example.shop/.MainActivity", ok("Status: ok\nLaunchState: COLD\n"))
    runner.on("adb", "uiautomator dump", ok("UI hierchary dumped to: /sdcard/bugclone_ui.xml\n"))
    runner.on("adb", "exec-out cat /sdcard/bugclone_ui.xml", ok(UI_XML))
    runner.on("adb", "input ", ok())
    runner.on("adb", "exec-out screencap -p", ok(PNG))
    runner.on("adb", "pidof com.example.shop", ok("31337\n"))
    runner.on(
        "adb", "logcat -d -v threadtime --pid 31337", ok("12-20 10:00:00.000 31337 31337 I Shop: shipment confirmed\n")
    )
    runner.on("adb", "pm clear com.example.shop", clear)  # type: ignore[arg-type]
    runner.on("adb", "emu kill", ok("OK: killing emulator, bye bye\n"))
    return state


@pytest.mark.req("FP-18", "FT-14")
async def test_clean_avd_lifecycle_actions_logs_reset_and_cleanup(tmp_path: Path) -> None:
    sdk, runner = fake_sdk(tmp_path)
    state = scripted_device(runner)
    apk = tmp_path / "shop-debug.apk"
    apk.write_bytes(b"PK\x03\x04 fictional apk")
    config = DeviceConfig(work_dir=tmp_path / "work", lab_proxy="http://lab-proxy:3128")
    adapter = AndroidEmulatorAdapter(
        config, runner, env={"ANDROID_HOME": str(sdk)}, poll_interval_s=0.01, framework_settle_s=0
    )
    session = await adapter.start(profile(), apk)

    create = runner.find("create avd")[0]
    assert create.stdin == b"no\n" and create.env["ANDROID_AVD_HOME"].endswith("avd")
    assert "--package system-images;android-34;google_apis;x86_64" in create.args
    emulator = runner.started[0].argv
    for flag in ("-no-window", "-no-audio", "-wipe-data", "-no-snapshot-load", "-no-snapshot-save"):
        assert flag in emulator
    assert emulator[emulator.index("-change-locale") + 1] == "de-DE"
    assert emulator[emulator.index("-timezone") + 1] == "Europe/Berlin"
    assert emulator[emulator.index("-http-proxy") + 1] == "http://lab-proxy:3128"
    assert session.device_id == f"emulator-{emulator[emulator.index('-port') + 1]}"
    assert session.device_id != "emulator-5554"  # a port already listed by adb is never reused
    assert state["boot_polls"] == 2
    config_ini = Path(session.resources["avd_home"]) / f"{session.resources['avd_name']}.avd"
    assert not config_ini.exists()  # avdmanager is faked: nothing to tune, nothing invented

    actions = [
        DeviceAction(kind="launch"),
        DeviceAction(kind="type_text", selector=DeviceSelector(resource_id="id/qty"), text="5 boxes; rm -rf /"),
        DeviceAction(kind="tap", selector=DeviceSelector(text="Confirm shipment")),
        DeviceAction(kind="press_key", key="enter"),
        DeviceAction(
            kind="assert_text", selector=DeviceSelector(resource_id="com.example.shop:id/status"), text="Shipped: 1"
        ),
        DeviceAction(kind="screenshot", name="after-confirm"),
    ]
    observations = await adapter.run_actions(session, actions)
    assert [o.ok for o in observations] == [True] * 6, observations
    assert all(o.browser == "android" for o in observations)
    assert observations[4].text == "Shipped: 1"
    shot = session.artifacts_dir / observations[5].screenshot_ref  # type: ignore[operator]
    assert shot.read_bytes() == PNG

    taps = [c.argv[-1] for c in runner.find("input tap")]
    assert taps == ["input tap 540 460", "input tap 300 650"]
    typed = runner.find("input text")[0].argv[-1]
    assert typed == "input text '5%sboxes;%srm%s-rf%s/'"  # one quoted device-shell word, no injection
    assert runner.find("input keyevent KEYCODE_ENTER")

    log = await adapter.collect_logs(session)
    assert "shipment confirmed" in log.read_text(encoding="utf-8")

    await adapter.reset(session)
    assert state["cleared"] == 1

    manifest = await adapter.run_manifest(session, profile(), await adapter.preflight(profile()), observations)
    assert manifest.tool_versions["emulator"] == "35.2.10.0" and manifest.reset_policy == "wipe_data"

    avd_home = Path(session.resources["avd_home"])
    await adapter.stop(session)
    assert runner.find("emu kill") and runner.find("delete avd")
    assert not await asyncio.to_thread(avd_home.exists)
    await adapter.stop(session)  # idempotent


@pytest.mark.req("FP-18", "FT-14")
async def test_failed_assertion_stops_the_run_and_reports_typed_error(tmp_path: Path) -> None:
    sdk, runner = fake_sdk(tmp_path)
    scripted_device(runner)
    adapter = AndroidEmulatorAdapter(
        DeviceConfig(work_dir=tmp_path / "w"),
        runner,
        env={"ANDROID_HOME": str(sdk)},
        poll_interval_s=0.01,
        framework_settle_s=0,
    )
    session = await adapter.start(profile(reset_policy="reinstall"))
    obs = await adapter.run_actions(
        session,
        [
            DeviceAction(kind="assert_text", selector=DeviceSelector(resource_id="id/status"), text="Shipped: 2"),
            DeviceAction(kind="tap", selector=DeviceSelector(text="never reached")),
        ],
    )
    assert len(obs) == 1 and not obs[0].ok and obs[0].error == "text_mismatch"
    obs = await adapter.run_actions(
        session, [DeviceAction(kind="tap", selector=DeviceSelector(text="Missing"), timeout_ms=0)]
    )
    assert obs[0].error == "element_not_found: text"  # criterion names only, never selector values
    obs = await adapter.run_actions(session, [DeviceAction(kind="swipe", point=(1, 2), to_point=(3, 4))])
    assert obs[0].ok
    with pytest.raises(ActionFailed) as exc:
        await adapter.reset(session)
    assert exc.value.code == "reinstall_unavailable"
    await adapter.stop(session)


@pytest.mark.req("FP-18", "FT-14")
async def test_observations_keep_plan_coordinates_and_report_element_text(tmp_path: Path) -> None:
    """The oracle maps a UI observation to its plan step by (phase, action_index, step_index) and reads the
    element text of wait/visibility steps; the adapter must report both as planned."""
    sdk, runner = fake_sdk(tmp_path)
    scripted_device(runner)
    adapter = AndroidEmulatorAdapter(
        DeviceConfig(work_dir=tmp_path / "w"),
        runner,
        env={"ANDROID_HOME": str(sdk)},
        poll_interval_s=0.01,
        framework_settle_s=0,
    )
    session = await adapter.start(profile())
    obs = await adapter.run_actions(
        session,
        [
            DeviceAction(kind="launch", phase="actions", action_index=2, step_index=0),
            DeviceAction(
                kind="wait_for",
                selector=DeviceSelector(resource_id="id/status"),
                phase="observe",
                action_index=0,
                step_index=3,
            ),
            DeviceAction(kind="assert_visible", selector=DeviceSelector(text="Confirm shipment")),
        ],
    )
    assert [(o.phase, o.action_index, o.step_index) for o in obs] == [
        ("actions", 2, 0),
        ("observe", 0, 3),
        ("actions", 2, 0),
    ]
    assert obs[1].text == "Shipped: 1" and obs[1].visible
    assert obs[2].text == "Confirm shipment"
    await adapter.stop(session)


@pytest.mark.req("FP-18", "FT-14")
async def test_wipe_data_reset_stops_the_app_and_retries_transient_package_service_failures(tmp_path: Path) -> None:
    """Seen on a real API 34 emulator: `pm clear` right after a run failed once with a binder 'Broken pipe'."""
    sdk, runner = fake_sdk(tmp_path)
    state = scripted_device(runner)
    adapter = AndroidEmulatorAdapter(
        DeviceConfig(work_dir=tmp_path / "w"),
        runner,
        env={"ANDROID_HOME": str(sdk)},
        poll_interval_s=0.01,
        framework_settle_s=0,
    )
    session = await adapter.start(profile())
    runner.on("adb", "am force-stop com.example.shop", ok())
    transient = fail("cmd: Failure calling service package: Broken pipe (32)")
    runner.on("adb", "pm clear com.example.shop", ok(transient.stderr.decode()), times=2)
    await adapter.reset(session)
    calls = [c.argv[-1] for c in runner.calls if "force-stop" in c.argv[-1] or "pm clear" in c.argv[-1]]
    assert calls[0] == "am force-stop com.example.shop" and calls.count("pm clear com.example.shop") == 3
    assert state["cleared"] == 1

    runner.on("adb", "pm clear com.example.shop", transient)
    with pytest.raises(ActionFailed) as exc:
        await adapter.reset(session)
    assert exc.value.code == "wipe_failed" and "Broken pipe" in exc.value.detail
    await adapter.stop(session)


@pytest.mark.req("FP-18", "FT-14", "T-11")
async def test_a_launch_that_hangs_after_a_wipe_is_retried_then_reported_as_a_device_failure(tmp_path: Path) -> None:
    """Seen on the hosted Linux emulator: `am start -W` right after `pm clear` hung until the adb timeout.

    A hung launch is a device-bridge failure, not an app result: it is retried once after a force-stop, and a
    second hang is reported with an infrastructure error code, so the oracle never judges that attempt."""
    from bugclone_devices.commands import CommandResult
    from bugclone_devices.oracle_plan import INFRA_ERROR_CODES

    sdk, runner = fake_sdk(tmp_path)
    scripted_device(runner)
    adapter = AndroidEmulatorAdapter(
        DeviceConfig(work_dir=tmp_path / "w"),
        runner,
        env={"ANDROID_HOME": str(sdk)},
        poll_interval_s=0.01,
        framework_settle_s=0,
    )
    session = await adapter.start(profile())
    runner.on("adb", "am force-stop com.example.shop", ok())
    hung = CommandResult(argv=(), returncode=None, timed_out=True)
    runner.on("adb", "am start -W -n com.example.shop/.MainActivity", hung, times=1)
    obs = await adapter.run_actions(session, [DeviceAction(kind="launch")])
    assert obs[0].ok
    launches = [c.argv[-1] for c in runner.calls if "am start" in c.argv[-1] or "force-stop" in c.argv[-1]]
    assert launches[-3:] == [
        "am start -W -n com.example.shop/.MainActivity",
        "am force-stop com.example.shop",
        "am start -W -n com.example.shop/.MainActivity",
    ]

    runner.on("adb", "am start -W -n com.example.shop/.MainActivity", hung)
    obs = await adapter.run_actions(session, [DeviceAction(kind="launch")])
    assert not obs[0].ok and obs[0].error is not None
    assert obs[0].error.split(":")[0] == "driver_timeout" and "driver_timeout" in INFRA_ERROR_CODES

    runner.on("adb", "am start -W -n com.example.shop/.MainActivity", ok("Error: Activity class does not exist.\n"))
    obs = await adapter.run_actions(session, [DeviceAction(kind="launch")])
    assert obs[0].error is not None and obs[0].error.startswith("launch_failed")  # an app failure stays judged
    await adapter.stop(session)


@pytest.mark.req("FP-18", "FT-14")
async def test_element_waits_ride_out_transient_ui_dump_failures(tmp_path: Path) -> None:
    """Seen on a real emulator right after launch: 'null root node returned by UiTestAutomationBridge'."""
    sdk, runner = fake_sdk(tmp_path)
    scripted_device(runner)
    adapter = AndroidEmulatorAdapter(
        DeviceConfig(work_dir=tmp_path / "w"),
        runner,
        env={"ANDROID_HOME": str(sdk)},
        poll_interval_s=0.01,
        framework_settle_s=0,
    )
    session = await adapter.start(profile())
    runner.on("adb", "uiautomator dump", fail("ERROR: null root node returned by UiTestAutomationBridge."), times=2)
    obs = await adapter.run_actions(
        session, [DeviceAction(kind="wait_for", selector=DeviceSelector(resource_id="id/status"))]
    )
    assert obs[0].ok and obs[0].text == "Shipped: 1"

    runner.on("adb", "uiautomator dump", fail("ERROR: null root node returned by UiTestAutomationBridge."))
    obs = await adapter.run_actions(
        session, [DeviceAction(kind="tap", selector=DeviceSelector(text="Confirm shipment"), timeout_ms=50)]
    )
    assert obs[0].error is not None and obs[0].error.startswith("ui_dump_failed: ERROR: null root node")
    await adapter.stop(session)


@pytest.mark.req("FP-18")
def test_command_excerpt_keeps_the_first_line_of_a_long_error() -> None:
    from bugclone_devices.commands import CommandResult

    trace = "java.lang.SecurityException: synthetic message\n" + "\n".join(
        f"\tat frame{i}(X.java:{i})" for i in range(40)
    )
    excerpt = CommandResult(argv=(), returncode=1, stderr=trace.encode()).excerpt(200)
    assert excerpt.startswith("java.lang.SecurityException: synthetic message") and excerpt.endswith("(X.java:39)")
    assert len(excerpt) <= 200
    assert CommandResult(argv=(), returncode=1, stderr=b"short").excerpt() == "short"


@pytest.mark.req("FP-18", "FT-14")
async def test_start_waits_for_the_locale_restart_before_installing(tmp_path: Path) -> None:
    """Seen on a real API 34 emulator: `-change-locale` restarts the framework a few seconds after
    sys.boot_completed=1 (system_server pid changed, package service gone). Nothing may be installed or driven
    before the framework is back with the requested locale."""
    sdk, runner = fake_sdk(tmp_path)
    scripted_device(runner)
    # the locale property is set while the old system_server (506) still answers, then the restart begins
    pids = iter(["506\n", "506\n", "506\n", "\n", "2435\n"])
    locales = iter(["\n", "de-DE\n", "de-DE\n", "de-DE\n", "de-DE\n"])
    up = ok("package:/system/framework/framework-res.apk\n")
    services = iter([up, up, up, fail("cmd: Can't find service: package")])
    runner.on("adb", "pidof system_server", lambda call: ok(next(pids, "2435\n")))  # type: ignore[arg-type]
    runner.on("adb", "getprop persist.sys.locale", lambda call: ok(next(locales, "de-DE\n")))  # type: ignore[arg-type]
    runner.on(
        "adb",
        "pm path android",
        lambda call: next(services, ok("package:/system/framework/framework-res.apk\n")),  # type: ignore[arg-type]
    )
    apk = tmp_path / "shop.apk"
    apk.write_bytes(b"PK synthetic")
    adapter = AndroidEmulatorAdapter(
        DeviceConfig(work_dir=tmp_path / "w"),
        runner,
        env={"ANDROID_HOME": str(sdk)},
        poll_interval_s=0.01,
        framework_settle_s=0.05,
    )
    session = await adapter.start(profile(), apk)
    args = [c.argv[-1] for c in runner.calls]
    install = next(i for i, a in enumerate(args) if a == str(apk))
    last_pid = max(i for i, a in enumerate(args) if a == "pidof system_server")
    assert last_pid < install
    assert sum(1 for a in args if a == "pidof system_server") >= 6  # waited through the restart
    await adapter.stop(session)

    stuck = AndroidEmulatorAdapter(
        DeviceConfig(work_dir=tmp_path / "w2", boot_timeout_s=5),
        runner,
        env={"ANDROID_HOME": str(sdk)},
        poll_interval_s=0.01,
        framework_settle_s=0,
    )
    runner.on("adb", "getprop persist.sys.locale", ok("en-US\n"))
    with pytest.raises(ActionFailed) as exc:
        await stuck.start(profile())
    assert exc.value.code == "framework_not_ready" and "de-DE" in exc.value.detail


@pytest.mark.req("FP-18", "TH-06")
def test_ui_dump_parsing_selectors_and_xml_hardening() -> None:
    nodes = parse_ui_dump(UI_XML)
    assert [n.depth for n in nodes] == [0, 1, 1, 1]
    btn = find_node(nodes, DeviceSelector(content_desc="confirm"))
    assert btn is not None and btn.center == (300, 650) and btn.clickable
    assert find_node(nodes, DeviceSelector(text_contains="Shipped")) is nodes[3]
    assert find_node(nodes, DeviceSelector(class_name="android.widget.Button", index=1)) is None
    bomb = (
        '<?xml version="1.0"?><!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;">]>'
        '<hierarchy><node text="&lol2;"/></hierarchy>'
    )
    with pytest.raises(Exception, match=r"(?i)entit"):
        parse_ui_dump(bomb)
    with pytest.raises(ActionFailed):
        parse_ui_dump("ERROR: could not get idle state")


@pytest.mark.req("FP-18", "TH-01")
def test_text_and_key_escaping() -> None:
    assert escape_input_text("a b") == "a%sb"
    assert escape_input_text("it's") == "'it'\"'\"'s'"
    with pytest.raises(ActionFailed):
        escape_input_text("Grüße")
    with pytest.raises(ActionFailed):
        escape_input_text("100%s")
    assert resolve_keycode("Enter") == "KEYCODE_ENTER" and resolve_keycode("66") == "66"
    with pytest.raises(ActionFailed):
        resolve_keycode("KEYCODE_ENTER; reboot")


@pytest.mark.req("FP-18")
async def test_only_emulator_serials_are_driven(tmp_path: Path) -> None:
    sdk, runner = fake_sdk(tmp_path)
    adapter = AndroidEmulatorAdapter(DeviceConfig(work_dir=tmp_path), runner, env={"ANDROID_HOME": str(sdk)})
    from bugclone_devices.models import DeviceSession

    physical = DeviceSession(
        session_id="s",
        profile_id="p",
        platform="android",
        device_id="R58M12345",
        app_identifier="com.example.shop",
        artifacts_dir=tmp_path,
    )
    obs = await adapter.run_actions(physical, [DeviceAction(kind="launch")])
    assert obs[0].error is not None and obs[0].error.startswith("invalid_serial")
    assert not runner.calls


@pytest.mark.e2e
@pytest.mark.slow
@pytest.mark.req("FP-18", "FT-14")
async def test_real_android_emulator_clean_rerun(tmp_path: Path) -> None:
    """Runs only on an emulator worker: needs the SDK, acceleration and BUGCLONE_TEST_ANDROID_APK."""
    apk_env = os.environ.get("BUGCLONE_TEST_ANDROID_APK")
    pkg = os.environ.get("BUGCLONE_TEST_ANDROID_PACKAGE", "com.example.shop")
    adapter = AndroidEmulatorAdapter(DeviceConfig(work_dir=tmp_path, boot_timeout_s=600))
    prof = profile(app_identifier=pkg, reset_policy="fresh_snapshot", locale="en-US", timezone="UTC")
    reports = await adapter.preflight(prof)
    blocked = [
        f"{r.component}: {r.detail}"
        for r in reports
        if r.level not in (SupportLevel.SUPPORTED, SupportLevel.EXPERIMENTAL)
    ]
    if blocked or not apk_env:
        pytest.skip(
            "real Android emulator unavailable on this host: "
            + ("; ".join(blocked) or "BUGCLONE_TEST_ANDROID_APK not set")
        )
    session = await adapter.start(prof, Path(apk_env))
    try:
        first = await adapter.run_actions(session, [DeviceAction(kind="launch"), DeviceAction(kind="screenshot")])
        assert all(o.ok for o in first)
        await adapter.reset(session)
        second = await adapter.run_actions(session, [DeviceAction(kind="launch")])
        assert second[0].ok
        assert (await adapter.collect_logs(session)).stat().st_size > 0
    finally:
        await adapter.stop(session)
