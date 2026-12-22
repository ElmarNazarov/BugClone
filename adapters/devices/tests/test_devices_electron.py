# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from bugclone_devices.commands import SubprocessRunner
from bugclone_devices.electron import (
    DISCARD_PROXY,
    DriverCallError,
    ElectronAdapter,
    ElectronDriverClient,
    driver_selector,
)
from bugclone_devices.models import DeviceAction, DeviceConfig, DeviceSelector, DeviceUnavailable
from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.platform import DeviceProfile

from .conftest import DriverScript, FakeRunner, ok


def make_app(tmp_path: Path, *, playwright: bool = False) -> Path:
    app = tmp_path / "warehouse-desktop"
    dist = app / "node_modules" / "electron" / "dist"
    dist.mkdir(parents=True)
    (app / "package.json").write_text(json.dumps({"name": "warehouse-desktop", "main": "main.js"}), encoding="utf-8")
    (app / "node_modules" / "electron" / "package.json").write_text(json.dumps({"version": "33.2.1"}), encoding="utf-8")
    (dist / "electron").write_bytes(b"\x7fELF fictional")
    if playwright:
        (app / "node_modules" / "playwright-core").mkdir(parents=True)
        (app / "node_modules" / "playwright-core" / "package.json").write_text("{}", encoding="utf-8")
    return app


def profile(app: Path | None, **kw: object) -> DeviceProfile:
    data: dict[str, object] = {
        "profile_id": "warehouse-electron",
        "platform": "electron",
        "os_version": "ubuntu-24.04",
        "app_identifier": "org.example.warehouse",
        "image_ref": str(app) if app else None,
        "automation_driver": "playwright-electron",
        "locale": "en-GB",
        "timezone": "Europe/London",
        "viewport": (1280, 800),
        "reset_policy": "wipe_data",
    }
    data.update(kw)
    return DeviceProfile.model_validate(data)


def node_runner(version: str = "v22.11.0", **tools: str) -> FakeRunner:
    runner = FakeRunner({"node": "/usr/bin/node", **tools})
    runner.on("node", "--version", ok(version + "\n"))
    return runner


