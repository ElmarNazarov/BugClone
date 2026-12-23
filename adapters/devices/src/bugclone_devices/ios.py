# SPDX-License-Identifier: Apache-2.0
"""iOS Simulator adapter (FP-19): ``xcrun simctl`` lifecycle + XCUITest execution on an authorized macOS worker.

On any host other than macOS (or without Xcode / the requested simulator runtime) preflight returns a typed
``BLOCKED`` report with remediation and nothing is started. Xcode and simulator runtimes are prerequisites
of the worker; BugClone never downloads or redistributes them.
"""

from __future__ import annotations

import asyncio
import json
import plistlib
import re
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from bugclone_devices.base import ActionFailed, DeviceAdapter
from bugclone_devices.commands import CommandResult, CommandRunner
from bugclone_devices.models import (
    BUNDLE_ID_RE,
    ActionOutcome,
    DeviceAction,
    DeviceConfig,
    DeviceSession,
    report,
    safe_name,
)
from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.common import StrictModel
from bugclone_domain.models.oracle import CommandObservation
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport, DeviceProfile

VERSION = "0.9.0"
DEFAULT_DEVICE_TYPE = "iPhone 15"
UDID_RE = re.compile(r"^[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}$")
URL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s]+$")
TEST_ID_RE = re.compile(r"^[A-Za-z0-9_]+(/[A-Za-z0-9_]+){0,2}$")
EXECUTABLE_RE = re.compile(r"^[A-Za-z0-9_.\- ]{1,100}$")
LOCALE_RE = re.compile(r"^([a-z]{2,3})(?:-([A-Z][a-z]{3}))?(?:-([A-Z]{2}))?$")
TIMEZONE_RE = re.compile(r"^[A-Za-z_]+(/[A-Za-z0-9_+\-]+){0,2}$")
UI_ACTIONS = {"tap", "type_text", "press_key", "swipe", "back", "home", "wait_for", "assert_visible", "assert_text"}

MACOS_REMEDIATION = (
    "Run iOS profiles on a dedicated, authorized macOS worker with Xcode and the matching iOS Simulator runtime "
    "installed (e.g. `xcodebuild -downloadPlatform iOS`). BugClone does not redistribute Xcode or simulator "
    "runtimes; this host cannot run the iOS Simulator."
)


#: Line an XCUITest prints to report what it read from the UI: ``BUGCLONE_OBSERVATION <key>=<value>``.
OBSERVATION_MARKER = "BUGCLONE_OBSERVATION"
MAX_OBSERVATIONS = 32
MAX_OBSERVATION_CHARS = 200
_OBSERVATION_RE = re.compile(rf"{OBSERVATION_MARKER} ([A-Za-z][A-Za-z0-9_]{{0,63}})=([^\r\n]*)")


class XcuitestResult(StrictModel):
    exit_code: int | None
    succeeded: bool
    passed: list[str] = Field(default_factory=list)
    failed: list[str] = Field(default_factory=list)
    observations: dict[str, str] = Field(
        default_factory=dict, description="Values the UI test read from the app (BUGCLONE_OBSERVATION lines)"
    )
    result_bundle: str | None = None
    timed_out: bool = False
    infra_error: str | None = Field(
        default=None,
        description="Set when xcodebuild failed before any test reported a result: the run says nothing about the app",
    )

    def to_command_observation(
        self, command: str, *, phase: Literal["setup", "actions", "observe"] = "actions"
    ) -> CommandObservation:
        """The run as an oracle ``CommandObservation``: structured JSON only, never raw simulator output."""
        return CommandObservation(
            phase=phase,
            command=command,
            exit_code=None if self.timed_out else self.exit_code,
            json_body={
                "succeeded": self.succeeded,
                "passed": list(self.passed),
                "failed": list(self.failed),
                "observations": dict(self.observations),
            },
            timed_out=self.timed_out,
        )


def parse_xcuitest_observations(text: str) -> dict[str, str]:
    """``BUGCLONE_OBSERVATION key=value`` lines of an xcodebuild log; the last value of a key wins.

    Keys are identifiers; values over 200 characters or with control characters are dropped (not cut, so a
    partial value is never compared); at most 32 keys are kept.
    """
    found: dict[str, str] = {}
    for m in _OBSERVATION_RE.finditer(text):
        key, value = m.group(1), m.group(2).rstrip()
        if len(value) > MAX_OBSERVATION_CHARS or not value.isprintable():
            continue
        if key not in found and len(found) >= MAX_OBSERVATIONS:
            continue
        found[key] = value
    return found


