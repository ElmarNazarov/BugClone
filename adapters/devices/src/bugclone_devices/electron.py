# SPDX-License-Identifier: Apache-2.0
"""Electron adapter (FP-20): owner-provided Electron app in an isolated session with a fresh userData dir.

The app is driven by a small Node helper (``electron_driver/driver.mjs``) that uses Playwright's Electron API
when the app directory provides Playwright, and the Chrome DevTools Protocol otherwise. External network
traffic is pointed at the lab proxy (or at a discard address when none is configured).
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import re
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from bugclone_devices.base import ActionFailed, DeviceAdapter
from bugclone_devices.commands import CommandRunner, ProcessHandle
from bugclone_devices.models import (
    ActionOutcome,
    DeviceAction,
    DeviceConfig,
    DeviceSelector,
    DeviceSession,
    report,
)
from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport, DeviceProfile

VERSION = "0.9.0"
DRIVER_PATH = Path(__file__).resolve().parent / "electron_driver" / "driver.mjs"
MIN_NODE_PLAYWRIGHT = 18
MIN_NODE_CDP = 22
DISCARD_PROXY = "http://127.0.0.1:9"
KEY_NAMES = {
    "enter": "Enter",
    "tab": "Tab",
    "escape": "Escape",
    "backspace": "Backspace",
    "delete": "Delete",
    "up": "ArrowUp",
    "down": "ArrowDown",
    "left": "ArrowLeft",
    "right": "ArrowRight",
    "home": "Home",
    "end": "End",
    "pageup": "PageUp",
    "pagedown": "PageDown",
    "space": "Space",
}
URL_RE = re.compile(r"^(file|https?|app):/{2,3}[^\s]*$")
LOCALE_RE = re.compile(r"^[a-z]{2,3}(-[A-Z]{2})?$")
TIMEZONE_RE = re.compile(r"^[A-Za-z_]+(/[A-Za-z0-9_+\-]+){0,2}$")
NODE_REMEDIATION = "Install Node.js >= 22 on the Electron worker (CDP mode) or provide Playwright in the app (>= 18)."
ELECTRON_REMEDIATION = (
    "Set the profile's image_ref to the owner-provided application directory with its dependencies installed "
    "(node_modules/electron present), or to a packaged Electron executable."
)


class DriverCallError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class ElectronDriverClient:
    """JSON-lines client of ``driver.mjs``."""

    def __init__(
        self,
        runner: CommandRunner,
        node: Path | str,
        *,
        wrapper: list[str] | None = None,
        env: Mapping[str, str] | None = None,
        cwd: Path | None = None,
        driver_path: Path = DRIVER_PATH,
    ) -> None:
        self.runner = runner
        self.argv = [*(wrapper or []), str(node), str(driver_path)]
        self.env = dict(env or {})
        self.cwd = cwd
        self.proc: ProcessHandle | None = None
        self._ids = itertools.count(1)
        self._lock = asyncio.Lock()

    async def open(self, timeout_s: float = 30.0) -> dict[str, Any]:
        self.proc = await self.runner.start(self.argv, env=self.env, cwd=self.cwd, pipe_stdin=True)
        line = await self.proc.read_line(timeout_s)
        hello = _parse(line)
        if hello is None or hello.get("event") != "ready":
            tail = (await self.proc.stderr_tail())[-300:]
            await self.close()
            raise DriverCallError("driver_start_failed", f"electron driver did not start: {tail}")
        return hello

    async def call(self, cmd: str, *, timeout_s: float = 60.0, **params: Any) -> dict[str, Any]:
        if self.proc is None:
            raise DriverCallError("driver_closed", "driver is not running")
        async with self._lock:
            req_id = next(self._ids)
            await self.proc.write_line(json.dumps({"id": req_id, "cmd": cmd, **params}))
            loop = asyncio.get_running_loop()
            deadline = loop.time() + timeout_s
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise DriverCallError("driver_timeout", f"{cmd} timed out")
                line = await self.proc.read_line(remaining)
                if line is None:
                    if self.proc.returncode is not None:
                        raise DriverCallError("driver_exited", "electron driver exited")
                    continue
                msg = _parse(line)
                if msg is None or msg.get("id") != req_id:
                    continue
                if msg.get("ok"):
                    result = msg.get("result")
                    return result if isinstance(result, dict) else {}
                err = msg.get("error") or {}
                raise DriverCallError(str(err.get("code", "driver_error")), str(err.get("message", ""))[:300])

    async def close(self) -> None:
        if self.proc is None:
            return
        proc, self.proc = self.proc, None
        if proc.returncode is None:
            try:
                await proc.write_line(json.dumps({"id": 0, "cmd": "shutdown"}))
            except (OSError, RuntimeError):
                pass
            if await proc.wait(15) is None:
                await proc.terminate(grace_s=5)
        else:
            await proc.terminate(grace_s=1)


def _parse(line: str | None) -> dict[str, Any] | None:
    if not line:
        return None
    try:
        msg = json.loads(line)
    except json.JSONDecodeError:
        return None
    return msg if isinstance(msg, dict) else None


def _css_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\a ") + '"'


def driver_selector(sel: DeviceSelector) -> dict[str, Any]:
    """Translate a :class:`DeviceSelector` into the driver's ``{css, text, text_contains, index}`` form."""
    if sel.class_name is not None:
        raise ActionFailed("unsupported_selector", "class_name selectors are Android-only; use css")
    css = sel.css
    attrs = ""
    if sel.resource_id is not None:
        attrs += f"[id={_css_string(sel.resource_id)}]"
    if sel.content_desc is not None:
        attrs += f"[aria-label={_css_string(sel.content_desc)}]"
    if attrs:
        css = f"{css or '*'}{attrs}" if not css or "," not in css else f":is({css}){attrs}"
    return {"css": css, "text": sel.text, "text_contains": sel.text_contains, "index": sel.index}


