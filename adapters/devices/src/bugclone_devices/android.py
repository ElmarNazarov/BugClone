# SPDX-License-Identifier: Apache-2.0
"""Android emulator adapter (FP-18): clean AVD per session, adb/uiautomator automation, logcat capture.

Everything goes through the Android SDK command-line tools (``adb``, ``emulator``, ``avdmanager``). The
adapter never touches physical devices: it only drives the emulator serial it started itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shlex
import shutil
import socket
import time
from collections.abc import Awaitable, Mapping, Sequence
from pathlib import Path

from defusedxml import ElementTree

from bugclone_devices.base import ActionFailed, DeviceAdapter, write_bytes
from bugclone_devices.commands import CommandResult, CommandRunner, ProcessHandle
from bugclone_devices.models import (
    ANDROID_COMPONENT_RE,
    ANDROID_PACKAGE_RE,
    ActionOutcome,
    DeviceAction,
    DeviceConfig,
    DeviceSession,
    UiNode,
    find_node,
    report,
    safe_name,
)
from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport, DeviceProfile

VERSION = "0.9.0"
CLEAN_SNAPSHOT = "bugclone_clean"
UI_DUMP_PATH = "/sdcard/bugclone_ui.xml"

API_BY_ANDROID_VERSION = {"10": 29, "11": 30, "12": 31, "12L": 32, "13": 33, "14": 34, "15": 35, "16": 36}
ABI_BY_ARCH = {"x86_64": "x86_64", "amd64": "x86_64", "x86": "x86", "arm64": "arm64-v8a", "arm64-v8a": "arm64-v8a"}
SYSTEM_IMAGE_RE = re.compile(r"^system-images;android-(\d{2});([a-z0-9_\-]+);(x86_64|x86|arm64-v8a)$")
LOCALE_RE = re.compile(r"^[a-z]{2,3}(-[A-Z][a-z]{3})?(-[A-Z]{2}|-\d{3})?$")
TIMEZONE_RE = re.compile(r"^[A-Za-z_]+(/[A-Za-z0-9_+\-]+){0,2}$")
KEYCODE_RE = re.compile(r"^(KEYCODE_[A-Z0-9_]+|\d{1,3})$")
URL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s]+$")
TRANSIENT_SERVICE_RE = re.compile(r"Failure calling service|Broken pipe|Can't find service|DeadObjectException")
PM_RETRIES = 5
TRANSIENT_DUMP_RE = re.compile(r"null root node|could not get idle state|Killed")
BOUNDS_RE = re.compile(r"^\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]$")
FRIENDLY_KEYS = {
    "enter": "KEYCODE_ENTER",
    "back": "KEYCODE_BACK",
    "home": "KEYCODE_HOME",
    "tab": "KEYCODE_TAB",
    "delete": "KEYCODE_DEL",
    "backspace": "KEYCODE_DEL",
    "escape": "KEYCODE_ESCAPE",
    "menu": "KEYCODE_MENU",
    "up": "KEYCODE_DPAD_UP",
    "down": "KEYCODE_DPAD_DOWN",
    "left": "KEYCODE_DPAD_LEFT",
    "right": "KEYCODE_DPAD_RIGHT",
}

SDK_REMEDIATION = (
    "Install the Android SDK command-line tools, platform-tools and emulator on a dedicated emulator worker "
    '(e.g. `sdkmanager "platform-tools" "emulator"`), set ANDROID_HOME (or ANDROID_SDK_ROOT) and make sure '
    "hardware acceleration (KVM / WHPX / HVF) is available."
)


def system_image_package(profile: DeviceProfile) -> str:
    """The ``sdkmanager`` package of the profile's system image (``image_ref`` wins)."""
    if profile.image_ref:
        if not SYSTEM_IMAGE_RE.match(profile.image_ref):
            raise ValueError("image_ref must look like 'system-images;android-34;google_apis;x86_64'")
        return profile.image_ref
    raw = profile.os_version.strip()
    raw = raw.removeprefix("android-").removeprefix("api-").removeprefix("API ")
    api = int(raw) if raw.isdigit() and int(raw) >= 21 else API_BY_ANDROID_VERSION.get(raw)
    if api is None:
        raise ValueError("os_version must be an API level (e.g. 34) or an Android version (e.g. 14)")
    abi = ABI_BY_ARCH.get(profile.architecture.lower())
    if abi is None:
        raise ValueError(f"unsupported architecture {profile.architecture!r}")
    return f"system-images;android-{api};google_apis;{abi}"


