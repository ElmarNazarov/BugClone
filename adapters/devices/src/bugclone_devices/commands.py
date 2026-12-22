# SPDX-License-Identifier: Apache-2.0
"""Subprocess plumbing shared by the device adapters.

All external tools are invoked with argv lists (never a shell), with timeouts, bounded output capture and a
scrubbed environment. Adapters depend on the :class:`CommandRunner` protocol so unit tests can substitute
scripted fakes.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

DEFAULT_MAX_OUTPUT = 4 * 1024 * 1024

# Variables that may carry credentials and must not leak into device tooling.
_SCRUBBED_ENV_PREFIXES = ("AWS_", "AZURE_", "GOOGLE_", "GITHUB_", "GH_", "OPENAI_", "ANTHROPIC_", "BUGCLONE_SECRET")
_SCRUBBED_ENV_NAMES = frozenset({"NPM_TOKEN", "NODE_AUTH_TOKEN", "DOCKER_AUTH_CONFIG", "HTTP_PROXY", "HTTPS_PROXY"})


@dataclass(frozen=True)
class CommandResult:
    argv: tuple[str, ...]
    returncode: int | None
    stdout: bytes = b""
    stderr: bytes = b""
    timed_out: bool = False
    duration_ms: int = 0
    truncated: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    @property
    def text(self) -> str:
        return self.stdout.decode("utf-8", errors="replace")

    @property
    def err_text(self) -> str:
        return self.stderr.decode("utf-8", errors="replace")

    def excerpt(self, limit: int = 400) -> str:
        """A short diagnostic excerpt (stderr first). Callers must not pass it user payloads."""
        raw = (self.err_text or self.text).strip()
        if len(raw) <= limit:
            return raw
        # Keep the first line (an exception message, say) as well as the end of a long output.
        first = raw.splitlines()[0].strip()
        if len(first) <= limit // 2:
            tail = limit - len(first) - 5
            return f"{first} ... {raw[-tail:]}"
        return raw[-limit:]


@runtime_checkable
class ProcessHandle(Protocol):
    """A long-running child process (emulator, Electron driver)."""

    @property
    def pid(self) -> int | None: ...

    @property
    def returncode(self) -> int | None: ...

    async def write_line(self, line: str) -> None: ...

    async def read_line(self, timeout_s: float) -> str | None: ...

    async def stderr_tail(self) -> str: ...

    async def wait(self, timeout_s: float) -> int | None: ...

    async def terminate(self, grace_s: float = 5.0) -> None: ...


class CommandRunner(Protocol):
    async def run(
        self,
        argv: Sequence[str],
        *,
        timeout_s: float,
        stdin: bytes | None = None,
        env: Mapping[str, str] | None = None,
        cwd: Path | None = None,
        max_output: int = DEFAULT_MAX_OUTPUT,
    ) -> CommandResult: ...

    async def start(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        cwd: Path | None = None,
        pipe_stdin: bool = False,
    ) -> ProcessHandle: ...

    def which(self, name: str, extra_dirs: Sequence[Path] = ()) -> Path | None: ...


def scrubbed_env(extra: Mapping[str, str] | None = None, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Copy of the environment without credential-bearing variables, plus ``extra``."""
    src = dict(os.environ if base is None else base)
    env = {
        k: v
        for k, v in src.items()
        if not k.upper().startswith(_SCRUBBED_ENV_PREFIXES) and k.upper() not in _SCRUBBED_ENV_NAMES
    }
    env.update(extra or {})
    return env


async def _read_bounded(stream: asyncio.StreamReader | None, limit: int) -> tuple[bytes, bool]:
    if stream is None:
        return b"", False
    chunks: list[bytes] = []
    size = 0
    truncated = False
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            break
        if size < limit:
            keep = chunk[: limit - size]
            chunks.append(keep)
            size += len(keep)
            truncated = truncated or len(keep) < len(chunk)
        else:
            truncated = True
    return b"".join(chunks), truncated


async def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        proc.kill()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(proc.wait(), timeout=5)


class AsyncProcessHandle:
    def __init__(self, proc: asyncio.subprocess.Process, stderr_limit: int = 64 * 1024) -> None:
        self._proc = proc
        self._stderr = bytearray()
        self._stderr_limit = stderr_limit
        self._stderr_task = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        stream = self._proc.stderr
        if stream is None:
            return
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                return
            self._stderr.extend(chunk)
            if len(self._stderr) > self._stderr_limit:
                del self._stderr[: len(self._stderr) - self._stderr_limit]

    @property
    def pid(self) -> int | None:
        return self._proc.pid

    @property
    def returncode(self) -> int | None:
        return self._proc.returncode

    async def write_line(self, line: str) -> None:
        if self._proc.stdin is None:
            raise RuntimeError("process was started without a stdin pipe")
        self._proc.stdin.write(line.encode("utf-8") + b"\n")
        await self._proc.stdin.drain()

    async def read_line(self, timeout_s: float) -> str | None:
        if self._proc.stdout is None:
            return None
        try:
            raw = await asyncio.wait_for(self._proc.stdout.readline(), timeout=timeout_s)
        except TimeoutError:
            return None
        if not raw:
            return None
        return raw.decode("utf-8", errors="replace").rstrip("\r\n")

    async def stderr_tail(self) -> str:
        return bytes(self._stderr[-2000:]).decode("utf-8", errors="replace")

    async def wait(self, timeout_s: float) -> int | None:
        try:
            return await asyncio.wait_for(self._proc.wait(), timeout=timeout_s)
        except TimeoutError:
            return None

    async def terminate(self, grace_s: float = 5.0) -> None:
        if self._proc.returncode is None:
            if self._proc.stdin is not None:
                with contextlib.suppress(Exception):
                    self._proc.stdin.close()
            with contextlib.suppress(ProcessLookupError):
                self._proc.terminate()
            if await self.wait(grace_s) is None:
                await _kill_tree(self._proc)
        self._stderr_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await self._stderr_task


