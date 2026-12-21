# SPDX-License-Identifier: Apache-2.0
"""Local runtime management for ``bugclone up/down/status``.

Lite mode starts ``python -m bugclone_api serve`` and ``python -m bugclone_orchestrator worker`` as
background processes. Pid files and logs live in ``{BUGCLONE_HOME}/logs``. Compose mode drives
``docker compose -f infrastructure/compose/compose.local.yaml``. Only processes recorded in our own
pid files are ever stopped, and a pid file whose process start marker no longer matches is treated
as stale. That way a recycled pid is never killed.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SERVICES = ("api", "worker")
COMPOSE_RELATIVE = Path("infrastructure") / "compose" / "compose.local.yaml"
# Platform branches test ``sys.platform`` directly so mypy type-checks the Windows and POSIX code on any host.


@dataclass(frozen=True)
class PidRecord:
    name: str
    pid: int
    started_at: str
    marker: str | None
    argv: list[str]
    api_url: str | None = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


def logs_dir(home: Path) -> Path:
    return home / "logs"


def pid_path(home: Path, name: str) -> Path:
    return logs_dir(home) / f"{name}.pid"


def log_path(home: Path, name: str) -> Path:
    return logs_dir(home) / f"{name}.log"


def module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


# --------------------------------------------------------------------------------------- processes
def process_marker(pid: int) -> str | None:
    """An identity marker for a running process (its start time), or None if unknown/not running."""
    if sys.platform == "win32":
        return _windows_creation_time(pid)
    stat = Path(f"/proc/{pid}/stat")
    try:
        fields = stat.read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[1].split()
        return fields[19]  # starttime (field 22 overall)
    except (OSError, IndexError):
        return None


def _windows_creation_time(pid: int) -> str | None:
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        created = times[0]
        return str((created.dwHighDateTime << 32) | created.dwLowDateTime)
    finally:
        kernel32.CloseHandle(handle)


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    with contextlib.suppress(ChildProcessError, OSError):
        reaped, _ = os.waitpid(pid, os.WNOHANG)
        if reaped == pid:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def record_alive(record: PidRecord) -> bool:
    """The recorded process is still the one we started."""
    if not pid_alive(record.pid):
        return False
    if record.marker is None:
        return True
    current = process_marker(record.pid)
    return current is None or current == record.marker


def terminate(pid: int, *, timeout: float = 10.0) -> bool:
    """Stop a process tree we started. Returns True when it is gone."""
    if not pid_alive(pid):
        return True
    if sys.platform == "win32":
        taskkill = shutil.which("taskkill") or str(
            Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe"
        )
        subprocess.run([taskkill, "/PID", str(pid), "/T", "/F"], capture_output=True, check=False, timeout=60)
    else:
        import signal

        try:
            os.killpg(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and pid_alive(pid):
            time.sleep(0.1)
        if pid_alive(pid):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pid, signal.SIGKILL)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and pid_alive(pid):
        time.sleep(0.1)
    return not pid_alive(pid)


def spawn(argv: list[str], *, log_file: Path, env: dict[str, str], cwd: Path) -> subprocess.Popen[bytes]:
    """Start a detached background process with stdout/stderr appended to ``log_file``."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    with open(log_file, "ab") as log:
        stamp = f"\n--- {datetime.now(UTC).isoformat()} starting {argv[2] if len(argv) > 2 else argv[0]}\n"
        log.write(stamp.encode())
        log.flush()
        return subprocess.Popen(  # argv list, no shell
            argv, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=env, cwd=cwd, **kwargs
        )


# --------------------------------------------------------------------------------------- pid files
def read_record(home: Path, name: str) -> PidRecord | None:
    path = pid_path(home, name)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return PidRecord(
            name=str(raw["name"]),
            pid=int(raw["pid"]),
            started_at=str(raw.get("started_at", "")),
            marker=raw.get("marker"),
            argv=[str(a) for a in raw.get("argv", [])],
            api_url=raw.get("api_url"),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_record(home: Path, record: PidRecord) -> None:
    path = pid_path(home, record.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".pid.tmp")
    tmp.write_text(record.to_json() + "\n", encoding="utf-8")
    os.replace(tmp, path)


def remove_record(home: Path, name: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        pid_path(home, name).unlink()


def new_record(name: str, proc: subprocess.Popen[bytes], argv: list[str], api_url: str | None) -> PidRecord:
    return PidRecord(
        name=name,
        pid=proc.pid,
        started_at=datetime.now(UTC).isoformat(),
        marker=process_marker(proc.pid),
        argv=argv,
        api_url=api_url,
    )


# --------------------------------------------------------------------------------------- network
def port_in_use(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) == 0


def wait_until(predicate: Callable[[], bool], *, timeout: float, interval: float = 0.5) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        if predicate():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)


# --------------------------------------------------------------------------------------- compose
def find_compose_file(explicit: Path | None = None, start: Path | None = None) -> Path | None:
    if explicit is not None:
        return explicit if explicit.is_file() else None
    here = (start or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        candidate = folder / COMPOSE_RELATIVE
        if candidate.is_file():
            return candidate
    return None


def run_tool(argv: list[str], *, timeout: float = 30.0, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run a host tool (argv list, no shell). Missing tools raise FileNotFoundError."""
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
        cwd=cwd,
    )


def docker_compose_available() -> tuple[bool, str]:
    docker = shutil.which("docker")
    if docker is None:
        return False, "docker CLI not found on PATH"
    try:
        result = run_tool([docker, "compose", "version", "--short"], timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"docker compose probe failed: {type(exc).__name__}"
    if result.returncode != 0:
        return False, "docker compose v2 plugin is not available"
    return True, result.stdout.strip()


def python_child_env(home: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["BUGCLONE_HOME"] = str(home)
    env.setdefault("PYTHONUNBUFFERED", "1")
    if extra:
        env.update(extra)
    return env


def python_argv(module: str, *args: str) -> list[str]:
    return [sys.executable, "-m", module, *args]
