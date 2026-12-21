# SPDX-License-Identifier: Apache-2.0
"""In-process backend: an embedded control-plane API plus the orchestrator's documented entry points.

* The API (``bugclone_api.create_app``) runs in this process over an ASGI transport, with its own
  temporary BugClone home and SQLite database (never ``~/.bugclone``).
* Jobs are executed by the orchestrator worker started through its documented CLI
  (``python -m bugclone_orchestrator worker --home <home>``) as an argv subprocess.
* Fresh capsule replay and fix verification call the orchestrator's public functions
  ``bugclone_orchestrator.replay_capsule`` and ``bugclone_orchestrator.verify_fix_capsule`` on the
  downloaded capsule.

``bugclone_orchestrator`` is imported lazily; when it (or ``bugclone_api``) is not installed the
backend reports an honest ``BLOCKED`` with remediation instead of pretending to run.
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import inspect
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import anyio
import httpx

from bugclone_bench.backends.base import BenchBlocked
from bugclone_bench.backends.stack import SdkBackend, StackOptions
from bugclone_bench.inputs import CaseInput, ScenarioInput
from bugclone_bench.results import CaseResult, DiscoveryResult, FixObs, ReplayObs
from bugclone_bench.suite import Revision
from bugclone_domain.enums import ApprovalType, FixVerdict, Verdict
from bugclone_sdk import BugCloneClient

ORCHESTRATOR = "bugclone_orchestrator"
API = "bugclone_api"
WORKER_STOP_TIMEOUT_S = 15.0
LOOPBACK = "http://127.0.0.1"


def remove_tree(path: Path) -> None:
    """Delete a directory tree, including read-only files (git object files on Windows)."""

    def make_writable(func: Any, target: str, _exc: BaseException) -> None:
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
            func(target)
        except OSError:
            return

    if path.exists():
        shutil.rmtree(path, onexc=make_writable)


def module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _enum(enum: type[Verdict] | type[FixVerdict], value: object) -> Any:
    if isinstance(value, enum):
        return value
    raw = getattr(value, "value", value)
    try:
        return enum(str(raw))
    except ValueError:
        return None


def outcome_detail(result: Any) -> str:
    """``STATUS`` plus the typed error code and a short message of a replay / fix result (no values)."""
    status = getattr(result, "status", None)
    parts = [str(getattr(status, "value", status) or "")]
    code = getattr(result, "error_code", None)
    if code:
        parts.append(str(getattr(code, "value", code)))
    message = getattr(result, "message", None)
    if message and parts[0] != "COMPLETED":
        parts.append(str(message)[:300])
    return ": ".join(p for p in parts if p)


async def call_public(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Call a public orchestrator function whether it is a coroutine function or blocking."""
    if inspect.iscoroutinefunction(fn):
        return await fn(*args, **kwargs)
    return await anyio.to_thread.run_sync(partial(fn, *args, **kwargs))