@dataclass
class SubprocessRunner:
    """Real runner: ``asyncio.create_subprocess_exec`` with argv lists only."""

    base_env: Mapping[str, str] | None = None
    path_override: str | None = None
    _which_cache: dict[tuple[str, tuple[str, ...]], Path | None] = field(default_factory=dict)

    async def run(
        self,
        argv: Sequence[str],
        *,
        timeout_s: float,
        stdin: bytes | None = None,
        env: Mapping[str, str] | None = None,
        cwd: Path | None = None,
        max_output: int = DEFAULT_MAX_OUTPUT,
    ) -> CommandResult:
        args = _windows_wrap(list(argv))
        started = time.monotonic()
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=scrubbed_env(env, self.base_env),
                cwd=str(cwd) if cwd else None,
            )
        except (FileNotFoundError, PermissionError, OSError) as exc:
            return CommandResult(argv=tuple(argv), returncode=None, stderr=type(exc).__name__.encode(), duration_ms=0)

        async def _communicate() -> tuple[bytes, bool, bytes, bool]:
            if stdin is not None and proc.stdin is not None:
                proc.stdin.write(stdin)
                with contextlib.suppress(ConnectionError):
                    await proc.stdin.drain()
                proc.stdin.close()
            (out, t1), (err, t2) = await asyncio.gather(
                _read_bounded(proc.stdout, max_output), _read_bounded(proc.stderr, 64 * 1024)
            )
            await proc.wait()
            return out, t1, err, t2

        try:
            out, t_out, err, _ = await asyncio.wait_for(_communicate(), timeout=timeout_s)
        except TimeoutError:
            await _kill_tree(proc)
            return CommandResult(
                argv=tuple(argv),
                returncode=proc.returncode,
                timed_out=True,
                duration_ms=int((time.monotonic() - started) * 1000),
            )
        return CommandResult(
            argv=tuple(argv),
            returncode=proc.returncode,
            stdout=out,
            stderr=err,
            duration_ms=int((time.monotonic() - started) * 1000),
            truncated=t_out,
        )

    async def start(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        cwd: Path | None = None,
        pipe_stdin: bool = False,
    ) -> ProcessHandle:
        proc = await asyncio.create_subprocess_exec(
            *_windows_wrap(list(argv)),
            stdin=asyncio.subprocess.PIPE if pipe_stdin else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=scrubbed_env(env, self.base_env),
            cwd=str(cwd) if cwd else None,
            limit=16 * 1024 * 1024,
        )
        return AsyncProcessHandle(proc)

    def which(self, name: str, extra_dirs: Sequence[Path] = ()) -> Path | None:
        key = (name, tuple(str(d) for d in extra_dirs))
        if key in self._which_cache:
            return self._which_cache[key]
        found: Path | None = None
        for d in extra_dirs:
            hit = shutil.which(name, path=str(d))
            if hit:
                found = Path(hit)
                break
        if found is None:
            hit = shutil.which(name, path=self.path_override)
            found = Path(hit) if hit else None
        self._which_cache[key] = found
        return found


def _windows_wrap(argv: list[str]) -> list[str]:
    """``.bat``/``.cmd`` tools (avdmanager.bat, sdkmanager.bat) cannot be exec'd directly on Windows.

    They run through ``cmd.exe /d /c``. To make sure the command processor cannot reinterpret anything,
    the tool path must not contain quotes or cmd metacharacters and no argument may contain whitespace,
    quotes or metacharacters (so ``list2cmdline`` adds at most the one pair of quotes around the path,
    which cmd keeps as-is).
    """
    if sys.platform != "win32" or not argv or Path(argv[0]).suffix.lower() not in (".bat", ".cmd"):
        return argv
    unsafe = set('&|<>^%!"()\r\n')
    if any(ch in unsafe for ch in argv[0]):
        raise ValueError("tool path contains characters that are unsafe for a Windows batch wrapper")
    for arg in argv[1:]:
        if not arg or any(ch in unsafe or ch.isspace() for ch in arg):
            raise ValueError("argument contains characters that are unsafe for a Windows batch wrapper")
    comspec = os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe")
    return [comspec, "/d", "/c", *argv]


def host_platform() -> str:
    """``linux`` / ``darwin`` / ``win32`` (``sys.platform`` normalised)."""
    if sys.platform.startswith("linux"):
        return "linux"
    return sys.platform