def parse_ui_dump(xml_text: str) -> list[UiNode]:
    """Flatten a ``uiautomator dump`` hierarchy (parsed with defusedxml) into document-order nodes."""
    start = xml_text.find("<?xml")
    if start < 0:
        start = xml_text.find("<hierarchy")
    end = xml_text.rfind("</hierarchy>")
    if start < 0 or end < 0:
        raise ActionFailed("ui_dump_invalid", "no hierarchy in uiautomator output")
    root = ElementTree.fromstring(xml_text[start : end + len("</hierarchy>")])
    nodes: list[UiNode] = []

    def flag(el: object, name: str, default: bool = False) -> bool:
        value = el.get(name)  # type: ignore[attr-defined]
        return default if value is None else value == "true"

    def walk(el: object, depth: int) -> None:
        for child in list(el):  # type: ignore[call-overload]
            if child.tag == "node":
                m = BOUNDS_RE.match(child.get("bounds", ""))
                bounds = tuple(int(g) for g in m.groups()) if m else (0, 0, 0, 0)
                nodes.append(
                    UiNode(
                        index=len(nodes),
                        depth=depth,
                        class_name=child.get("class", ""),
                        package=child.get("package", ""),
                        resource_id=child.get("resource-id", ""),
                        text=child.get("text", ""),
                        content_desc=child.get("content-desc", ""),
                        bounds=bounds,  # type: ignore[arg-type]
                        clickable=flag(child, "clickable"),
                        enabled=flag(child, "enabled", True),
                        focused=flag(child, "focused"),
                        checked=flag(child, "checked"),
                        visible=flag(child, "visible-to-user", True),
                    )
                )
                walk(child, depth + 1)

    walk(root, 0)
    return nodes


def escape_input_text(text: str) -> str:
    """Quote ``text`` for ``adb shell input text`` (device-side ``sh`` + input's ``%s`` space encoding)."""
    if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in text):
        raise ActionFailed("unsupported_text", "adb input text supports printable ASCII only")
    if "%s" in text:
        raise ActionFailed("unsupported_text", "the literal sequence %s cannot be typed with adb input text")
    return shlex.quote(text.replace(" ", "%s"))


def tool_failure(label: str, res: CommandResult) -> str | None:
    """One line saying how a host tool failed (exit code, timeout or start failure plus a short excerpt)."""
    if res.ok:
        return None
    if res.timed_out:
        return f"{label} timed out"
    excerpt = " ".join(res.excerpt(200).split())
    how = f"exited {res.returncode}" if res.returncode is not None else "could not be started"
    return f"{label} {how}: {excerpt}" if excerpt else f"{label} {how}"


def resolve_keycode(key: str) -> str:
    code = FRIENDLY_KEYS.get(key.lower(), key)
    if not KEYCODE_RE.match(code):
        raise ActionFailed("invalid_key", "key must be a KEYCODE_* name, a keycode number or a known alias")
    return code


class AndroidSdk:
    """Locations of the SDK tools (``ANDROID_HOME`` / ``ANDROID_SDK_ROOT`` first, then ``PATH``)."""

    def __init__(self, root: Path | None, tools: dict[str, Path | None]) -> None:
        self.root = root
        self.tools = tools

    @classmethod
    def discover(cls, runner: CommandRunner, env: Mapping[str, str] | None = None) -> AndroidSdk:
        environ = dict(os.environ if env is None else env)
        root: Path | None = None
        for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
            value = environ.get(var)
            if value and Path(value).is_dir():
                root = Path(value)
                break
        dirs: dict[str, list[Path]] = {"adb": [], "emulator": [], "avdmanager": [], "sdkmanager": []}
        if root is not None:
            dirs["adb"].append(root / "platform-tools")
            dirs["emulator"].append(root / "emulator")
            for sub in ("cmdline-tools/latest/bin", "tools/bin"):
                dirs["avdmanager"].append(root / sub)
                dirs["sdkmanager"].append(root / sub)
        tools = {name: runner.which(name, extra) for name, extra in dirs.items()}
        if root is None and tools["adb"] is not None:
            # platform-tools/adb on PATH: the SDK root is two levels up
            candidate = tools["adb"].resolve().parent.parent
            root = candidate if (candidate / "platform-tools").is_dir() else None
        return cls(root, tools)

    def tool(self, name: str) -> Path:
        path = self.tools.get(name)
        if path is None:
            raise ActionFailed("tool_missing", name)
        return path

    def system_image_dir(self, package: str) -> Path | None:
        if self.root is None:
            return None
        parts = package.split(";")
        return self.root.joinpath(*parts)