class EmbeddedApi:
    """The control-plane API inside this process: ASGI transport from a loopback client address, its
    own BugClone home and SQLite database, bootstrap token from the home's token file."""

    def __init__(
        self,
        home: Path,
        *,
        wrap_transport: Callable[[httpx.AsyncBaseTransport], httpx.AsyncBaseTransport] | None = None,
    ) -> None:
        """``wrap_transport`` lets tests put a transport in front of the ASGI app (e.g. to emulate an
        older server build); production callers leave it unset."""
        self.home = home
        self._wrap = wrap_transport
        self._http: httpx.AsyncClient | None = None
        self._state: Any = None

    async def start(self) -> BugCloneClient:
        if not module_available(API):
            raise BenchBlocked(
                "bugclone_api is not importable in this environment",
                "install the API package (`uv sync --all-packages`), or run against a running stack",
            )
        from bugclone_api.app import create_app
        from bugclone_api.bootstrap import bootstrap
        from bugclone_api.settings import Settings

        await anyio.Path(self.home).mkdir(parents=True, exist_ok=True)
        database = (self.home / "bugclone.db").resolve().as_posix()
        settings = Settings(home=self.home, database_url=f"sqlite+aiosqlite:///{database}")
        info = await bootstrap(settings)
        token = (await anyio.Path(str(info["token_file"])).read_text(encoding="utf-8")).strip()
        app = create_app(settings)
        self._state = app.state.bugclone
        await self._state.ensure_ready()
        transport: httpx.AsyncBaseTransport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50001))
        if self._wrap is not None:
            transport = self._wrap(transport)
        self._http = httpx.AsyncClient(transport=transport, base_url=LOOPBACK, timeout=60.0)
        return BugCloneClient(LOOPBACK, token, home=self.home, http_client=self._http)

    async def stop(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None
        if self._state is not None:
            with contextlib.suppress(Exception):
                await self._state.close()
            self._state = None


class InProcessBackend:
    name = "in-process"
    simulated = False

    def __init__(
        self,
        options: StackOptions | None = None,
        *,
        home: Path | None = None,
        worker_concurrency: int = 1,
        keep_home: bool = False,
    ) -> None:
        self.options = options or StackOptions()
        self._home_arg = home
        self._concurrency = max(1, worker_concurrency)
        self._keep_home = keep_home
        self._home: Path | None = None
        self._owns_home = False
        self._inner: SdkBackend | None = None
        self._api: EmbeddedApi | None = None
        self._worker: subprocess.Popen[bytes] | None = None
        self._worker_log: Any = None

    @staticmethod
    def check_available() -> None:
        if not module_available(ORCHESTRATOR):
            raise BenchBlocked(
                "bugclone_orchestrator is not importable in this environment",
                "install the orchestrator workspace package (`uv sync --all-packages` in a checkout that contains "
                "apps/orchestrator), or run against a running stack without --in-process",
            )
        if not module_available(API):
            raise BenchBlocked(
                "bugclone_api is not importable in this environment",
                "install the API package (`uv sync --all-packages`), or run against a running stack",
            )

    async def open(self) -> None:
        self.check_available()
        if self._home_arg is not None:
            self._home = self._home_arg
        else:
            self._home = Path(tempfile.mkdtemp(prefix="bugclone-bench-home-"))
            self._owns_home = True
        self._api = EmbeddedApi(self._home)
        client = await self._api.start()
        self._start_worker()
        if self.options.work_dir is None:
            self.options.work_dir = self._home / "bench-work"
        self._inner = SdkBackend(client, self.options)
        self._inner.name = self.name
        self._inner.capsule_replayer = self._replay_locally
        self._inner.fix_verifier = self._verify_fix_locally
        await self._inner.open()

    def _start_worker(self) -> None:
        assert self._home is not None
        env = {**os.environ, "BUGCLONE_HOME": str(self._home)}
        log_path = self._home / "logs" / "bench-worker.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        self._worker_log = log_path.open("ab")
        argv = [
            sys.executable,
            "-m",
            ORCHESTRATOR,
            "worker",
            "--home",
            str(self._home),
            "--concurrency",
            str(self._concurrency),
        ]
        self._worker = subprocess.Popen(argv, env=env, stdout=self._worker_log, stderr=subprocess.STDOUT)
        if self._worker.poll() is not None:
            raise BenchBlocked(
                "the orchestrator worker exited immediately",
                f"check {log_path} and `python -m {ORCHESTRATOR} worker --help`",
            )

    @property
    def _home_dir(self) -> Path:
        assert self._home is not None, "the backend is not open"
        return self._home

    @property
    def _build_egress(self) -> bool:
        """Replays rebuild the demo image; they may download its pinned dependencies only when the
        operator opted in to build egress for the benchmark (``--approve --approve-build-egress``)."""
        return self.options.approve and ApprovalType.ENABLE_DEPENDENCY_EGRESS in self.options.approval_types

    async def _replay_locally(self, capsule: Path, item: CaseInput) -> ReplayObs:
        module = importlib.import_module(ORCHESTRATOR)
        fn = getattr(module, "replay_capsule", None)
        if fn is None:
            return ReplayObs(detail="not attempted: bugclone_orchestrator.replay_capsule is missing")
        assert self._inner is not None
        repo = self._inner.demo_repo(item.case.app)
        try:
            bugged = self._checkout(repo.path, repo.commit(Revision.BUGGED), item.case.id)
        except (OSError, subprocess.SubprocessError) as exc:
            return ReplayObs(detail=f"not attempted: bugged revision checkout failed ({exc.__class__.__name__})")
        try:
            result = await call_public(
                fn,
                capsule,
                source=bugged,
                home=self._home,
                work_dir=self._home_dir / "bench-replay",
                allow_dependency_egress=self._build_egress,
            )
        except Exception as exc:  # public entry point of another package: report the class, never values
            return ReplayObs(attempted=True, success=False, detail=f"replay failed: {exc.__class__.__name__}")
        finally:
            remove_tree(bugged)
        verdict = _enum(Verdict, getattr(result, "verdict", None))
        return ReplayObs(
            attempted=True,
            verdict=verdict,
            success=verdict == Verdict.VERIFIED_REPRODUCTION,
            detail=outcome_detail(result),
        )

    async def _verify_fix_locally(self, capsule: Path, item: CaseInput) -> FixObs:
        module = importlib.import_module(ORCHESTRATOR)
        fn = getattr(module, "verify_fix_capsule", None)
        if fn is None:
            return FixObs(detail="not attempted: bugclone_orchestrator.verify_fix_capsule is missing")
        assert self._inner is not None
        repo = self._inner.demo_repo(item.case.app)
        checkouts: list[Path] = []
        try:
            fixed = self._checkout(repo.path, repo.commit(Revision.FIXED), item.case.id)
            checkouts.append(fixed)
            bugged = self._checkout(repo.path, repo.commit(Revision.BUGGED), item.case.id)
            checkouts.append(bugged)
        except (OSError, subprocess.SubprocessError) as exc:
            for path in checkouts:
                remove_tree(path)
            return FixObs(detail=f"not attempted: revision checkout failed ({exc.__class__.__name__})")
        try:
            result = await call_public(
                fn,
                capsule,
                source=fixed,
                baseline_source=bugged,
                home=self._home,
                work_dir=self._home_dir / "bench-fix",
                allow_dependency_egress=self._build_egress,
            )
        except Exception as exc:  # public entry point of another package: report the class, never values
            return FixObs(attempted=True, success=False, detail=f"fix verification failed: {exc.__class__.__name__}")
        finally:
            for path in checkouts:
                remove_tree(path)
        verdict = _enum(FixVerdict, getattr(result, "verdict", None) or getattr(result, "fix_verdict", None))
        expected = item.case.truth.fix_verdict
        return FixObs(
            attempted=True,
            fix_verdict=verdict,
            success=None if expected is None or verdict is None else verdict == expected,
            detail=outcome_detail(result),
        )

    def _checkout(self, repo_path: str, commit: str, case_id: str) -> Path:
        """A throwaway clone of the demo repository checked out at the fixed revision (argv-only git)."""
        assert self._home is not None
        target = Path(tempfile.mkdtemp(prefix=f"fixed-{case_id[:40]}-", dir=self._home))
        subprocess.run(
            ["git", "clone", "--quiet", "--no-checkout", repo_path, str(target)],
            check=True,
            capture_output=True,
            timeout=120,
        )
        subprocess.run(
            ["git", "-C", str(target), "checkout", "--quiet", "--detach", commit],
            check=True,
            capture_output=True,
            timeout=120,
        )
        return target

    async def run_case(self, item: CaseInput) -> CaseResult:
        assert self._inner is not None, "open() first"
        return await self._inner.run_case(item)

    async def run_scenario(self, item: ScenarioInput) -> DiscoveryResult:
        assert self._inner is not None, "open() first"
        return await self._inner.run_scenario(item)

    async def close(self) -> None:
        if self._worker is not None:
            self._worker.terminate()
            try:
                self._worker.wait(timeout=WORKER_STOP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                self._worker.kill()
                self._worker.wait(timeout=WORKER_STOP_TIMEOUT_S)
            self._worker = None
        if self._worker_log is not None:
            self._worker_log.close()
            self._worker_log = None
        if self._inner is not None:
            await self._inner.close()
            self._inner = None
        if self._api is not None:
            await self._api.stop()
            self._api = None
        if self._home is not None and self._owns_home and not self._keep_home:
            remove_tree(self._home)
            self._home = None
