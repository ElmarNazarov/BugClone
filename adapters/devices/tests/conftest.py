# SPDX-License-Identifier: Apache-2.0
"""Scripted subprocess fakes for the device adapter unit tests."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from bugclone_devices.commands import CommandResult


@dataclass
class Call:
    argv: tuple[str, ...]
    env: dict[str, str]
    stdin: bytes | None
    timeout_s: float

    @property
    def args(self) -> str:
        return " ".join(self.argv[1:])


@dataclass
class Rule:
    tool: str
    needle: str
    result: CommandResult | Callable[[Call], CommandResult]
    times: int | None = None


def ok(stdout: str | bytes = "", stderr: str = "", rc: int = 0) -> CommandResult:
    out = stdout.encode() if isinstance(stdout, str) else stdout
    return CommandResult(argv=(), returncode=rc, stdout=out, stderr=stderr.encode())


def fail(stderr: str = "error", rc: int = 1) -> CommandResult:
    return CommandResult(argv=(), returncode=rc, stderr=stderr.encode())


class FakeProcess:
    """A long-running child: ``handler`` maps each written line to response lines."""

    def __init__(
        self, argv: Sequence[str], handler: Callable[[str], list[str]] | None = None, hello: list[str] | None = None
    ) -> None:
        self.argv = tuple(argv)
        self.handler = handler
        self.lines: asyncio.Queue[str] = asyncio.Queue()
        for line in hello or []:
            self.lines.put_nowait(line)
        self.written: list[str] = []
        self._rc: int | None = None
        self.terminated = False

    @property
    def pid(self) -> int | None:
        return 4242

    @property
    def returncode(self) -> int | None:
        return self._rc

    def exit(self, rc: int = 0) -> None:
        self._rc = rc

    async def write_line(self, line: str) -> None:
        self.written.append(line)
        if self.handler is not None:
            for out in self.handler(line):
                self.lines.put_nowait(out)

    async def read_line(self, timeout_s: float) -> str | None:
        try:
            return await asyncio.wait_for(self.lines.get(), timeout=timeout_s)
        except TimeoutError:
            return None

    async def stderr_tail(self) -> str:
        return "fake stderr"

    async def wait(self, timeout_s: float) -> int | None:
        if self._rc is None and self.terminated:
            self._rc = 0
        return self._rc

    async def terminate(self, grace_s: float = 5.0) -> None:
        self.terminated = True
        self._rc = self._rc if self._rc is not None else -15


class FakeRunner:
    def __init__(self, tools: Mapping[str, Path | str] | None = None) -> None:
        self.tools = {k: Path(v) for k, v in (tools or {}).items()}
        self.rules: list[Rule] = []
        self.calls: list[Call] = []
        self.started: list[FakeProcess] = []
        self.start_factory: Callable[[Sequence[str]], FakeProcess] | None = None
        self.start_envs: list[dict[str, str]] = []

    def on(
        self,
        tool: str,
        needle: str,
        result: CommandResult | Callable[[Call], CommandResult],
        times: int | None = None,
    ) -> None:
        self.rules.append(Rule(tool, needle, result, times))

    async def run(
        self,
        argv: Sequence[str],
        *,
        timeout_s: float,
        stdin: bytes | None = None,
        env: Mapping[str, str] | None = None,
        cwd: Path | None = None,
        max_output: int = 4 << 20,
    ) -> CommandResult:
        call = Call(tuple(argv), dict(env or {}), stdin, timeout_s)
        self.calls.append(call)
        tool = Path(argv[0]).stem
        for rule in reversed(self.rules):
            if rule.tool not in (tool, argv[0]) or rule.needle not in call.args:
                continue
            if rule.times is not None:
                if rule.times <= 0:
                    continue
                rule.times -= 1
            res = rule.result(call) if callable(rule.result) else rule.result
            return CommandResult(
                argv=tuple(argv),
                returncode=res.returncode,
                stdout=res.stdout[:max_output],
                stderr=res.stderr,
                timed_out=res.timed_out,
            )
        return CommandResult(argv=tuple(argv), returncode=127, stderr=b"unscripted command")

    async def start(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        cwd: Path | None = None,
        pipe_stdin: bool = False,
    ) -> FakeProcess:
        proc = self.start_factory(argv) if self.start_factory else FakeProcess(argv)
        self.started.append(proc)
        self.start_envs.append(dict(env or {}))
        return proc

    def which(self, name: str, extra_dirs: Sequence[Path] = ()) -> Path | None:
        return self.tools.get(name)

    def find(self, needle: str) -> list[Call]:
        return [c for c in self.calls if needle in " ".join(c.argv)]


@dataclass
class DriverScript:
    """Fake driver.mjs: records commands and answers them from ``responses``."""

    responses: dict[str, Any] = field(default_factory=dict)
    errors: dict[str, tuple[str, str]] = field(default_factory=dict)
    commands: list[dict[str, Any]] = field(default_factory=list)

    def handle(self, line: str) -> list[str]:
        req = json.loads(line)
        self.commands.append(req)
        cmd = req["cmd"]
        if cmd in self.errors:
            code, message = self.errors.pop(cmd)
            return [json.dumps({"id": req["id"], "ok": False, "error": {"code": code, "message": message}})]
        result = self.responses.get(cmd, {})
        if callable(result):
            result = result(req)
        return [json.dumps({"id": req["id"], "ok": True, "result": result})]

    def process(self, argv: Sequence[str]) -> FakeProcess:
        return FakeProcess(argv, self.handle, hello=[json.dumps({"event": "ready", "protocol": 1})])


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.fixture
def png() -> bytes:
    return PNG