class AndroidEmulatorAdapter(DeviceAdapter):
    platform = "android"

    def __init__(
        self,
        config: DeviceConfig,
        runner: CommandRunner | None = None,
        *,
        host: str | None = None,
        env: Mapping[str, str] | None = None,
        hardware_profile: str = "pixel_6",
        poll_interval_s: float = 1.0,
        framework_settle_s: float = 10.0,
    ) -> None:
        super().__init__(config, runner, host=host)
        if not re.fullmatch(r"[A-Za-z0-9_]{1,40}", hardware_profile):
            raise ValueError("hardware_profile must be an avdmanager device id such as pixel_6")
        self.env = env
        self.hardware_profile = hardware_profile
        self.poll_interval_s = poll_interval_s
        self.framework_settle_s = framework_settle_s
        self.sdk = AndroidSdk.discover(self.runner, env)
        self._emulators: dict[str, ProcessHandle] = {}

    # ----------------------------------------------------------------------------------- preflight
    async def preflight(self, profile: DeviceProfile) -> list[CapabilityReport]:
        reports: list[CapabilityReport] = []
        if profile.platform != "android":
            return [report("android-profile", SupportLevel.UNSUPPORTED, "profile is not an Android profile")]
        if profile.automation_driver != "uiautomator2":
            reports.append(
                report(
                    "android-driver",
                    SupportLevel.UNSUPPORTED,
                    f"automation driver {profile.automation_driver!r} is not provided by this adapter",
                    "Use automation_driver 'uiautomator2' (adb + uiautomator); Appium servers are not bundled.",
                )
            )
        if not ANDROID_PACKAGE_RE.match(profile.app_identifier):
            reports.append(
                report("android-app", SupportLevel.UNSUPPORTED, "app_identifier is not a valid Android package name")
            )
        try:
            image = system_image_package(profile)
        except ValueError as exc:
            reports.append(report("android-system-image", SupportLevel.UNSUPPORTED, str(exc)))
            image = None
        missing = [n for n in ("adb", "emulator", "avdmanager") if self.sdk.tools.get(n) is None]
        if missing:
            reports.append(
                report(
                    "android-sdk",
                    SupportLevel.BLOCKED,
                    f"Android SDK tools not found on this host: {', '.join(missing)}",
                    SDK_REMEDIATION,
                )
            )
            return reports
        adb = await self.runner.run([str(self.sdk.tool("adb")), "version"], timeout_s=30)
        emu = await self.runner.run([str(self.sdk.tool("emulator")), "-version"], timeout_s=60)
        if not adb.ok or not emu.ok:
            failures = [tool_failure(label, res) for label, res in (("adb version", adb), ("emulator -version", emu))]
            reports.append(
                report(
                    "android-sdk",
                    SupportLevel.BLOCKED,
                    "; ".join(f for f in failures if f),
                    SDK_REMEDIATION,
                )
            )
            return reports
        adb_version = _first_match(adb.text, r"Version ([0-9][\w.\-]*)") or _first_match(adb.text, r"version ([\d.]+)")
        emu_version = _first_match(emu.text, r"emulator version ([\d.]+)")
        self.tool_versions.update({"adb": adb_version or "unknown", "emulator": emu_version or "unknown"})
        reports.append(
            report(
                "android-sdk",
                SupportLevel.SUPPORTED,
                "adb, emulator and avdmanager are available",
                version=f"adb {adb_version or '?'}, emulator {emu_version or '?'}",
            )
        )
        if image is not None:
            image_dir = self.sdk.system_image_dir(image)
            if image_dir is None or not await asyncio.to_thread(image_dir.is_dir):
                reports.append(
                    report(
                        "android-system-image",
                        SupportLevel.BLOCKED,
                        f"system image {image} is not installed",
                        f'Run `sdkmanager "{image}"` on the emulator worker (the SDK license must be accepted there).',
                    )
                )
            else:
                reports.append(report("android-system-image", SupportLevel.SUPPORTED, f"{image} installed"))
        accel = await self.runner.run([str(self.sdk.tool("emulator")), "-accel-check"], timeout_s=60)
        if accel.ok:
            reports.append(report("android-acceleration", SupportLevel.SUPPORTED, "hardware acceleration available"))
        else:
            reports.append(
                report(
                    "android-acceleration",
                    SupportLevel.BLOCKED,
                    "emulator hardware acceleration is not available",
                    "Enable KVM (Linux), WHPX / Hyper-V platform (Windows) or HVF (macOS) on the emulator worker.",
                )
            )
        if not LOCALE_RE.match(profile.locale):
            reports.append(report("android-locale", SupportLevel.UNSUPPORTED, "locale must be a BCP-47 tag like en-US"))
        if not TIMEZONE_RE.match(profile.timezone):
            reports.append(report("android-timezone", SupportLevel.UNSUPPORTED, "timezone must be an IANA name"))
        return reports

    # --------------------------------------------------------------------------------------- start
    async def _start(self, profile: DeviceProfile, app_artifact: Path | None, session: DeviceSession) -> None:
        session.resources["reset_policy"] = profile.reset_policy
        image = system_image_package(profile)
        avd_name = safe_name(f"{profile.profile_id}-{session.session_id}")
        avd_home = session.artifacts_dir / "avd"
        await asyncio.to_thread(avd_home.mkdir, parents=True, exist_ok=True)
        session.resources.update({"avd_name": avd_name, "avd_home": str(avd_home)})
        env = self._tool_env(avd_home)
        created = await self.runner.run(
            [
                str(self.sdk.tool("avdmanager")),
                "create",
                "avd",
                "--name",
                avd_name,
                "--package",
                image,
                "--device",
                self.hardware_profile,
                "--force",
            ],
            timeout_s=self.config.command_timeout_s,
            stdin=b"no\n",
            env=env,
        )
        if not created.ok:
            raise ActionFailed("avd_create_failed", created.excerpt())
        await self._tune_avd(avd_home / f"{avd_name}.avd" / "config.ini", profile)
        port = await self._free_console_port()
        serial = f"emulator-{port}"
        session.device_id = serial
        session.resources.update({"serial": serial, "port": str(port)})
        argv = [
            str(self.sdk.tool("emulator")),
            "-avd",
            avd_name,
            "-port",
            str(port),
            "-no-window",
            "-no-audio",
            "-no-boot-anim",
            "-wipe-data",
            "-no-snapshot-load",
            "-no-snapshot-save",
            "-change-locale",
            profile.locale,
            "-timezone",
            profile.timezone,
        ]
        if self.config.lab_proxy:
            argv += ["-http-proxy", self.config.lab_proxy]
        self._emulators[session.session_id] = await self.runner.start(argv, env=env)
        await self._wait_for_boot(session)
        await self._wait_for_framework(session, profile.locale)
        for setting in ("window_animation_scale", "transition_animation_scale", "animator_duration_scale"):
            await self._shell(session, ["settings", "put", "global", setting, "0"])
        if app_artifact is not None:
            session.resources["apk"] = str(app_artifact)
            await self._install(session, app_artifact)
        if profile.reset_policy == "fresh_snapshot":
            saved = await self._adb(session, ["emu", "avd", "snapshot", "save", CLEAN_SNAPSHOT])
            if not saved.ok or "OK" not in saved.text:
                raise ActionFailed("snapshot_save_failed", saved.excerpt())
            session.resources["snapshot"] = CLEAN_SNAPSHOT

    def _tool_env(self, avd_home: Path) -> dict[str, str]:
        env = {"ANDROID_AVD_HOME": str(avd_home)}
        if self.sdk.root is not None:
            env.update({"ANDROID_HOME": str(self.sdk.root), "ANDROID_SDK_ROOT": str(self.sdk.root)})
        return env

    async def _tune_avd(self, config_ini: Path, profile: DeviceProfile) -> None:
        lines = ["hw.keyboard=yes", "hw.audioInput=no", "hw.gps=no", "hw.camera.back=none", "hw.camera.front=none"]
        if profile.viewport:
            w, h = profile.viewport
            lines += [f"hw.lcd.width={int(w)}", f"hw.lcd.height={int(h)}"]

        def _append() -> None:
            if config_ini.exists():
                with config_ini.open("a", encoding="utf-8", newline="\n") as fh:
                    fh.write("\n" + "\n".join(lines) + "\n")

        await asyncio.to_thread(_append)

    async def _free_console_port(self) -> int:
        listed = await self.runner.run([str(self.sdk.tool("adb")), "devices"], timeout_s=30)
        used = {int(m) for m in re.findall(r"emulator-(\d+)", listed.text)}
        for port in range(5554, 5684, 2):
            if port in used:
                continue
            if _port_free(port) and _port_free(port + 1):
                return port
        raise ActionFailed("no_emulator_port", "all emulator console ports 5554-5682 are in use")

    async def _wait_for_boot(self, session: DeviceSession) -> None:
        deadline = time.monotonic() + self.config.boot_timeout_s
        emulator = self._emulators.get(session.session_id)
        while time.monotonic() < deadline:
            if emulator is not None and emulator.returncode is not None:
                tail = (await emulator.stderr_tail())[-300:]
                raise ActionFailed("emulator_exited", f"emulator exited with {emulator.returncode}: {tail}")
            res = await self._shell(session, ["getprop", "sys.boot_completed"], timeout_s=15)
            if res.ok and res.text.strip() == "1":
                return
            await asyncio.sleep(self.poll_interval_s)
        raise ActionFailed("boot_timeout", f"emulator did not boot within {self.config.boot_timeout_s:.0f}s")

    async def _wait_for_framework(self, session: DeviceSession, locale: str) -> None:
        """Wait until the framework runs with ``locale`` and has been stable for two polls.

        ``-change-locale`` makes the emulator restart the Android framework a few seconds *after*
        ``sys.boot_completed=1`` (a new system_server, the package service briefly gone). Installing or driving
        the app before that restart has finished fails at random, so readiness means: the requested locale is
        applied, the package service answers and system_server kept the same pid for ``framework_settle_s``
        (the locale property can be set just before the old system_server goes down).
        """
        deadline = time.monotonic() + self.config.boot_timeout_s
        emulator = self._emulators.get(session.session_id)
        last_pid: str | None = None
        stable = 0
        ready_since = 0.0
        state = "not polled"
        while time.monotonic() < deadline:
            if emulator is not None and emulator.returncode is not None:
                tail = (await emulator.stderr_tail())[-300:]
                raise ActionFailed("emulator_exited", f"emulator exited with {emulator.returncode}: {tail}")
            applied = (await self._shell(session, ["getprop", "persist.sys.locale"], timeout_s=15)).text.strip()
            pid_res = await self._shell(session, ["pidof", "system_server"], timeout_s=15)
            pid = pid_res.text.strip() if pid_res.ok else ""
            service = await self._shell(session, ["pm", "path", "android"], timeout_s=15)
            ready = applied == locale and bool(pid) and service.ok and "package:" in service.text
            state = f"locale {applied or 'unset'}, system_server {pid or 'down'}, package service " + (
                "up" if service.ok and "package:" in service.text else "down"
            )
            if ready:
                if pid != last_pid:
                    stable, last_pid, ready_since = 0, pid, time.monotonic()
                stable += 1
                if stable >= 2 and time.monotonic() - ready_since >= self.framework_settle_s:
                    return
            else:
                stable, last_pid = 0, None
            await asyncio.sleep(max(self.poll_interval_s, 0.01))
        raise ActionFailed(
            "framework_not_ready",
            f"the framework did not settle with locale {locale} within {self.config.boot_timeout_s:.0f}s ({state})",
        )

    async def _install(self, session: DeviceSession, apk: Path) -> None:
        if apk.suffix.lower() != ".apk" or not await asyncio.to_thread(apk.is_file):
            raise ActionFailed("invalid_artifact", "app artifact must be an existing .apk file")
        res = await self._adb(session, ["install", "-r", "-g", str(apk)], timeout_s=self.config.install_timeout_s)
        if not res.ok or "Success" not in res.text:
            raise ActionFailed("install_failed", res.excerpt(200))

    # ------------------------------------------------------------------------------------- actions
    async def perform(self, session: DeviceSession, action: DeviceAction, index: int) -> ActionOutcome:
        pkg = session.app_identifier
        kind = action.kind
        if kind == "launch":
            await self._launch(session, pkg)
            return self.outcome(action, index, True)
        if kind == "terminate":
            await self._check(self._shell(session, ["am", "force-stop", pkg]), "terminate_failed")
            return self.outcome(action, index, True)
        if kind == "tap":
            x, y = await self._target_point(session, action)
            await self._check(self._shell(session, ["input", "tap", str(x), str(y)]), "tap_failed")
            return self.outcome(action, index, True)
        if kind == "type_text":
            assert action.text is not None
            escaped = escape_input_text(action.text)
            if action.selector is not None:
                x, y = await self._target_point(session, action)
                await self._check(self._shell(session, ["input", "tap", str(x), str(y)]), "tap_failed")
            await self._check(self._shell_raw(session, f"input text {escaped}"), "type_failed")
            return self.outcome(action, index, True)
        if kind in ("press_key", "back", "home"):
            key = {"back": "KEYCODE_BACK", "home": "KEYCODE_HOME"}.get(kind) or resolve_keycode(action.key or "")
            await self._check(self._shell(session, ["input", "keyevent", key]), "key_failed")
            return self.outcome(action, index, True)
        if kind == "swipe":
            assert action.point is not None and action.to_point is not None
            (x1, y1), (x2, y2) = action.point, action.to_point
            argv = ["input", "swipe", str(x1), str(y1), str(x2), str(y2), str(action.duration_ms)]
            await self._check(self._shell(session, argv), "swipe_failed")
            return self.outcome(action, index, True)
        if kind in ("wait_for", "assert_visible", "assert_text"):
            assert action.selector is not None
            node = await self._wait_node(session, action)
            if kind == "assert_text":
                actual = node.text if node else None
                ok = node is not None and actual == action.text
                err = None if ok else ("element_not_found" if node is None else "text_mismatch")
                return self.outcome(action, index, ok, error=err, text=(actual or "")[:500], visible=node is not None)
            ok = node is not None
            text = node.text[:500] if node is not None else None
            return self.outcome(action, index, ok, error=None if ok else "element_not_found", text=text, visible=ok)
        if kind == "screenshot":
            path = self.screenshot_path(session, action, index)
            await self.screenshot(session, path)
            return self.outcome(action, index, True, screenshot_ref=self.relative_ref(session, path))
        if kind == "open_url":
            assert action.url is not None
            if not URL_RE.match(action.url):
                raise ActionFailed("invalid_url", "url must be absolute without whitespace")
            argv = ["am", "start", "-W", "-a", "android.intent.action.VIEW", "-d", action.url]
            await self._check(self._shell(session, argv), "open_url_failed")
            return self.outcome(action, index, True, url=action.url)
        if kind == "sleep":
            await asyncio.sleep(action.duration_ms / 1000)
            return self.outcome(action, index, True)
        raise ActionFailed("unsupported_action", kind)

    async def _launch(self, session: DeviceSession, pkg: str) -> None:
        resolved = await self._shell(session, ["cmd", "package", "resolve-activity", "--brief", pkg])
        component = resolved.text.strip().splitlines()[-1].strip() if resolved.ok and resolved.text.strip() else ""
        if not ANDROID_COMPONENT_RE.match(component):
            seen = " ".join(resolved.excerpt(160).split())
            raise ActionFailed("launch_failed", f"no launcher activity found for the app package (resolver: {seen})")
        res = await self._shell(session, ["am", "start", "-W", "-n", component])
        if res.timed_out:
            # Seen on hosted emulators right after `pm clear`: the activity manager never answers. That is the
            # device bridge failing, not the app: stop the package and try once more, then report a driver timeout
            # (an infrastructure outcome the oracle never judges).
            await self._shell(session, ["am", "force-stop", pkg])
            res = await self._shell(session, ["am", "start", "-W", "-n", component])
            if res.timed_out:
                raise ActionFailed("driver_timeout", "am start -W did not return twice")
        if not res.ok or "Error" in res.text:
            raise ActionFailed("launch_failed", res.excerpt(200))

    async def _target_point(self, session: DeviceSession, action: DeviceAction) -> tuple[int, int]:
        if action.selector is None:
            assert action.point is not None
            return action.point
        node = await self._wait_node(session, action)
        if node is None:
            raise ActionFailed("element_not_found", action.selector.describe())
        if not node.enabled:
            raise ActionFailed("element_disabled", action.selector.describe())
        return node.center

    async def _wait_node(self, session: DeviceSession, action: DeviceAction) -> UiNode | None:
        assert action.selector is not None
        if action.selector.css is not None:
            raise ActionFailed("unsupported_selector", "css selectors are not available on Android")
        deadline = time.monotonic() + action.timeout_ms / 1000
        while True:
            try:
                node = find_node(await self.dump_ui(session), action.selector)
            except ActionFailed as exc:
                # The window may not be accessible yet (right after a launch): keep polling until the deadline.
                if exc.code != "ui_dump_failed" or not TRANSIENT_DUMP_RE.search(exc.detail):
                    raise
                if time.monotonic() >= deadline:
                    raise
                node = None
            if node is not None and node.visible:
                return node
            if time.monotonic() >= deadline:
                return None
            await asyncio.sleep(min(self.poll_interval_s, 0.5))

    async def dump_ui(self, session: DeviceSession) -> list[UiNode]:
        dumped = await self._shell(session, ["uiautomator", "dump", UI_DUMP_PATH])
        if not dumped.ok:
            raise ActionFailed("ui_dump_failed", dumped.excerpt(200))
        xml = await self._adb(session, ["exec-out", "cat", UI_DUMP_PATH])
        if not xml.ok:
            raise ActionFailed("ui_dump_failed", xml.excerpt(200))
        return parse_ui_dump(xml.text)

    async def screenshot(self, session: DeviceSession, dest: Path) -> Path:
        res = await self._adb(session, ["exec-out", "screencap", "-p"], max_output=64 * 1024 * 1024)
        if not res.ok or not res.stdout.startswith(b"\x89PNG"):
            raise ActionFailed("screenshot_failed", "screencap did not return a PNG")
        await write_bytes(dest, res.stdout)
        return dest

    async def collect_logs(self, session: DeviceSession) -> Path:
        argv = ["logcat", "-d", "-v", "threadtime"]
        pid = await self._shell(session, ["pidof", session.app_identifier])
        if pid.ok and pid.text.strip().split()[:1] and pid.text.strip().split()[0].isdigit():
            argv += ["--pid", pid.text.strip().split()[0]]
        res = await self._adb(session, argv, max_output=self.config.max_log_bytes)
        if not res.ok:
            raise ActionFailed("logcat_failed", res.excerpt(200))
        path = session.artifacts_dir / "logcat.txt"
        await write_bytes(path, res.stdout)
        return path

    # -------------------------------------------------------------------------------- reset / stop
    async def reset(self, session: DeviceSession) -> None:
        policy = session.resources.get("reset_policy", "wipe_data")
        pkg = session.app_identifier
        if policy == "fresh_snapshot":
            if "snapshot" not in session.resources:
                raise ActionFailed("snapshot_missing", "no clean snapshot was saved for this session")
            res = await self._adb(session, ["emu", "avd", "snapshot", "load", CLEAN_SNAPSHOT])
            if not res.ok or "OK" not in res.text:
                raise ActionFailed("snapshot_load_failed", res.excerpt(200))
            await self._wait_for_boot(session)
        elif policy == "reinstall":
            apk = session.resources.get("apk")
            if not apk:
                raise ActionFailed("reinstall_unavailable", "no app artifact was installed in this session")
            await self._adb(session, ["uninstall", pkg])
            await self._install(session, Path(apk))
        else:
            await self._shell(session, ["am", "force-stop", pkg])
            res = await self._shell(session, ["pm", "clear", pkg])
            attempt = 1
            while not (res.ok and "Success" in res.text) and attempt < PM_RETRIES and _transient(res):
                await asyncio.sleep(self.poll_interval_s * 2 * attempt)
                res = await self._shell(session, ["pm", "clear", pkg])
                attempt += 1
            if not res.ok or "Success" not in res.text:
                raise ActionFailed("wipe_failed", res.excerpt(200))

    async def stop(self, session: DeviceSession) -> None:
        proc = self._emulators.pop(session.session_id, None)
        if session.resources.get("serial") and proc is not None and proc.returncode is None:
            await self._adb(session, ["emu", "kill"], timeout_s=30)
            if await proc.wait(60) is None:
                await proc.terminate(grace_s=10)
        elif proc is not None:
            await proc.terminate(grace_s=5)
        avd_name = session.resources.get("avd_name")
        avd_home = session.resources.get("avd_home")
        if avd_name and avd_home and self.sdk.tools.get("avdmanager") is not None:
            await self.runner.run(
                [str(self.sdk.tool("avdmanager")), "delete", "avd", "--name", avd_name],
                timeout_s=self.config.command_timeout_s,
                env=self._tool_env(Path(avd_home)),
            )
        if avd_home:
            await asyncio.to_thread(shutil.rmtree, avd_home, True)
            session.resources.pop("avd_home", None)

    # ------------------------------------------------------------------------------------ plumbing
    async def _adb(
        self, session: DeviceSession, args: Sequence[str], *, timeout_s: float | None = None, max_output: int = 8 << 20
    ) -> CommandResult:
        serial = session.resources.get("serial") or session.device_id
        if not re.fullmatch(r"emulator-\d{4}", serial or ""):
            raise ActionFailed("invalid_serial", "only emulator serials started by this adapter are driven")
        argv = [str(self.sdk.tool("adb")), "-s", serial, *args]
        return await self.runner.run(argv, timeout_s=timeout_s or self.config.command_timeout_s, max_output=max_output)

    async def _shell(
        self, session: DeviceSession, args: Sequence[str], *, timeout_s: float | None = None
    ) -> CommandResult:
        # adb joins shell arguments into one device-side sh command line: quote every argument.
        return await self._adb(session, ["shell", " ".join(shlex.quote(a) for a in args)], timeout_s=timeout_s)

    async def _shell_raw(self, session: DeviceSession, command: str) -> CommandResult:
        """Only for commands whose variable parts were already quoted by this module."""
        return await self._adb(session, ["shell", command])

    @staticmethod
    async def _check(pending: Awaitable[CommandResult], code: str) -> CommandResult:
        res = await pending
        if not res.ok:
            raise ActionFailed(code, res.excerpt(200))
        return res

    def manifest(self) -> AdapterManifest:
        return android_manifest()


