# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from bugclone_devices import (
    AndroidEmulatorAdapter,
    ElectronAdapter,
    IosSimulatorAdapter,
    adapter_for,
    list_device_adapters,
    preflight_profile,
)
from bugclone_devices.commands import SubprocessRunner, _windows_wrap, scrubbed_env
from bugclone_devices.models import DeviceAction, DeviceConfig, DeviceSelector, overall_level
from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.platform import AdapterManifest, DeviceProfile

PROFILES = {
    "android": {"os_version": "14", "app_identifier": "com.example.shop", "automation_driver": "uiautomator2"},
    "ios": {"os_version": "17.5", "app_identifier": "com.example.Shop", "automation_driver": "xcuitest"},
    "electron": {
        "os_version": "ubuntu-24.04",
        "app_identifier": "org.example.desk",
        "automation_driver": "playwright-electron",
    },
}


def profile(platform: str) -> DeviceProfile:
    return DeviceProfile.model_validate({"profile_id": f"p-{platform}", "platform": platform, **PROFILES[platform]})


@pytest.mark.req("FP-01", "FP-18", "FP-19", "FP-20")
def test_manifests_and_adapter_selection(tmp_path: Path) -> None:
    manifests = list_device_adapters()
    assert [m.name for m in manifests] == ["android-emulator", "ios-simulator", "electron"]
    for m in manifests:
        AdapterManifest.model_validate(m.model_dump())
        assert m.kind == "device" and m.supported_features and m.unsupported_features
    config = DeviceConfig(work_dir=tmp_path)
    assert isinstance(adapter_for(profile("android"), config), AndroidEmulatorAdapter)
    assert isinstance(adapter_for(profile("ios"), config), IosSimulatorAdapter)
    assert isinstance(adapter_for(profile("electron"), config), ElectronAdapter)


@pytest.mark.req("FP-18", "FP-19", "FP-20", "FT-14", "FT-15", "FT-16")
async def test_this_host_gets_honest_preflight_results(tmp_path: Path) -> None:
    """On this host (no Android SDK, no Xcode, no Electron app) every platform reports why it cannot run."""
    config = DeviceConfig(work_dir=tmp_path)
    for platform in ("android", "ios", "electron"):
        reports = await preflight_profile(profile(platform), config)
        assert reports, platform
        level = overall_level(reports)
        if level in (SupportLevel.BLOCKED, SupportLevel.UNSUPPORTED):
            bad = [r for r in reports if r.level in (SupportLevel.BLOCKED, SupportLevel.UNSUPPORTED)]
            assert all(r.detail for r in bad)
            assert any(r.remediation for r in bad), platform
    if sys.platform != "darwin":
        assert overall_level(await preflight_profile(profile("ios"), config)) == SupportLevel.BLOCKED


@pytest.mark.req("FP-18")
def test_action_and_selector_validation() -> None:
    with pytest.raises(ValueError):
        DeviceSelector()
    with pytest.raises(ValueError):
        DeviceAction(kind="assert_text", selector=DeviceSelector(css="#x"))
    with pytest.raises(ValueError):
        DeviceAction(kind="swipe", point=(0, 0))
    with pytest.raises(ValueError):
        DeviceAction(kind="screenshot", name="../escape")
    assert DeviceSelector(text="secret value", css="#x").describe() == "text+css"


@pytest.mark.req("TH-09", "TH-13")
async def test_subprocess_runner_timeouts_truncation_and_env_scrubbing(tmp_path: Path) -> None:
    runner = SubprocessRunner(
        base_env={"PATH": "", "SYSTEMROOT": "C:\\Windows", "AWS_SECRET_ACCESS_KEY": "x", "KEEP": "1"}
    )
    py = sys.executable
    res = await runner.run(
        [py, "-c", "import os; print(os.environ.get('KEEP'), os.environ.get('AWS_SECRET_ACCESS_KEY'))"], timeout_s=30
    )
    assert res.ok and res.text.split() == ["1", "None"]
    big = await runner.run([py, "-c", "import sys; sys.stdout.write('x' * 100000)"], timeout_s=30, max_output=1000)
    assert big.ok and len(big.stdout) == 1000 and big.truncated
    slow = await runner.run([py, "-c", "import time; time.sleep(30)"], timeout_s=0.5)
    assert slow.timed_out and not slow.ok
    missing = await runner.run([str(tmp_path / "no-such-tool")], timeout_s=5)
    assert missing.returncode is None and not missing.ok
    fed = await runner.run([py, "-c", "import sys; print(sys.stdin.read().upper())"], timeout_s=30, stdin=b"no\n")
    assert fed.text.strip() == "NO"

    proc = await runner.start(
        [py, "-c", "import sys\nfor l in sys.stdin: print(l.strip()[::-1], flush=True)"], pipe_stdin=True
    )
    await proc.write_line("abc")
    assert await proc.read_line(10) == "cba"
    await proc.terminate(grace_s=2)
    assert proc.returncode is not None


@pytest.mark.req("TH-01", "TH-13")
def test_env_scrubbing_and_batch_wrapper_rules() -> None:
    env = scrubbed_env({"ANDROID_AVD_HOME": "/x"}, base={"GITHUB_TOKEN": "t", "NPM_TOKEN": "n", "HOME": "/h"})
    assert env == {"HOME": "/h", "ANDROID_AVD_HOME": "/x"}
    if sys.platform != "win32":
        assert _windows_wrap(["/sdk/avdmanager.bat", "a b"]) == ["/sdk/avdmanager.bat", "a b"]
        return
    wrapped = _windows_wrap(
        [r"C:\Sdk\cmdline-tools\latest\bin\avdmanager.bat", "create", "avd", "--name", "bugclone-x"]
    )
    assert wrapped[1:3] == ["/d", "/c"] and wrapped[-1] == "bugclone-x"
    for bad in ("a&calc", "a b", 'x"y', "%PATH%", "x|y", "^"):
        with pytest.raises(ValueError):
            _windows_wrap([r"C:\Sdk\avdmanager.bat", bad])
    assert _windows_wrap([r"C:\Sdk\adb.exe", "a&b"]) == [r"C:\Sdk\adb.exe", "a&b"]  # exe: no cmd.exe involved
