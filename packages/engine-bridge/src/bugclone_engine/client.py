# SPDX-License-Identifier: Apache-2.0
"""Async JSONL client for the Rust constraint engine (``bugclone-engine serve``).

One long-lived subprocess per client; requests are serialized, matched by ``request_id`` and
bounded by a timeout. A crashed engine is restarted transparently once per request (every engine
operation is a pure function of its input, so a retry is safe); timeouts kill the process and
raise ``EngineCallError(BUDGET)``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import sys
from collections import deque
from collections.abc import Iterator, Sequence
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from pydantic import ValidationError

from bugclone_domain.enums import EngineErrorCode, ErrorCode
from bugclone_domain.errors import BackendUnavailableError, BugCloneError
from bugclone_domain.ids import new_id
from bugclone_domain.models.dataset import DatasetSchema, Fixture, RowRef
from bugclone_domain.models.engine import (
    CandidateGenerateInput,
    CandidateGenerateResult,
    CandidateScoreInput,
    CandidateScoreResult,
    EngineInfoResult,
    EngineResponse,
    GraphClosureInput,
    GraphClosureResult,
    GraphSccInput,
    GraphSccResult,
    GraphValidateInput,
    GraphValidateResult,
    ReduceNextInput,
    ReduceNextResult,
)
from bugclone_domain.version import ENGINE_PROTOCOL

__all__ = [
    "ENV_ENGINE_BIN",
    "ENV_ENGINE_IMAGE",
    "EngineCallError",
    "EngineClient",
    "find_engine_binary",
    "resolve_engine_command",
]

ENV_ENGINE_BIN = "BUGCLONE_ENGINE_BIN"
ENV_ENGINE_IMAGE = "BUGCLONE_ENGINE_IMAGE"
REMEDIATION = "just build-engine"
BINARY_NAME = "bugclone-engine.exe" if sys.platform == "win32" else "bugclone-engine"
# Largest single response line accepted from the engine (fixtures can be large).
STREAM_LIMIT = 512 * 1024 * 1024
STDERR_TAIL_BYTES = 4096
CLOSE_GRACE_S = 5.0
# Windows Code Integrity ("An Application Control policy has blocked this file").
_WIN_APP_CONTROL_BLOCKED = 4551

_ENGINE_TO_ERROR_CODE: dict[EngineErrorCode, ErrorCode] = {
    EngineErrorCode.SCHEMA_MISMATCH: ErrorCode.SCHEMA_MISMATCH,
    EngineErrorCode.UNSUPPORTED_CONSTRAINT: ErrorCode.UNSUPPORTED_CONSTRAINT,
    EngineErrorCode.BUDGET: ErrorCode.BUDGET_EXHAUSTED,
    EngineErrorCode.INVALID_INPUT: ErrorCode.VALIDATION_FAILED,
    EngineErrorCode.ENGINE_ERROR: ErrorCode.ENGINE_ERROR,
}


class EngineCallError(Exception):
    """Typed failure of one engine call. ``message`` never contains dataset values."""

    code: EngineErrorCode
    message: str
    details: dict[str, Any]

    def __init__(self, code: EngineErrorCode, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"{code.value}: {message}")
        self.code = code
        self.message = message
        self.details = dict(details or {})

    @property
    def error_code(self) -> ErrorCode:
        """Platform error code (§10.1) for API envelopes."""
        return _ENGINE_TO_ERROR_CODE[self.code]

    def to_bugclone_error(self) -> BugCloneError:
        return BugCloneError(
            self.message, code=self.error_code, details={"engine_code": self.code.value, **self.details}
        )


# ---------------------------------------------------------------------------------- discovery


def _repo_roots() -> Iterator[Path]:
    """Directories above this module and the working directory that contain the engine sources."""
    seen: set[Path] = set()
    for start in (Path(__file__).resolve().parent, Path.cwd().resolve()):
        for d in (start, *start.parents):
            if d in seen:
                continue
            seen.add(d)
            if (d / "packages" / "engine-rs" / "Cargo.toml").is_file():
                yield d


def _candidate_binaries() -> Iterator[Path]:
    target_dir = os.environ.get("CARGO_TARGET_DIR")
    for profile in ("release", "debug"):
        for root in _repo_roots():
            yield root / "packages" / "engine-rs" / "target" / profile / BINARY_NAME
        if target_dir:
            yield Path(target_dir) / profile / BINARY_NAME


def find_engine_binary() -> str:
    """Locate ``bugclone-engine``: ``$BUGCLONE_ENGINE_BIN``, then the workspace ``target/release``
    and ``target/debug`` builds (also under ``$CARGO_TARGET_DIR``), then ``PATH``."""
    explicit = os.environ.get(ENV_ENGINE_BIN)
    if explicit:
        path = Path(explicit)
        if path.is_file():
            return str(path)
        raise BackendUnavailableError(
            f"{ENV_ENGINE_BIN} points to a file that does not exist",
            details={"env": ENV_ENGINE_BIN, "remediation": REMEDIATION},
        )
    for candidate in _candidate_binaries():
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("bugclone-engine")
    if found:
        return found
    raise BackendUnavailableError(
        "bugclone-engine binary not found",
        details={
            "remediation": REMEDIATION,
            "searched": [
                ENV_ENGINE_BIN,
                "packages/engine-rs/target/release",
                "packages/engine-rs/target/debug",
                "PATH",
            ],
            "alternative": f"set {ENV_ENGINE_IMAGE} to run the engine in Docker",
        },
    )


def _container_command(image: str) -> list[str]:
    docker = shutil.which("docker")
    if docker is None:
        raise BackendUnavailableError(
            f"{ENV_ENGINE_IMAGE} is set but the docker CLI is not available",
            details={"remediation": "install Docker or unset " + ENV_ENGINE_IMAGE},
        )
    return [
        docker,
        "run",
        "--rm",
        "-i",
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges:true",
        "--pids-limit",
        "64",
        "--memory",
        "4g",
        "--label",
        "org.bugclone.component=engine",
        image,
        "serve",
    ]


def resolve_engine_command(binary: str | None = None) -> list[str]:
    """argv that starts ``bugclone-engine serve``.

    Precedence: explicit ``binary``; ``$BUGCLONE_ENGINE_BIN``; ``$BUGCLONE_ENGINE_IMAGE`` (the
    engine runs in a locked-down container: no network, read-only, no capabilities); the
    workspace builds; ``PATH``.
    """
    if binary:
        return [binary, "serve"]
    if not os.environ.get(ENV_ENGINE_BIN):
        image = os.environ.get(ENV_ENGINE_IMAGE)
        if image:
            return _container_command(image)
    return [find_engine_binary(), "serve"]


def _spawn_error(program: str, exc: OSError) -> BackendUnavailableError:
    name = Path(program).name
    if getattr(exc, "winerror", None) == _WIN_APP_CONTROL_BLOCKED:
        return BackendUnavailableError(
            "Windows Application Control (Smart App Control) blocked the engine binary",
            details={
                "program": name,
                "remediation": (
                    f"run the engine in Docker (set {ENV_ENGINE_IMAGE}=bugclone/engine:dev after `docker build`), "
                    "or use a binary your device policy allows; BugClone never changes security settings"
                ),
            },
        )
    return BackendUnavailableError(
        "could not start the engine process",
        details={"program": name, "errno": exc.errno, "remediation": REMEDIATION},
    )


# ---------------------------------------------------------------------------------- client


class EngineClient:
    """Async client for one ``bugclone-engine serve`` subprocess."""

    def __init__(self, binary: str | None = None, timeout_s: float = 120.0) -> None:
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        self._binary = binary
        self._timeout = timeout_s
        self._command: list[str] | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail: deque[bytes] = deque()
        self._stderr_size = 0
        self._lock = asyncio.Lock()
        self.restarts = 0

    @classmethod
    def from_command(cls, argv: Sequence[str], timeout_s: float = 120.0) -> Self:
        """Client for an explicit argv that already includes the ``serve`` subcommand (wrappers,
        containers, test doubles). No discovery is performed."""
        if not argv:
            raise ValueError("argv must not be empty")
        client = cls(timeout_s=timeout_s)
        client._command = [str(a) for a in argv]
        return client

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.close()

    @property
    def command(self) -> list[str] | None:
        return list(self._command) if self._command else None

    @property
    def pid(self) -> int | None:
        """Process id of the running engine (the docker CLI in container mode)."""
        proc = self._proc
        return proc.pid if proc is not None and proc.returncode is None else None

    async def start(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            return
        if self._command is None:
            self._command = resolve_engine_command(self._binary)
        cmd = self._command
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=STREAM_LIMIT,
            )
        except OSError as exc:
            raise _spawn_error(cmd[0], exc) from exc
        self._proc = proc
        self._stderr_tail.clear()
        self._stderr_size = 0
        self._stderr_task = asyncio.create_task(self._drain_stderr(proc))

    async def _drain_stderr(self, proc: asyncio.subprocess.Process) -> None:
        stream = proc.stderr
        if stream is None:
            return
        while True:
            chunk = await stream.read(4096)
            if not chunk:
                return
            self._stderr_tail.append(chunk)
            self._stderr_size += len(chunk)
            while self._stderr_size > STDERR_TAIL_BYTES and len(self._stderr_tail) > 1:
                self._stderr_size -= len(self._stderr_tail.popleft())

    def _stderr_text(self) -> str:
        text = b"".join(self._stderr_tail).decode("utf-8", errors="replace")
        return text[-STDERR_TAIL_BYTES:]

    async def _stop(self, *, kill: bool) -> int | None:
        proc, self._proc = self._proc, None
        if proc is None:
            return None
        if kill and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
        elif proc.stdin is not None and not proc.stdin.is_closing():
            proc.stdin.close()
        try:
            code = await asyncio.wait_for(proc.wait(), CLOSE_GRACE_S)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            code = await proc.wait()
        if self._stderr_task is not None:
            with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                await asyncio.wait_for(self._stderr_task, 1.0)
            self._stderr_task = None
        return code

    async def close(self) -> None:
        """Close stdin (the engine exits on EOF) and wait for the process."""
        async with self._lock:
            await self._stop(kill=False)

    async def call(self, operation: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Send one request and return its ``result`` object; raises ``EngineCallError``."""
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        header = f',"protocol_version":{json.dumps(ENGINE_PROTOCOL)},"operation":{json.dumps(operation)},"input":'
        async with self._lock:
            for attempt in (1, 2):
                await self.start()
                proc = self._proc
                if proc is None or proc.stdin is None or proc.stdout is None:
                    raise EngineCallError(EngineErrorCode.ENGINE_ERROR, "engine process has no stdio pipes")
                request_id = new_id()
                data = ('{"request_id":' + json.dumps(request_id) + header + body + "}\n").encode("utf-8")
                try:
                    proc.stdin.write(data)
                    await proc.stdin.drain()
                    raw = await asyncio.wait_for(proc.stdout.readline(), timeout=self._timeout)
                except TimeoutError:
                    await self._stop(kill=True)
                    raise EngineCallError(
                        EngineErrorCode.BUDGET,
                        f"engine did not answer {operation} within {self._timeout:g} s",
                        {"operation": operation, "timeout_s": self._timeout},
                    ) from None
                except (BrokenPipeError, ConnectionResetError):
                    raw = b""
                except ValueError:
                    await self._stop(kill=True)
                    raise EngineCallError(
                        EngineErrorCode.ENGINE_ERROR,
                        "engine response exceeds the client stream limit",
                        {"operation": operation, "limit_bytes": STREAM_LIMIT},
                    ) from None
                if not raw:
                    exit_code = await self._stop(kill=False)
                    if attempt == 1:
                        self.restarts += 1
                        continue
                    raise EngineCallError(
                        EngineErrorCode.ENGINE_ERROR,
                        "engine process exited unexpectedly",
                        {"operation": operation, "exit_code": exit_code, "stderr_tail": self._stderr_text()},
                    )
                try:
                    resp = EngineResponse.model_validate_json(raw)
                except ValidationError:
                    await self._stop(kill=True)
                    raise EngineCallError(
                        EngineErrorCode.ENGINE_ERROR, "engine returned a malformed response", {"operation": operation}
                    ) from None
                if resp.request_id not in (request_id, ""):
                    await self._stop(kill=True)
                    raise EngineCallError(
                        EngineErrorCode.ENGINE_ERROR,
                        "engine response does not match the request",
                        {"operation": operation},
                    )
                if not resp.ok:
                    err = resp.error
                    if err is None:
                        raise EngineCallError(EngineErrorCode.ENGINE_ERROR, "engine failed without an error body")
                    raise EngineCallError(err.code, err.message, {"operation": operation, **err.details})
                return resp.result or {}
        raise EngineCallError(EngineErrorCode.ENGINE_ERROR, "unreachable")  # pragma: no cover

    # ------------------------------------------------------------------ typed operations

    @staticmethod
    def _dump(model: Any) -> dict[str, Any]:
        out: dict[str, Any] = model.model_dump(mode="json", by_alias=True)
        return out

    async def info(self) -> EngineInfoResult:
        return EngineInfoResult.model_validate(await self.call("engine.info", {}))

    async def validate(self, schema: DatasetSchema, fixture: Fixture) -> GraphValidateResult:
        inp = GraphValidateInput.model_validate({"schema": schema, "fixture": fixture})
        return GraphValidateResult.model_validate(await self.call("graph.validate", self._dump(inp)))

    async def scc(self, schema: DatasetSchema) -> GraphSccResult:
        inp = GraphSccInput.model_validate({"schema": schema})
        return GraphSccResult.model_validate(await self.call("graph.scc", self._dump(inp)))

    async def closure(
        self,
        schema: DatasetSchema,
        fixture: Fixture,
        roots: Sequence[RowRef],
        include_children_via: Sequence[str] = (),
    ) -> GraphClosureResult:
        inp = GraphClosureInput.model_validate(
            {
                "schema": schema,
                "fixture": fixture,
                "roots": list(roots),
                "include_children_via": list(include_children_via),
            }
        )
        return GraphClosureResult.model_validate(await self.call("graph.closure", self._dump(inp)))

    async def reduce_next(self, inp: ReduceNextInput) -> ReduceNextResult:
        return ReduceNextResult.model_validate(await self.call("reduce.next_candidate", self._dump(inp)))

    async def generate(self, inp: CandidateGenerateInput) -> CandidateGenerateResult:
        return CandidateGenerateResult.model_validate(await self.call("candidate.generate", self._dump(inp)))

    async def score(self, inp: CandidateScoreInput) -> CandidateScoreResult:
        return CandidateScoreResult.model_validate(await self.call("candidate.score", self._dump(inp)))