@pytest.mark.req("FP-20", "FT-16")
async def test_preflight_reports_node_binary_display_and_mode(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    linux = ElectronAdapter(DeviceConfig(work_dir=tmp_path), node_runner(), host="linux", env={"DISPLAY": ":99"})
    reports = {r.component: r for r in await linux.preflight(profile(app))}
    assert all(r.level == SupportLevel.SUPPORTED for r in reports.values()), reports
    assert reports["electron-binary"].version == "33.2.1"
    assert reports["electron-automation"].detail == "driver mode cdp"

    no_display = ElectronAdapter(DeviceConfig(work_dir=tmp_path), node_runner(), host="linux", env={})
    reports = {r.component: r for r in await no_display.preflight(profile(make_app(tmp_path / "pw", playwright=True)))}
    assert reports["electron-display"].level == SupportLevel.BLOCKED and "xvfb" in (
        reports["electron-display"].remediation or ""
    )
    assert reports["electron-automation"].detail == "driver mode playwright"

    windows = ElectronAdapter(DeviceConfig(work_dir=tmp_path), node_runner("v20.1.0"), host="win32", env={})
    reports = {r.component: r for r in await windows.preflight(profile(app))}
    assert reports["electron-host"].level == SupportLevel.EXPERIMENTAL
    assert reports["electron-automation"].level == SupportLevel.BLOCKED  # CDP needs Node 22

    missing = ElectronAdapter(DeviceConfig(work_dir=tmp_path), FakeRunner(), host="linux", env={"DISPLAY": ":0"})
    reports = {
        r.component: r for r in await missing.preflight(profile(tmp_path / "nothing-here", automation_driver="appium"))
    }
    assert reports["electron-node"].level == SupportLevel.BLOCKED
    assert reports["electron-binary"].level == SupportLevel.BLOCKED and reports["electron-binary"].remediation
    assert reports["electron-driver"].level == SupportLevel.UNSUPPORTED
    with pytest.raises(DeviceUnavailable):
        await missing.start(profile(tmp_path / "nothing-here"))


@pytest.mark.req("FP-20", "TH-01")
def test_selector_translation_escapes_css_strings() -> None:
    assert driver_selector(DeviceSelector(css="#qty")) == {
        "css": "#qty",
        "text": None,
        "text_contains": None,
        "index": 0,
    }
    sel = driver_selector(DeviceSelector(resource_id='a"b\\c', content_desc="Confirm"))
    assert sel["css"] == '*[id="a\\"b\\\\c"][aria-label="Confirm"]'
    assert driver_selector(DeviceSelector(css="button, a", resource_id="x"))["css"] == ':is(button, a)[id="x"]'
    assert driver_selector(DeviceSelector(text="Ship", index=2)) == {
        "css": None,
        "text": "Ship",
        "text_contains": None,
        "index": 2,
    }
    from bugclone_devices.base import ActionFailed

    with pytest.raises(ActionFailed):
        driver_selector(DeviceSelector(class_name="android.widget.Button"))


@pytest.mark.req("FP-20", "FT-16")
def test_launch_params_isolate_network_and_user_data(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    adapter = ElectronAdapter(DeviceConfig(work_dir=tmp_path), node_runner(), host="linux", env={"DISPLAY": ":1"})
    from bugclone_devices.models import DeviceSession

    session = DeviceSession(
        session_id="s1",
        profile_id="p",
        platform="electron",
        device_id="",
        app_identifier="org.example.warehouse",
        artifacts_dir=tmp_path / "electron-s1",
    )
    params = adapter.launch_params(profile(app), session)
    assert params["executable"].endswith(str(Path("dist") / "electron")) and params["args"] == [str(app)]
    assert f"--proxy-server={DISCARD_PROXY}" in params["switches"]
    assert any(s.startswith("--host-resolver-rules=MAP * ~NOTFOUND") for s in params["switches"])
    assert params["userDataDir"] == str(tmp_path / "electron-s1" / "user-data")
    assert params["env"]["TZ"] == "Europe/London" and params["env"]["LANG"] == "en_GB.UTF-8"
    assert params["viewport"] == [1280, 800] and params["mode"] == "cdp"
    lab = ElectronAdapter(
        DeviceConfig(work_dir=tmp_path, lab_proxy="http://lab-proxy:3128"), node_runner(), host="linux"
    )
    switches = lab.launch_params(profile(app), session)["switches"]
    assert "--proxy-server=http://lab-proxy:3128" in switches and not any("host-resolver" in s for s in switches)


@pytest.mark.req("FP-20", "FT-16")
async def test_adapter_drives_the_app_through_the_driver_protocol(tmp_path: Path, png: bytes) -> None:
    app = make_app(tmp_path)
    script = DriverScript(
        responses={
            "launch": {"mode": "cdp", "url": "file:///app/index.html", "pid": 9001},
            "ping": {"running": False},
            "query": lambda req: {"found": True, "visible": True, "text": "Shipped: 1", "disabled": False},
            "navigate": lambda req: {"url": req["url"]},
            "logs": {"lines": ["[console] log: shipment confirmed", "[main] ready"]},
        },
        errors={"click": ("element_not_found", "no element matches the selector")},
    )
    runner = node_runner(**{"xvfb-run": "/usr/bin/xvfb-run"})
    runner.start_factory = script.process
    adapter = ElectronAdapter(DeviceConfig(work_dir=tmp_path / "work"), runner, host="linux", env={})
    session = await adapter.start(profile(app))
    driver_argv = runner.started[0].argv
    assert driver_argv[0] == str(Path("/usr/bin/xvfb-run")) and driver_argv[-1].endswith("driver.mjs")
    launch = script.commands[0]
    assert launch["cmd"] == "launch" and launch["userDataDir"].startswith(str(session.artifacts_dir))
    assert session.device_id == "9001"

    obs = await adapter.run_actions(
        session,
        [
            DeviceAction(kind="launch"),
            DeviceAction(kind="type_text", selector=DeviceSelector(css="#qty"), text="5"),
            DeviceAction(kind="press_key", key="enter"),
            DeviceAction(kind="assert_text", selector=DeviceSelector(css="#status"), text="Shipped: 1"),
            DeviceAction(kind="open_url", url="file:///app/orders.html"),
            DeviceAction(kind="screenshot", name="orders"),
            DeviceAction(kind="tap", selector=DeviceSelector(text="Missing button")),
            DeviceAction(kind="sleep", duration_ms=1),
        ],
    )
    assert [o.ok for o in obs] == [True] * 6 + [False]
    assert obs[6].error == "element_not_found: no element matches the selector"
    assert obs[4].url == "file:///app/orders.html" and obs[3].text == "Shipped: 1"
    cmds = [c["cmd"] for c in script.commands]
    assert cmds[1:] == ["ping", "launch", "fill", "press", "query", "navigate", "screenshot", "click"]
    assert next(c for c in script.commands if c["cmd"] == "press")["key"] == "Enter"
    fill = next(c for c in script.commands if c["cmd"] == "fill")
    assert fill["selector"]["css"] == "#qty" and fill["text"] == "5"

    swipe = await adapter.run_actions(session, [DeviceAction(kind="swipe", point=(0, 0), to_point=(1, 1))])
    assert swipe[0].error is not None and swipe[0].error.startswith("unsupported_action")
    bad_url = await adapter.run_actions(session, [DeviceAction(kind="open_url", url="javascript:alert(1)")])
    assert bad_url[0].error is not None and bad_url[0].error.startswith("invalid_url")

    log = await adapter.collect_logs(session)
    assert "shipment confirmed" in log.read_text(encoding="utf-8")

    user_data = Path(session.resources["user_data_dir"])
    await asyncio.to_thread(user_data.mkdir, parents=True)
    (user_data / "Local Storage").write_text("state from the previous attempt", encoding="utf-8")
    await adapter.reset(session)
    assert not await asyncio.to_thread(user_data.exists)  # fresh userData for the rerun
    assert [c["cmd"] for c in script.commands][-2:] == ["close", "launch"]

    await adapter.stop(session)
    assert [c["cmd"] for c in script.commands][-2:] == ["close", "shutdown"]
    assert runner.started[0].terminated


@pytest.mark.req("FP-20", "FT-16")
async def test_wait_and_visibility_steps_report_element_text_and_plan_coordinates(tmp_path: Path) -> None:
    app = make_app(tmp_path)
    script = DriverScript(
        responses={
            "launch": {"mode": "cdp", "url": "file:///app/index.html", "pid": 9001},
            "query": lambda req: {"found": True, "visible": True, "text": "Shipped: 2", "disabled": False},
        }
    )
    runner = node_runner()
    runner.start_factory = script.process
    adapter = ElectronAdapter(DeviceConfig(work_dir=tmp_path / "work"), runner, host="linux", env={"DISPLAY": ":9"})
    session = await adapter.start(profile(app))
    obs = await adapter.run_actions(
        session,
        [
            DeviceAction(
                kind="wait_for",
                selector=DeviceSelector(resource_id="status"),
                phase="observe",
                action_index=1,
                step_index=0,
            ),
            DeviceAction(kind="assert_visible", selector=DeviceSelector(css="#status")),
        ],
    )
    assert [(o.phase, o.action_index, o.step_index, o.text) for o in obs] == [
        ("observe", 1, 0, "Shipped: 2"),
        ("actions", 1, 0, "Shipped: 2"),
    ]
    await adapter.stop(session)


# ------------------------------------------------------------------------------- real driver (CDP)
def find_chromium() -> str | None:
    candidates = [
        os.environ.get("BUGCLONE_TEST_CHROMIUM"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        shutil.which("google-chrome"),
        shutil.which("microsoft-edge"),
    ]
    return next((c for c in candidates if c and Path(c).is_file()), None)


PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Warehouse</title></head>
<body>
  <form id="f" onsubmit="event.preventDefault(); ship();">
    <label>Quantity <input id="qty" aria-label="Quantity" value="1"></label>
    <button id="confirm" type="submit">Confirm shipment</button>
    <button id="disabled" disabled>Archive</button>
  </form>
  <p id="status">Pending</p>
  <p id="hidden" style="display:none">secret panel</p>
  <script>
    let shipped = 0;
    function ship() {
      shipped += 1;
      document.getElementById("status").textContent = "Shipped: " + shipped + " x " + document.getElementById("qty").value;
      console.log("confirm_shipment processed", shipped);
    }
  </script>
</body></html>
"""


def process_alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True, check=False
        ).stdout
        return f'"{pid}"' in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@pytest.mark.slow
@pytest.mark.req("FP-20", "FT-16")
async def test_driver_cdp_mode_against_local_chromium(tmp_path: Path) -> None:
    """Exercises driver.mjs end to end over the DevTools protocol (the path used for Electron apps without
    Playwright) against a locally installed Chromium-family browser in headless mode."""
    browser = find_chromium()
    runner = SubprocessRunner()
    node = runner.which("node")
    if browser is None or node is None:
        pytest.skip("needs node and a Chromium-family browser (set BUGCLONE_TEST_CHROMIUM)")
    version = await runner.run([str(node), "--version"], timeout_s=30)
    if int(version.text.strip().lstrip("v").split(".")[0]) < 22:
        pytest.skip("CDP mode needs Node.js >= 22")
    page = tmp_path / "warehouse.html"
    await asyncio.to_thread(page.write_text, PAGE, encoding="utf-8")
    client = ElectronDriverClient(runner, node, cwd=tmp_path)
    hello = await client.open()
    assert hello["event"] == "ready"
    user_data = tmp_path / "user-data"
    try:
        launched = await client.call(
            "launch",
            mode="cdp",
            executable=browser,
            args=[page.as_uri()],
            switches=["--headless=new", "--no-first-run", "--disable-gpu", f"--proxy-server={DISCARD_PROXY}"],
            userDataDir=str(user_data),
            viewport=[1024, 768],
            timeoutMs=60_000,
            timeout_s=90,
        )
        assert launched["mode"] == "cdp" and launched["url"].endswith("warehouse.html")
        pid = int(launched["pid"])

        await client.call("fill", selector={"css": '[aria-label="Quantity"]'}, text="5", timeout_s=30)
        await client.call("click", selector={"text": "Confirm shipment"}, timeout_s=30)
        status = await client.call("query", selector={"css": "#status"}, visible=True, timeoutMs=3000, timeout_s=30)
        assert status == {"found": True, "visible": True, "text": "Shipped: 1 x 5", "disabled": False}
        await client.call("fill", selector={"css": "#qty"}, text="7", timeout_s=30)
        await client.call("press", key="Enter", timeout_s=30)  # implicit form submission
        status = await client.call("query", selector={"css": "#status"}, visible=True, timeoutMs=3000, timeout_s=30)
        assert status["text"] == "Shipped: 2 x 7"

        hidden = await client.call("query", selector={"css": "#hidden"}, visible=True, timeoutMs=200, timeout_s=30)
        assert hidden["found"] and not hidden["visible"]
        with pytest.raises(DriverCallError) as exc:
            await client.call("click", selector={"css": "#disabled"}, timeoutMs=500, timeout_s=30)
        assert exc.value.code == "element_disabled"
        with pytest.raises(DriverCallError) as exc:
            await client.call("click", selector={"css": "#nope"}, timeoutMs=200, timeout_s=30)
        assert exc.value.code == "element_not_found"
        with pytest.raises(DriverCallError) as exc:
            await client.call("query", selector={"css": "##"}, timeoutMs=0, timeout_s=30)
        assert exc.value.code == "invalid_selector"

        shot = tmp_path / "shots" / "after.png"
        await client.call("screenshot", path=str(shot), timeout_s=30)
        assert (await asyncio.to_thread(shot.read_bytes)).startswith(b"\x89PNG")
        logs = await client.call("logs", timeout_s=30)
        assert sum("confirm_shipment processed" in line for line in logs["lines"]) == 2
        assert (await client.call("ping", timeout_s=30))["running"] is True

        await client.call("close", timeout_s=60)
        assert (await client.call("ping", timeout_s=30))["running"] is False
        for _ in range(50):
            if not await asyncio.to_thread(process_alive, pid):
                break
            await asyncio.sleep(0.2)
        assert not await asyncio.to_thread(process_alive, pid)
    finally:
        await client.close()
    await asyncio.to_thread(shutil.rmtree, user_data)  # nothing holds the profile any more


@pytest.mark.e2e
@pytest.mark.slow
@pytest.mark.req("FP-20", "FT-16")
async def test_real_electron_app_fresh_profile_rerun(tmp_path: Path) -> None:
    """Runs only with BUGCLONE_TEST_ELECTRON_APP pointing at an owner-provided app directory."""
    app = os.environ.get("BUGCLONE_TEST_ELECTRON_APP")
    adapter = ElectronAdapter(DeviceConfig(work_dir=tmp_path))
    prof = profile(Path(app) if app else None, locale="en-US", timezone="UTC", viewport=None)
    reports = await adapter.preflight(prof)
    blocked = [
        f"{r.component}: {r.detail}" for r in reports if r.level in (SupportLevel.BLOCKED, SupportLevel.UNSUPPORTED)
    ]
    if blocked or not app:
        pytest.skip("real Electron app unavailable: " + ("; ".join(blocked) or "BUGCLONE_TEST_ELECTRON_APP not set"))
    session = await adapter.start(prof)
    try:
        first = await adapter.run_actions(session, [DeviceAction(kind="screenshot")])
        assert first[0].ok
        await adapter.reset(session)
        second = await adapter.run_actions(session, [DeviceAction(kind="screenshot", name="rerun")])
        assert second[0].ok
    finally:
        await adapter.stop(session)