def android_manifest() -> AdapterManifest:
    return AdapterManifest(
        kind="device",
        name="android-emulator",
        version=VERSION,
        description="Android emulator worker: clean AVD per session, adb + uiautomator actions, logcat capture",
        required_host=["android-sdk", "emulator-acceleration"],
        supported_features=[
            "clean_avd_per_session",
            "apk_install",
            "uiautomator_hierarchy",
            "tap_type_key_swipe",
            "assert_visible_text",
            "screenshots",
            "logcat_capture",
            "reset_fresh_snapshot_reinstall_wipe_data",
            "locale_timezone_viewport",
            "run_manifest_export",
        ],
        unsupported_features=["physical_devices", "appium_server", "play_store", "hardware_sensors"],
        input_schema_ids=["device-profile.v1"],
        required_capabilities=["android-sdk", "hardware-acceleration"],
        resource_estimates={"cpu_cores": 4, "memory_mib": 4096},
        tested_versions={"emulator": "35.x", "api": "34"},
        trusted=True,
    )


def _transient(res: CommandResult) -> bool:
    """A binder hiccup of the package service (seen right after a run on API 34), worth another attempt."""
    return res.timed_out or bool(TRANSIENT_SERVICE_RE.search(f"{res.err_text}\n{res.text}"))


def _first_match(text: str, pattern: str) -> str | None:
    m = re.search(pattern, text)
    return m.group(1) if m else None


def _port_free(port: int) -> bool:
    with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True