#: ``xcodebuild test`` prints the first, ``xcodebuild test-without-building`` the second (Xcode 16+, macos-15).
SUCCESS_BANNERS = ("** TEST SUCCEEDED **", "** TEST EXECUTE SUCCEEDED **")
_CASE_RE = re.compile(r"Test [Cc]ase '-\[([\w.]+) (\w+)\]' (passed|failed)")
#: XCTest could not snapshot the UI or synthesize an event (seen on macos-15-intel): the automation failed,
#: not an assertion about the app.
_AUTOMATION_TIMEOUT_RE = re.compile(r"Timed out while (evaluating UI query|synthesizing event)")
_SWIFT_CASE_RE = re.compile(r"Test case '([\w.]+)\.(\w+)\(\)' (passed|failed)")


def parse_xcodebuild_output(text: str) -> tuple[list[str], list[str]]:
    passed: list[str] = []
    failed: list[str] = []
    for m in [*_CASE_RE.finditer(text), *_SWIFT_CASE_RE.finditer(text)]:
        name = f"{m.group(1)}/{m.group(2)}"
        (passed if m.group(3) == "passed" else failed).append(name)
    return sorted(set(passed)), sorted(set(failed))


class IosSimulatorAdapter(DeviceAdapter):
    platform = "ios"

    def __init__(
        self,
        config: DeviceConfig,
        runner: CommandRunner | None = None,
        *,
        host: str | None = None,
        poll_interval_s: float = 1.0,
    ) -> None:
        super().__init__(config, runner, host=host)
        self.poll_interval_s = poll_interval_s
        self._runtime_cache: dict[str, str] = {}

    # ----------------------------------------------------------------------------------- preflight
    async def preflight(self, profile: DeviceProfile) -> list[CapabilityReport]:
        if profile.platform != "ios":
            return [report("ios-profile", SupportLevel.UNSUPPORTED, "profile is not an iOS profile")]
        if self.host != "darwin":
            return [
                report(
                    "ios-host",
                    SupportLevel.BLOCKED,
                    f"the iOS Simulator requires macOS with Xcode; this host is {self.host}",
                    MACOS_REMEDIATION,
                )
            ]
        reports: list[CapabilityReport] = []
        if profile.automation_driver != "xcuitest":
            reports.append(
                report(
                    "ios-driver",
                    SupportLevel.UNSUPPORTED,
                    f"automation driver {profile.automation_driver!r} is not provided by this adapter",
                    "Use automation_driver 'xcuitest' with a prebuilt .xctestrun bundle; Appium is not bundled.",
                )
            )
        if not BUNDLE_ID_RE.match(profile.app_identifier):
            reports.append(report("ios-app", SupportLevel.UNSUPPORTED, "app_identifier is not a bundle identifier"))
        if not LOCALE_RE.match(profile.locale) or not TIMEZONE_RE.match(profile.timezone):
            reports.append(report("ios-locale", SupportLevel.UNSUPPORTED, "locale/timezone must be BCP-47 / IANA"))
        if self.runner.which("xcrun") is None or self.runner.which("xcodebuild") is None:
            reports.append(report("ios-xcode", SupportLevel.BLOCKED, "xcrun/xcodebuild not found", MACOS_REMEDIATION))
            return reports
        simctl = await self.runner.run(["xcrun", "--find", "simctl"], timeout_s=30)
        xcode = await self.runner.run(["xcodebuild", "-version"], timeout_s=60)
        if not simctl.ok or not xcode.ok:
            reports.append(
                report(
                    "ios-xcode",
                    SupportLevel.BLOCKED,
                    "Xcode command-line tools are not usable (xcode-select / license not accepted?)",
                    "Run `sudo xcode-select -s /Applications/Xcode.app` and `sudo xcodebuild -license accept` on "
                    "the macOS worker.",
                )
            )
            return reports
        m = re.search(r"Xcode ([\d.]+)", xcode.text)
        xcode_version = m.group(1) if m else None
        self.tool_versions["xcode"] = xcode_version or "unknown"
        reports.append(report("ios-xcode", SupportLevel.SUPPORTED, "Xcode available", version=xcode_version))
        runtime = await self._runtime_for(profile.os_version)
        if runtime is None:
            reports.append(
                report(
                    "ios-runtime",
                    SupportLevel.BLOCKED,
                    f"no available iOS {profile.os_version} simulator runtime",
                    "Install the runtime with `xcodebuild -downloadPlatform iOS` (or Xcode > Settings > Platforms).",
                )
            )
        else:
            self.tool_versions["ios_runtime"] = runtime
            reports.append(report("ios-runtime", SupportLevel.SUPPORTED, f"runtime {runtime}"))
        device_type = await self._device_type(profile.image_ref or DEFAULT_DEVICE_TYPE)
        if device_type is None:
            reports.append(
                report(
                    "ios-device-type",
                    SupportLevel.UNSUPPORTED,
                    "the requested simulator device type is not known to this Xcode",
                    "Set image_ref to a device type listed by `xcrun simctl list devicetypes`.",
                )
            )
        else:
            reports.append(report("ios-device-type", SupportLevel.SUPPORTED, device_type))
        return reports

    async def _json(self, argv: Sequence[str]) -> dict[str, Any]:
        res = await self.runner.run(list(argv), timeout_s=self.config.command_timeout_s)
        if not res.ok:
            return {}
        try:
            data = json.loads(res.text)
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}

    async def _runtime_for(self, os_version: str) -> str | None:
        if os_version in self._runtime_cache:
            return self._runtime_cache[os_version]
        data = await self._json(["xcrun", "simctl", "list", "runtimes", "--json"])
        wanted = os_version.strip().removeprefix("iOS ").strip()
        for rt in data.get("runtimes", []):
            if not isinstance(rt, dict) or not rt.get("isAvailable", False):
                continue
            ident = str(rt.get("identifier", ""))
            version = str(rt.get("version", ""))
            if "SimRuntime.iOS" not in ident:
                continue
            if version == wanted or version.startswith(wanted + "."):
                self._runtime_cache[os_version] = ident
                return ident
        return None

    async def _device_type(self, wanted: str) -> str | None:
        data = await self._json(["xcrun", "simctl", "list", "devicetypes", "--json"])
        for dt in data.get("devicetypes", []):
            if isinstance(dt, dict) and wanted in (dt.get("name"), dt.get("identifier")):
                return str(dt.get("identifier"))
        return None

    # --------------------------------------------------------------------------------------- start
    async def _start(self, profile: DeviceProfile, app_artifact: Path | None, session: DeviceSession) -> None:
        runtime = await self._runtime_for(profile.os_version)
        device_type = await self._device_type(profile.image_ref or DEFAULT_DEVICE_TYPE)
        if runtime is None or device_type is None:
            raise ActionFailed("ios_prerequisite_missing", "runtime or device type disappeared after preflight")
        name = safe_name(f"{profile.profile_id}-{session.session_id}")
        created = await self._simctl(["create", name, device_type, runtime])
        udid = created.text.strip().splitlines()[-1].strip() if created.ok and created.text.strip() else ""
        if not UDID_RE.match(udid):
            raise ActionFailed("simulator_create_failed", created.excerpt(200))
        session.device_id = udid
        session.resources.update(
            {
                "udid": udid,
                "reset_policy": profile.reset_policy,
                "locale": profile.locale,
                "timezone": profile.timezone,
            }
        )
        await self._boot(session)
        if app_artifact is not None:
            session.resources["app"] = str(app_artifact)
            await self._install(session, app_artifact)

    async def _boot(self, session: DeviceSession) -> None:
        udid = session.resources["udid"]
        booted = await self._simctl(["boot", udid])
        if not booted.ok and "current state: Booted" not in booted.err_text:
            raise ActionFailed("simulator_boot_failed", booted.excerpt(200))
        status = await self.runner.run(
            ["xcrun", "simctl", "bootstatus", udid, "-b"], timeout_s=self.config.boot_timeout_s
        )
        if not status.ok:
            raise ActionFailed("boot_timeout", "simulator did not finish booting")

    async def _install(self, session: DeviceSession, app: Path) -> None:
        if app.suffix != ".app" or not await asyncio.to_thread(app.is_dir):
            raise ActionFailed("invalid_artifact", "iOS simulator artifacts must be a built .app directory")
        res = await self.runner.run(
            ["xcrun", "simctl", "install", session.resources["udid"], str(app)], timeout_s=self.config.install_timeout_s
        )
        if not res.ok:
            raise ActionFailed("install_failed", res.excerpt(200))

    # ------------------------------------------------------------------------------------- actions
    async def perform(self, session: DeviceSession, action: DeviceAction, index: int) -> ActionOutcome:
        udid = session.resources.get("udid", "")
        bundle = session.app_identifier
        kind = action.kind
        if kind == "launch":
            m = LOCALE_RE.match(session.resources.get("locale", "en-US"))
            lang, region = (m.group(1), m.group(3)) if m else ("en", "US")
            argv = ["xcrun", "simctl", "launch", "--terminate-running-process", udid, bundle]
            argv += ["-AppleLanguages", f"({lang})", "-AppleLocale", f"{lang}_{region or 'US'}"]
            env = {"SIMCTL_CHILD_TZ": session.resources.get("timezone", "UTC")}
            res = await self.runner.run(argv, timeout_s=self.config.command_timeout_s, env=env)
            if not res.ok:
                raise ActionFailed("launch_failed", res.excerpt(200))
            return self.outcome(action, index, True)
        if kind == "terminate":
            res = await self._simctl(["terminate", udid, bundle])
            if not res.ok and "found nothing to terminate" not in res.err_text:
                raise ActionFailed("terminate_failed", res.excerpt(200))
            return self.outcome(action, index, True)
        if kind == "screenshot":
            path = self.screenshot_path(session, action, index)
            await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
            res = await self._simctl(["io", udid, "screenshot", "--type=png", str(path)])
            if not res.ok:
                raise ActionFailed("screenshot_failed", res.excerpt(200))
            return self.outcome(action, index, True, screenshot_ref=self.relative_ref(session, path))
        if kind == "open_url":
            if not action.url or not URL_RE.match(action.url):
                raise ActionFailed("invalid_url", "url must be absolute without whitespace")
            res = await self._simctl(["openurl", udid, action.url])
            if not res.ok:
                raise ActionFailed("open_url_failed", res.excerpt(200))
            return self.outcome(action, index, True, url=action.url)
        if kind == "sleep":
            await asyncio.sleep(action.duration_ms / 1000)
            return self.outcome(action, index, True)
        if kind in UI_ACTIONS:
            raise ActionFailed(
                "requires_xcuitest",
                "UI interaction on the iOS simulator runs through an XCUITest bundle (run_xcuitest)",
            )
        raise ActionFailed("unsupported_action", kind)

    async def run_xcuitest(
        self,
        session: DeviceSession,
        xctestrun: Path,
        *,
        only_testing: Sequence[str] = (),
        timeout_s: float = 1800,
    ) -> XcuitestResult:
        """Run a prebuilt XCUITest bundle (``xcodebuild test-without-building``) against the session's simulator."""
        if xctestrun.suffix != ".xctestrun" or not await asyncio.to_thread(xctestrun.is_file):
            raise ActionFailed("invalid_artifact", "an existing .xctestrun file is required")
        for test_id in only_testing:
            if not TEST_ID_RE.match(test_id):
                raise ActionFailed("invalid_test_id", "only-testing ids look like Target/Class/method")
        bundle = session.artifacts_dir / f"xcresult-{int(time.time())}.xcresult"
        argv = [
            "xcodebuild",
            "test-without-building",
            "-xctestrun",
            str(xctestrun),
            "-destination",
            f"id={session.resources['udid']}",
            "-resultBundlePath",
            str(bundle),
        ]
        argv += [f"-only-testing:{t}" for t in only_testing]
        res = await self.runner.run(argv, timeout_s=timeout_s, max_output=16 << 20)
        passed, failed = parse_xcodebuild_output(res.text)
        await self._write_text(session.artifacts_dir / "xcodebuild.log", res.text)
        infra_error = None
        if not res.ok and not res.timed_out and not passed and not failed:
            # e.g. the test runner never reported back from the simulator (seen on macos-15-intel)
            infra_error = f"xcodebuild exited {res.returncode} before any test reported a result"
        observations = parse_xcuitest_observations(res.text)
        errors = [line for line in res.text.splitlines() if ": error: " in line]
        timeouts = [m for m in (_AUTOMATION_TIMEOUT_RE.search(line) for line in errors) if m]
        if not res.ok and failed and not passed and errors and len(timeouts) == len(errors):
            # Every failure is XCTest failing to drive or read the UI; the scenario did not run to its end.
            infra_error = f"XCTest automation timed out ({timeouts[0].group(0)}) before the scenario completed"
        return XcuitestResult(
            exit_code=res.returncode,
            succeeded=res.ok and any(banner in res.text for banner in SUCCESS_BANNERS) and not failed,
            passed=passed,
            failed=failed,
            observations=observations,
            result_bundle=bundle.name,
            timed_out=res.timed_out,
            infra_error=infra_error,
        )

    async def collect_logs(self, session: DeviceSession) -> Path:
        udid = session.resources["udid"]
        argv = ["xcrun", "simctl", "spawn", udid, "log", "show", "--last", "15m", "--style", "compact"]
        exe = await self._executable_name(session)
        if exe:
            argv += ["--predicate", f'process == "{exe}"']
        res = await self.runner.run(argv, timeout_s=self.config.command_timeout_s, max_output=self.config.max_log_bytes)
        if not res.ok:
            raise ActionFailed("log_failed", res.excerpt(200))
        path = session.artifacts_dir / "simulator.log"
        await self._write_text(path, res.text)
        return path

    async def _executable_name(self, session: DeviceSession) -> str | None:
        res = await self._simctl(["get_app_container", session.resources["udid"], session.app_identifier, "app"])
        if not res.ok or not res.text.strip():
            return None
        info = Path(res.text.strip()) / "Info.plist"

        def _read() -> str | None:
            try:
                with info.open("rb") as fh:
                    value = plistlib.load(fh).get("CFBundleExecutable")
            except (OSError, plistlib.InvalidFileException, ValueError):
                return None
            return value if isinstance(value, str) and EXECUTABLE_RE.match(value) else None

        return await asyncio.to_thread(_read)

    # -------------------------------------------------------------------------------- reset / stop
    async def reset(self, session: DeviceSession) -> None:
        udid = session.resources["udid"]
        policy = session.resources.get("reset_policy", "fresh_snapshot")
        app = session.resources.get("app")
        if policy == "reinstall":
            if not app:
                raise ActionFailed("reinstall_unavailable", "no app artifact was installed in this session")
            await self._simctl(["uninstall", udid, session.app_identifier])
            await self._install(session, Path(app))
            return
        # fresh_snapshot and wipe_data: the simulator has no snapshots, so erase the whole device
        await self._simctl(["shutdown", udid])
        erased = await self._simctl(["erase", udid])
        if not erased.ok:
            raise ActionFailed("erase_failed", erased.excerpt(200))
        await self._boot(session)
        if app:
            await self._install(session, Path(app))

    async def stop(self, session: DeviceSession) -> None:
        udid = session.resources.get("udid")
        if not udid:
            return
        await self._simctl(["shutdown", udid])
        deleted = await self._simctl(["delete", udid])
        if deleted.ok:
            session.resources.pop("udid", None)

    # ------------------------------------------------------------------------------------ plumbing
    async def _simctl(self, args: Sequence[str]) -> CommandResult:
        return await self.runner.run(["xcrun", "simctl", *args], timeout_s=self.config.command_timeout_s)

    @staticmethod
    async def _write_text(path: Path, text: str) -> None:
        def _write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")

        await asyncio.to_thread(_write)

    def manifest(self) -> AdapterManifest:
        return ios_manifest()


def ios_manifest() -> AdapterManifest:
    return AdapterManifest(
        kind="device",
        name="ios-simulator",
        version=VERSION,
        description="iOS Simulator on an authorized macOS worker: simctl lifecycle, install, XCUITest, logs",
        required_host=["macos", "xcode"],
        supported_features=[
            "clean_simulator_per_session",
            "app_install",
            "launch_terminate_open_url",
            "screenshots",
            "xcuitest_test_without_building",
            "unified_log_capture",
            "reset_erase_reinstall",
            "locale_timezone_launch_arguments",
            "run_manifest_export",
        ],
        unsupported_features=[
            "non_macos_hosts",
            "physical_devices",
            "app_store",
            "direct_tap_without_xcuitest",
            "xcode_redistribution",
        ],
        input_schema_ids=["device-profile.v1"],
        required_capabilities=["macos", "xcode", "ios-simulator-runtime"],
        resource_estimates={"cpu_cores": 4, "memory_mib": 4096},
        tested_versions={},
        trusted=True,
    )
