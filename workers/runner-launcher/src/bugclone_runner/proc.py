# SPDX-License-Identifier: Apache-2.0
"""Bounded asyncio subprocess execution (argv lists only, never a shell).

Child processes receive a *minimal* environment: the launcher never forwards arbitrary host
environment variables (credentials) to the Docker CLI, kubectl or anything they start.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

DEFAULT_MAX_OUTPUT = 8 * 1024 * 1024
_CHUNK = 64 * 1024

# Variables the container CLIs need to find their configuration, credential helpers and engine.
_PASSTHROUGH_ENV = frozenset(
    {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "WINDIR",
        "COMSPEC",
        "TEMP",
        "TMP",
        "TMPDIR",
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMW6432",
        "XDG_RUNTIME_DIR",
        "XDG_CONFIG_HOME",
        "LANG",
        "LC_ALL",
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_CONFIG",
        "DOCKER_CERT_PATH",
        "DOCKER_TLS_VERIFY",
        "KUBECONFIG",
        # In-cluster configuration of kubectl (the Helm worker's projected service account token).
        "KUBERNETES_SERVICE_HOST",
        "KUBERNETES_SERVICE_PORT",
        "KUBECACHEDIR",
    }
)


def minimal_env(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() in _PASSTHROUGH_ENV}
    env["DOCKER_CLI_HINTS"] = "false"
    env["COMPOSE_ANSI"] = "never"
    env["COMPOSE_PROGRESS"] = "quiet"
    env["BUILDKIT_PROGRESS"] = "plain"
    if extra:
        env.update(extra)
    return env


@dataclass
class ProcResult:
    argv: list[str]
    returncode: int
    stdout: bytes
    stderr: bytes
    duration_ms: int
    timed_out: bool = False
    stdout_truncated: bool = False
    stderr_truncated: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    def text(self) -> str:
        return self.stdout.decode("utf-8", errors="replace")

    def err_text(self, limit: int = 2000) -> str:
        text = self.stderr.decode("utf-8", errors="replace").strip()
        return text[-limit:]


async def _drain(stream: asyncio.StreamReader | None, limit: int) -> tuple[bytes, bool]:
    if stream is None:
        return b"", False
    buf = bytearray()
    truncated = False
    while True:
        chunk = await stream.read(_CHUNK)
        if not chunk:
            break
        if len(buf) < limit:
            room = limit - len(buf)
            buf.extend(chunk[:room])
            if len(chunk) > room:
                truncated = True
        else:
            truncated = True
    return bytes(buf), truncated


async def run_process(
    argv: Sequence[str],
    *,
    input_bytes: bytes | None = None,
    timeout_s: float = 60.0,
    env: Mapping[str, str] | None = None,
    max_output: int = DEFAULT_MAX_OUTPUT,
    cwd: str | None = None,
) -> ProcResult:
    """Run ``argv``; never raises on non-zero exit or timeout (inspect the result instead).

    Raises ``FileNotFoundError`` when the executable does not exist.
    """
    started = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE if input_bytes is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=dict(env) if env is not None else minimal_env(),
        cwd=cwd,
    )

    async def feed() -> None:
        if input_bytes is None or proc.stdin is None:
            return
        try:
            proc.stdin.write(input_bytes)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            try:
                proc.stdin.close()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    io_task = asyncio.gather(feed(), _drain(proc.stdout, max_output), _drain(proc.stderr, max_output))
    timed_out = False
    try:
        _, (out, out_cut), (err, err_cut) = await asyncio.wait_for(asyncio.shield(io_task), timeout=timeout_s)
        await asyncio.wait_for(proc.wait(), timeout=max(1.0, timeout_s))
    except TimeoutError:
        timed_out = True
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            _, (out, out_cut), (err, err_cut) = await asyncio.wait_for(io_task, timeout=10)
        except (TimeoutError, asyncio.CancelledError):
            io_task.cancel()
            out, out_cut, err, err_cut = b"", True, b"", True
        try:
            await asyncio.wait_for(proc.wait(), timeout=10)
        except TimeoutError:
            pass
    except asyncio.CancelledError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        raise
    return ProcResult(
        argv=list(argv),
        returncode=proc.returncode if proc.returncode is not None else -1,
        stdout=out,
        stderr=err,
        duration_ms=int((time.monotonic() - started) * 1000),
        timed_out=timed_out,
        stdout_truncated=out_cut,
        stderr_truncated=err_cut,
    )
