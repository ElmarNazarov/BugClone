# SPDX-License-Identifier: Apache-2.0
"""Hardware and environment description published with every report (Master §14.3: hardware,
versions and cache state are part of the methodology). No hostnames, user names or secrets."""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from bugclone_bench.results import EnvironmentInfo
from bugclone_domain.version import TOOL_VERSION


def memory_bytes() -> int | None:
    if sys.platform.startswith("linux"):
        try:
            for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
        except (OSError, ValueError):
            return None
        return None
    if sys.platform == "win32":

        class _MemoryStatus(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _MemoryStatus()
        status.dwLength = ctypes.sizeof(_MemoryStatus)
        try:
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):  # type: ignore[attr-defined]
                return int(status.ullTotalPhys)
        except (AttributeError, OSError):
            return None
        return None
    if sys.platform == "darwin":
        out = _run(["sysctl", "-n", "hw.memsize"])
        return int(out) if out and out.isdigit() else None
    return None


def _run(argv: list[str], *, cwd: Path | None = None, timeout: float = 10.0) -> str | None:
    if shutil.which(argv[0]) is None:
        return None
    try:
        proc = subprocess.run(
            argv,
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def git_commit(repo: Path | None) -> str | None:
    if repo is None:
        return None
    out = _run(["git", "rev-parse", "HEAD"], cwd=repo)
    if out and len(out) in (40, 64) and all(c in "0123456789abcdef" for c in out):
        return out
    return None


def docker_server_version() -> str | None:
    return _run(["docker", "version", "--format", "{{.Server.Version}}"], timeout=15.0)


def redact_url(url: str | None) -> str | None:
    """Keep only scheme://host:port; never paths, queries or credentials."""
    if not url:
        return None
    parts = urlsplit(url)
    if not parts.scheme or not parts.hostname:
        return None
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{parts.hostname}{port}"


def environment(
    *,
    backend: str,
    api_url: str | None = None,
    model_provider: str | None = None,
    model: str | None = None,
    cache_state: Literal["cold", "warm", "unknown"] = "unknown",
    repo: Path | None = None,
    probe_docker: bool = True,
) -> EnvironmentInfo:
    return EnvironmentInfo(
        os=f"{platform.system()} {platform.release()}",
        platform=platform.platform(terse=True),
        machine=platform.machine(),
        python=platform.python_version(),
        cpu_count=os.cpu_count(),
        memory_bytes=memory_bytes(),
        backend=backend,
        api_url=redact_url(api_url),
        model_provider=model_provider,
        model=model,
        cache_state=cache_state,
        git_commit=git_commit(repo),
        docker_server=docker_server_version() if probe_docker else None,
        tool_version=TOOL_VERSION,
    )