class ElectronAdapter(DeviceAdapter):
    platform = "electron"

    def __init__(
        self,
        config: DeviceConfig,
        runner: CommandRunner | None = None,
        *,
        host: str | None = None,
        env: Mapping[str, str] | None = None,
        electron_binary: Path | None = None,
        driver_mode: str = "auto",
        launch_timeout_s: float = 60.0,
    ) -> None:
        super().__init__(config, runner, host=host)
        if driver_mode not in ("auto", "playwright", "cdp"):
            raise ValueError("driver_mode must be auto, playwright or cdp")
        self.env = dict(os.environ if env is None else env)
        self.electron_binary = electron_binary
        self.driver_mode = driver_mode
        self.launch_timeout_s = launch_timeout_s
        self._clients: dict[str, ElectronDriverClient] = {}
        self._launch: dict[str, dict[str, Any]] = {}

    # ----------------------------------------------------------------------------------- discovery
    def app_dir(self, profile: DeviceProfile) -> Path | None:
        if not profile.image_ref:
            return None
        p = Path(profile.image_ref)
        return p if p.is_dir() else None

    def resolve_electron(self, profile: DeviceProfile) -> tuple[Path | None, list[str]]:
        """``(executable, leading app args)``: a dev app dir runs ``electron <dir>``, a packaged app runs alone."""
        if self.electron_binary is not None:
            app = self.app_dir(profile)
            return (self.electron_binary if self.electron_binary.is_file() else None, [str(app)] if app else [])
        if not profile.image_ref:
            return None, []
        ref = Path(profile.image_ref)
        if ref.is_file():
            return ref, []
        if not ref.is_dir():
            return None, []
        dist = ref / "node_modules" / "electron" / "dist"
        for candidate in (
            dist / "electron.exe",
            dist / "electron",
            dist / "Electron.app" / "Contents" / "MacOS" / "Electron",
        ):
            if candidate.is_file():
                return candidate, [str(ref)]
        return None, []

    def electron_version(self, profile: DeviceProfile) -> str | None:
        app = self.app_dir(profile)
        if app is None:
            return None
        pkg = app / "node_modules" / "electron" / "package.json"
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        version = data.get("version") if isinstance(data, dict) else None
        return str(version) if version else None

    def playwright_available(self, profile: DeviceProfile) -> bool:
        app = self.app_dir(profile)
        if app is None:
            return False
        modules = app / "node_modules"
        return any((modules / name / "package.json").is_file() for name in ("playwright", "playwright-core"))

    def display_wrapper(self) -> tuple[list[str] | None, str]:
        """Linux needs an X/Wayland display; use ``xvfb-run`` when none is present."""
        if self.host != "linux":
            return [], "native desktop session"
        if self.env.get("DISPLAY") or self.env.get("WAYLAND_DISPLAY"):
            return [], "existing display"
        xvfb = self.runner.which("xvfb-run")
        if xvfb is None:
            return None, "no display and xvfb-run not found"
        return [str(xvfb), "-a", "--server-args=-screen 0 1280x1024x24"], "xvfb-run"

    # ----------------------------------------------------------------------------------- preflight
    async def preflight(self, profile: DeviceProfile) -> list[CapabilityReport]:
        if profile.platform != "electron":
            return [report("electron-profile", SupportLevel.UNSUPPORTED, "profile is not an Electron profile")]
        reports: list[CapabilityReport] = []
        if profile.automation_driver != "playwright-electron":
            reports.append(
                report(
                    "electron-driver",
                    SupportLevel.UNSUPPORTED,
                    f"automation driver {profile.automation_driver!r} is not provided by this adapter",
                    "Use automation_driver 'playwright-electron'.",
                )
            )
        if self.host == "linux":
            reports.append(report("electron-host", SupportLevel.SUPPORTED, "Linux test session"))
        else:
            reports.append(
                report(
                    "electron-host",
                    SupportLevel.EXPERIMENTAL,
                    f"the supported Electron profile is an isolated Linux session; {self.host} runs it in the "
                    "local desktop session without display isolation",
                    "Use a dedicated Linux Electron worker for verified runs.",
                )
            )
        if not LOCALE_RE.match(profile.locale) or not TIMEZONE_RE.match(profile.timezone):
            reports.append(report("electron-locale", SupportLevel.UNSUPPORTED, "locale/timezone must be BCP-47 / IANA"))
        node = self.runner.which("node")
        node_major = 0
        if node is None:
            reports.append(report("electron-node", SupportLevel.BLOCKED, "node not found", NODE_REMEDIATION))
        else:
            res = await self.runner.run([str(node), "--version"], timeout_s=30)
            m = re.match(r"v(\d+)\.", res.text.strip()) if res.ok else None
            node_major = int(m.group(1)) if m else 0
            self.tool_versions["node"] = res.text.strip() or "unknown"
            if node_major < MIN_NODE_PLAYWRIGHT:
                reports.append(
                    report("electron-node", SupportLevel.BLOCKED, "node is missing or too old", NODE_REMEDIATION)
                )
            else:
                reports.append(
                    report("electron-node", SupportLevel.SUPPORTED, "node available", version=res.text.strip())
                )
        executable, _ = await asyncio.to_thread(self.resolve_electron, profile)
        if executable is None:
            reports.append(
                report("electron-binary", SupportLevel.BLOCKED, "no Electron executable found", ELECTRON_REMEDIATION)
            )
        else:
            version = await asyncio.to_thread(self.electron_version, profile)
            self.tool_versions["electron"] = version or "packaged"
            reports.append(
                report("electron-binary", SupportLevel.SUPPORTED, "Electron executable found", version=version)
            )
        has_playwright = await asyncio.to_thread(self.playwright_available, profile)
        mode = self._mode(has_playwright)
        if mode == "playwright" and not has_playwright:
            reports.append(
                report(
                    "electron-automation",
                    SupportLevel.BLOCKED,
                    "Playwright mode requested but the app directory provides no playwright",
                    "Add playwright (or playwright-core) to the app's dev dependencies or use driver_mode 'auto'.",
                )
            )
        elif mode == "cdp" and node is not None and node_major < MIN_NODE_CDP:
            reports.append(
                report(
                    "electron-automation",
                    SupportLevel.BLOCKED,
                    "CDP mode needs Node.js >= 22 (global WebSocket)",
                    NODE_REMEDIATION,
                )
            )
        else:
            reports.append(report("electron-automation", SupportLevel.SUPPORTED, f"driver mode {mode}"))
        wrapper, detail = self.display_wrapper()
        if wrapper is None:
            reports.append(
                report(
                    "electron-display",
                    SupportLevel.BLOCKED,
                    detail,
                    "Install Xvfb (`xvfb-run`) on the Electron worker or provide a display.",
                )
            )
        else:
            reports.append(report("electron-display", SupportLevel.SUPPORTED, detail))
        return reports

    def _mode(self, has_playwright: bool) -> str:
        if self.driver_mode != "auto":
            return self.driver_mode
        return "playwright" if has_playwright else "cdp"

    # --------------------------------------------------------------------------------------- start
    def launch_params(self, profile: DeviceProfile, session: DeviceSession) -> dict[str, Any]:
        executable, app_args = self.resolve_electron(profile)
        if executable is None:
            raise ActionFailed("electron_missing", "no Electron executable")
        if self.config.lab_proxy:
            switches = [f"--proxy-server={self.config.lab_proxy}"]
        else:
            switches = [
                f"--proxy-server={DISCARD_PROXY}",
                "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
            ]
        switches += [f"--lang={profile.locale}", "--no-first-run", "--disable-background-networking"]
        lang = profile.locale.replace("-", "_")
        env = {"TZ": profile.timezone, "LANG": f"{lang}.UTF-8", "ELECTRON_NO_ATTACH_CONSOLE": "1"}
        app_dir = self.app_dir(profile)
        return {
            "mode": self._mode(self.playwright_available(profile)),
            "executable": str(executable),
            "args": app_args,
            "switches": switches,
            "cwd": str(app_dir) if app_dir else None,
            "env": env,
            "userDataDir": str(session.artifacts_dir / "user-data"),
            "viewport": list(profile.viewport) if profile.viewport else None,
            "timeoutMs": int(self.launch_timeout_s * 1000),
        }

    async def _start(self, profile: DeviceProfile, app_artifact: Path | None, session: DeviceSession) -> None:
        if app_artifact is not None:
            raise ActionFailed("invalid_artifact", "Electron apps are referenced by the profile's image_ref")
        node = self.runner.which("node")
        wrapper, _ = self.display_wrapper()
        if node is None or wrapper is None:
            raise ActionFailed("electron_prerequisite_missing", "node or display disappeared after preflight")
        params = await asyncio.to_thread(self.launch_params, profile, session)
        session.resources.update(
            {"user_data_dir": params["userDataDir"], "reset_policy": profile.reset_policy, "mode": params["mode"]}
        )
        client = ElectronDriverClient(self.runner, node, wrapper=wrapper, cwd=session.artifacts_dir)
        await client.open()
        self._clients[session.session_id] = client
        self._launch[session.session_id] = params
        await self._launch_app(session)

    async def _launch_app(self, session: DeviceSession) -> None:
        client = self._client(session)
        params = self._launch[session.session_id]
        try:
            result = await client.call("launch", timeout_s=self.launch_timeout_s + 15, **params)
        except DriverCallError as exc:
            raise ActionFailed(exc.code, exc.message) from exc
        driver_pid = client.proc.pid if client.proc else None
        session.device_id = str(result.get("pid") or driver_pid or "")
        session.resources["driver_pid"] = str(driver_pid or "")
        session.resources["mode"] = str(result.get("mode", params["mode"]))

    def _client(self, session: DeviceSession) -> ElectronDriverClient:
        client = self._clients.get(session.session_id)
        if client is None:
            raise ActionFailed("not_running", "no driver for this session")
        return client

    # ------------------------------------------------------------------------------------- actions
    async def perform(self, session: DeviceSession, action: DeviceAction, index: int) -> ActionOutcome:
        client = self._client(session)
        kind = action.kind
        timeout_s = action.timeout_ms / 1000 + 30
        try:
            if kind == "launch":
                ping = await client.call("ping", timeout_s=30)
                if not ping.get("running"):
                    await self._launch_app(session)
                return self.outcome(action, index, True)
            if kind == "terminate":
                await client.call("close", timeout_s=60)
                return self.outcome(action, index, True)
            if kind == "tap":
                if action.selector is None:
                    raise ActionFailed("unsupported_action", "Electron taps need a selector")
                await client.call(
                    "click", selector=driver_selector(action.selector), timeoutMs=action.timeout_ms, timeout_s=timeout_s
                )
                return self.outcome(action, index, True)
            if kind == "type_text":
                if action.selector is not None:
                    await client.call(
                        "fill",
                        selector=driver_selector(action.selector),
                        text=action.text,
                        timeoutMs=action.timeout_ms,
                        timeout_s=timeout_s,
                    )
                else:
                    await client.call("type", text=action.text, timeout_s=timeout_s)
                return self.outcome(action, index, True)
            if kind == "press_key":
                key = KEY_NAMES.get((action.key or "").lower(), action.key or "")
                await client.call("press", key=key, timeout_s=timeout_s)
                return self.outcome(action, index, True)
            if kind in ("wait_for", "assert_visible", "assert_text"):
                assert action.selector is not None
                q = await client.call(
                    "query",
                    selector=driver_selector(action.selector),
                    visible=True,
                    timeoutMs=action.timeout_ms,
                    timeout_s=timeout_s,
                )
                found, visible = bool(q.get("found")), bool(q.get("visible"))
                if kind == "assert_text":
                    text = q.get("text") if found else None
                    ok = found and text == action.text
                    err = None if ok else ("element_not_found" if not found else "text_mismatch")
                    return self.outcome(action, index, ok, error=err, text=(text or "")[:500], visible=visible)
                ok = found and visible
                text = str(q.get("text"))[:500] if found and q.get("text") is not None else None
                return self.outcome(
                    action, index, ok, error=None if ok else "element_not_found", text=text, visible=visible
                )
            if kind == "screenshot":
                path = self.screenshot_path(session, action, index)
                await client.call("screenshot", path=str(path), timeout_s=timeout_s)
                return self.outcome(action, index, True, screenshot_ref=self.relative_ref(session, path))
            if kind == "open_url":
                if not action.url or not URL_RE.match(action.url):
                    raise ActionFailed("invalid_url", "only file:, http(s): and app: URLs can be opened")
                res = await client.call("navigate", url=action.url, timeoutMs=action.timeout_ms, timeout_s=timeout_s)
                return self.outcome(action, index, True, url=str(res.get("url", ""))[:2000])
            if kind == "sleep":
                await asyncio.sleep(action.duration_ms / 1000)
                return self.outcome(action, index, True)
        except DriverCallError as exc:
            raise ActionFailed(exc.code, exc.message) from exc
        raise ActionFailed("unsupported_action", f"{kind} is not available for Electron")

    async def current_url(self, session: DeviceSession) -> str:
        res = await self._client(session).call("url", timeout_s=30)
        return str(res.get("url", ""))

    async def collect_logs(self, session: DeviceSession) -> Path:
        res = await self._client(session).call("logs", timeout_s=30)
        lines = [str(x) for x in res.get("lines", []) if isinstance(x, str)]
        text = "\n".join(lines)
        data = text.encode("utf-8")[-self.config.max_log_bytes :]
        path = session.artifacts_dir / "electron.log"

        def _write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("ab") as fh:
                fh.write(data + (b"\n" if data else b""))

        await asyncio.to_thread(_write)
        return path

    # -------------------------------------------------------------------------------- reset / stop
    async def reset(self, session: DeviceSession) -> None:
        """Every policy maps to: close the app, discard userData, relaunch (the app directory is read-only)."""
        client = self._client(session)
        try:
            await client.call("close", timeout_s=60)
        except DriverCallError as exc:
            raise ActionFailed(exc.code, exc.message) from exc
        user_data = session.resources.get("user_data_dir")
        if user_data:
            await asyncio.to_thread(shutil.rmtree, user_data, True)
        await self._launch_app(session)

    async def stop(self, session: DeviceSession) -> None:
        client = self._clients.pop(session.session_id, None)
        self._launch.pop(session.session_id, None)
        if client is not None:
            try:
                await client.call("close", timeout_s=60)
            except DriverCallError:
                pass
            await client.close()
        user_data = session.resources.pop("user_data_dir", None)
        if user_data:
            await asyncio.to_thread(shutil.rmtree, user_data, True)

    def manifest(self) -> AdapterManifest:
        return electron_manifest()


def electron_manifest() -> AdapterManifest:
    return AdapterManifest(
        kind="device",
        name="electron",
        version=VERSION,
        description="Owner-provided Electron app: fresh userData, lab-only network, Playwright Electron or CDP driver",
        required_host=["linux", "node"],
        supported_features=[
            "fresh_user_data_dir",
            "lab_proxy_or_discard_network",
            "playwright_electron_driver",
            "cdp_driver",
            "click_fill_type_press",
            "assert_visible_text",
            "screenshots",
            "console_and_main_process_logs",
            "reset_relaunch",
            "run_manifest_export",
        ],
        experimental_features=["windows_or_macos_local_session"],
        unsupported_features=["arbitrary_native_binaries", "desktop_rpa", "swipe_gestures", "multi_window_selection"],
        input_schema_ids=["device-profile.v1"],
        required_capabilities=["node", "electron-binary", "display-or-xvfb"],
        resource_estimates={"cpu_cores": 2, "memory_mib": 1024},
        tested_versions={"node": "26", "cdp_target": "chromium"},
        trusted=True,
    )
