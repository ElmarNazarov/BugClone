#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Installation smoke test (T-30): follow ``docs/getting-started.md`` in a fresh clone.

Usage::

    uv run python scripts/dev/install_smoke.py [--ref HEAD] [--workdir DIR] [--image-tag TAG]
                                               [--app-control-workaround] [--keep] [--out FILE]

1. ``git clone`` this repository into a new short directory (``bci-*`` under ``--workdir`` or the
   temp directory) and check out ``--ref`` (default: the current commit; uncommitted changes are
   not part of the test, on purpose).
2. Read the steps from the clone's ``docs/getting-started.md``: every fenced ``sh`` block preceded
   by ``<!-- install-smoke: NAME -->`` (``install``, ``up``, ``demo``, ``down``), in document order.
3. Run each command of each block in the clone, as written, without a shell (``shlex`` split; no
   pipes or redirections are allowed in marked blocks), with an isolated environment: a new
   ``BUGCLONE_HOME`` and temporary directory inside the work directory, the compose project and
   worker id ``bctest-install-<random>``, and ephemeral loopback ports (empty ``BUGCLONE_*_PORT``) so
   a developer stack on 7460-7462 is not disturbed.
4. Always run the ``down`` block at the end (also after a failure) and check that no container,
   network or volume of the project and no sandbox of its worker is left.

Deviations from the guide are explicit and recorded in the report:

* ``--image-tag TAG`` replaces ``just build-images`` with ``build_images.py --tag TAG`` and points
  the stack at those tags, so the shared ``bugclone/*:dev`` tags of other work on the host are not
  overwritten; the tags are removed afterwards.
* ``--app-control-workaround``: on Windows hosts whose Application Control policy blocks the
  virtual environment's launcher (``os error 4551``), copy the signed base interpreter of
  ``uv python find --system 3.12`` into the clone's ``.venv/Scripts``. Without the flag such a host
  ends BLOCKED with that remediation.

Exit codes: 0 every step passed; 1 a step failed; 2 blocked (git, uv, just or Docker missing, or the
Application Control block without the workaround).
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import build_images
import devlib

ROOT = devlib.repo_root()
GUIDE = Path("docs/getting-started.md")
MARKER = re.compile(r"<!--\s*install-smoke:\s*([a-z-]+)\s*-->")
STEP_TIMEOUT_S = {"install": 3600, "up": 900, "demo": 3600, "down": 600}
REQUIRED_STEPS = ("install", "up", "demo", "down")
TAIL_LINES = 40
#: Images the stack and the demo use, with the variable that selects each one.
IMAGE_VARS = {
    "api": "BUGCLONE_API_IMAGE",
    "worker": "BUGCLONE_WORKER_IMAGE",
    "web": "BUGCLONE_WEB_IMAGE",
    "mcp": "BUGCLONE_MCP_IMAGE",
    "runner": "BUGCLONE_RUNNER_IMAGE",
    "browser-runner": "BUGCLONE_BROWSER_IMAGE",
    "engine": "BUGCLONE_ENGINE_IMAGE",
    "media-tools": "BUGCLONE_MEDIA_IMAGE",
}
APP_CONTROL_FILES = (
    "python.exe",
    "pythonw.exe",
    "python3.dll",
    "python312.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
)
STRIPPED_ENV = ("VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT", "BUGCLONE_TOKEN", "BUGCLONE_API_URL", "PYTHONPATH")


class SmokeError(Exception):
    def __init__(self, message: str, *, blocked: bool = False) -> None:
        super().__init__(message)
        self.blocked = blocked


@dataclass
class StepResult:
    step: str
    command: str
    exit_code: int
    seconds: float
    #: Last lines of the step's output for the demo step (its summary) and for any failed step.
    output_tail: list[str] = field(default_factory=list)


@dataclass
class Report:
    started_at: str
    host: dict[str, Any]
    source_commit: str
    workdir: str
    project: str
    steps: list[StepResult] = field(default_factory=list)
    deviations: list[str] = field(default_factory=list)
    leftovers: dict[str, list[str]] = field(default_factory=dict)
    result: str = "NOT_RUN"
    reason: str = ""
    finished_at: str = ""


def parse_guide(text: str) -> dict[str, list[str]]:
    """``{step: [command, ...]}`` from the marked ``sh`` blocks of the guide, in document order."""
    steps: dict[str, list[str]] = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        match = MARKER.search(lines[i])
        if not match:
            i += 1
            continue
        name = match.group(1)
        j = i + 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        if j >= len(lines) or lines[j].strip() not in ("```sh", "```bash", "```shell"):
            raise SmokeError(f"{GUIDE}: marker {name!r} is not followed by a sh code block")
        commands: list[str] = []
        j += 1
        while j < len(lines) and lines[j].strip() != "```":
            command = lines[j].split(" #", 1)[0].strip()
            if command and not command.startswith("#"):
                if any(token in command for token in ("|", ">", "<", "&&", ";", "$(")):
                    raise SmokeError(f"{GUIDE}: step {name!r} uses shell syntax the smoke test does not run: {command}")
                commands.append(command)
            j += 1
        steps.setdefault(name, []).extend(commands)
        i = j + 1
    missing = [s for s in REQUIRED_STEPS if s not in steps]
    if missing:
        raise SmokeError(f"{GUIDE}: no install-smoke block for {', '.join(missing)}")
    return steps


def _rmtree_onexc(func: Callable[..., object], path: str, _exc: BaseException) -> None:
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    func(path)


def remove_tree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path, onexc=_rmtree_onexc)


def host_facts(docker: str) -> dict[str, Any]:
    facts: dict[str, Any] = {"os": platform.platform(), "machine": platform.machine(), "cpu_count": os.cpu_count()}
    for name, argv in (
        ("git", ["git", "--version"]),
        ("uv", ["uv", "--version"]),
        ("just", ["just", "--version"]),
        ("docker_server", [docker, "version", "--format", "{{.Server.Version}}"]),
        ("compose", [docker, "compose", "version", "--short"]),
    ):
        try:
            facts[name] = devlib.capture(argv, cwd=ROOT, timeout=60).strip()
        except RuntimeError:
            facts[name] = None
    return facts


def venv_python_works(clone: Path) -> tuple[bool, str]:
    candidates = [clone / ".venv" / "Scripts" / "python.exe", clone / ".venv" / "bin" / "python"]
    python = next((c for c in candidates if c.exists()), None)
    if python is None:
        return False, "no .venv interpreter after uv sync"
    try:
        proc = subprocess.run(
            [str(python), "-c", "import sys"], capture_output=True, text=True, timeout=60, check=False
        )
    except OSError as exc:
        return False, f"{exc.__class__.__name__}: {exc}"
    return proc.returncode == 0, (proc.stderr or "").strip()[-300:]


def apply_app_control_workaround(clone: Path) -> str:
    base = devlib.capture(["uv", "python", "find", "--system", "3.12"], cwd=clone, timeout=60).strip()
    source = Path(base).parent
    scripts = clone / ".venv" / "Scripts"
    for name in APP_CONTROL_FILES:
        if (source / name).exists():
            target = scripts / name
            if target.exists():
                target.unlink()
            shutil.copy2(source / name, target)
    return f"replaced the blocked .venv launcher with the signed base interpreter from {source}"


class Smoke:
    def __init__(self, args: argparse.Namespace, docker: str) -> None:
        self.args = args
        self.docker = docker
        parent = Path(args.workdir) if args.workdir else Path(tempfile.gettempdir())
        parent.mkdir(parents=True, exist_ok=True)
        self.work = Path(tempfile.mkdtemp(prefix="bci-", dir=parent))
        self.clone = self.work / "bugclone"
        self.home = self.work / "home"
        self.logs = self.work / "logs"
        self.project = f"bctest-install-{uuid.uuid4().hex[:8]}"
        commit = devlib.capture(["git", "rev-parse", args.ref], cwd=ROOT, timeout=60).strip()
        self.report = Report(
            started_at=datetime.now(UTC).isoformat(timespec="seconds"),
            host=host_facts(docker),
            source_commit=commit,
            workdir=str(self.work),
            project=self.project,
        )
        self.tagged: list[str] = []

    def env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in STRIPPED_ENV}
        tmp = self.work / "tmp"  # the demo keeps its capsule in a temporary directory; keep it in here
        tmp.mkdir(parents=True, exist_ok=True)
        env.update(
            {
                "TMPDIR": str(tmp),
                "TEMP": str(tmp),
                "TMP": str(tmp),
                "BUGCLONE_HOME": str(self.home),
                "BUGCLONE_STACK_PROJECT": self.project,
                "BUGCLONE_WORKER_ID": self.project,
                "BUGCLONE_API_PORT": "",
                "BUGCLONE_WEB_PORT": "",
                "BUGCLONE_MCP_PORT": "",
                "NO_COLOR": "1",
            }
        )
        if self.args.image_tag:
            for name, var in IMAGE_VARS.items():
                env[var] = f"bugclone/{name}:{self.args.image_tag}"
        return env

    def run_command(self, step: str, command: str) -> int:
        argv = shlex.split(command)
        if step == "install" and argv[:2] == ["just", "build-images"] and self.args.image_tag:
            argv = ["uv", "run", "python", "scripts/dev/build_images.py", "--tag", self.args.image_tag]
            self.report.deviations.append(
                f"`{command}` ran as `{' '.join(argv)}` so the shared bugclone/*:dev tags stay untouched"
            )
        executable = shutil.which(argv[0])
        if executable is None:
            raise SmokeError(f"{argv[0]} is not installed (needed by `{command}`)", blocked=True)
        self.logs.mkdir(parents=True, exist_ok=True)
        log = self.logs / f"{len(self.report.steps):02d}-{step}.log"
        started = time.monotonic()
        print(f"[{step}] $ {command}", flush=True)
        with log.open("w", encoding="utf-8", errors="replace") as fh:
            try:
                proc = subprocess.run(
                    [executable, *argv[1:]],
                    cwd=self.clone,
                    env=self.env(),
                    stdout=fh,
                    stderr=subprocess.STDOUT,
                    timeout=STEP_TIMEOUT_S.get(step, 1800),
                    check=False,
                )
                code = proc.returncode
            except subprocess.TimeoutExpired:
                code = 124
        seconds = round(time.monotonic() - started, 1)
        tail: list[str] = []
        if code != 0 or step == "demo":
            tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-TAIL_LINES:]
        self.report.steps.append(StepResult(step, command, code, seconds, tail))
        print(f"[{step}] exit {code} after {seconds} s (log {log})", flush=True)
        if code != 0:
            print("\n".join(f"    {line}" for line in tail), flush=True)
        return code

    def leftovers(self) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for kind, base in (
            ("containers", ["ps", "-aq"]),
            ("networks", ["network", "ls", "-q"]),
            ("volumes", ["volume", "ls", "-q"]),
        ):
            ids: set[str] = set()
            for label in (f"com.docker.compose.project={self.project}", f"org.bugclone.executor_id={self.project}"):
                out = devlib.capture([self.docker, *base, "--filter", f"label={label}"], cwd=ROOT, timeout=60)
                ids.update(out.split())
            found[kind] = sorted(ids)
        return found

    def execute(self) -> int:
        clone_started = time.monotonic()
        devlib.capture(["git", "clone", "--quiet", "--no-hardlinks", str(ROOT), str(self.clone)], cwd=ROOT, timeout=900)
        devlib.capture(
            ["git", "-C", str(self.clone), "checkout", "--quiet", "--detach", self.report.source_commit],
            cwd=ROOT,
            timeout=300,
        )
        self.report.steps.append(
            StepResult(
                "clone",
                f"git clone + checkout {self.report.source_commit[:12]}",
                0,
                round(time.monotonic() - clone_started, 1),
            )
        )
        steps = parse_guide((self.clone / GUIDE).read_text(encoding="utf-8"))
        failed: str | None = None
        try:
            for step in ("install", "up", "demo"):
                for command in steps[step]:
                    code = self.run_command(step, command)
                    if step == "install" and command.startswith("uv sync"):
                        self.check_interpreter()
                    if code != 0:
                        failed = f"`{command}` exited with {code}"
                        return devlib.EXIT_FAILED
            return devlib.EXIT_OK
        finally:
            for command in steps["down"]:
                if self.run_command("down", command) != 0 and failed is None:
                    failed = f"`{command}` failed"
            self.report.leftovers = self.leftovers()
            if any(self.report.leftovers.values()) and failed is None:
                failed = f"resources left behind: {self.report.leftovers}"
            if failed:
                self.report.reason = failed

    def check_interpreter(self) -> None:
        ok, detail = venv_python_works(self.clone)
        if ok:
            return
        if "4551" not in detail and "Application Control" not in detail:
            raise SmokeError(f"the clone's virtual environment does not start: {detail}")
        if not self.args.app_control_workaround:
            raise SmokeError(
                "Windows Application Control blocks the virtual environment's launcher (os error 4551); rerun with "
                "--app-control-workaround or ask the administrator to allow uv's trampoline",
                blocked=True,
            )
        self.report.deviations.append(apply_app_control_workaround(self.clone))
        ok, detail = venv_python_works(self.clone)
        if not ok:
            raise SmokeError(f"the Application Control workaround did not help: {detail}", blocked=True)

    def cleanup(self) -> None:
        if self.args.image_tag:
            for spec in build_images.IMAGES:  # only the tags this run built; :dev and other tags stay
                ref = f"{spec.repository}:{self.args.image_tag}"
                subprocess.run([self.docker, "image", "rm", ref], capture_output=True, timeout=120, check=False)
        if not self.args.keep:
            remove_tree(self.work)


def main(argv: list[str] | None = None) -> int:
    devlib.configure_stdout()
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--ref", default="HEAD", help="commit to install (default: the current commit)")
    parser.add_argument("--workdir", help="parent of the short work directory (default: the temp directory)")
    parser.add_argument("--image-tag", help="build and use bugclone/*:<tag> instead of overwriting :dev")
    parser.add_argument("--app-control-workaround", action="store_true")
    parser.add_argument("--keep", action="store_true", help="keep the clone, home and logs")
    parser.add_argument("--out", type=Path, help="write the JSON report here")
    args = parser.parse_args(argv)
    if args.image_tag and (
        args.image_tag == "latest" or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", args.image_tag)
    ):
        parser.error("--image-tag must be a valid tag other than latest")
    docker = devlib.find_tool("docker")
    if docker is None or shutil.which("git") is None:
        print("BLOCKED: docker and git are required", file=sys.stderr)
        return devlib.EXIT_BLOCKED
    smoke = Smoke(args, docker)
    try:
        code = smoke.execute()
    except SmokeError as exc:
        code = devlib.EXIT_BLOCKED if exc.blocked else devlib.EXIT_FAILED
        smoke.report.reason = str(exc)
    except RuntimeError as exc:
        code = devlib.EXIT_FAILED
        smoke.report.reason = str(exc)[:2000]
    finally:
        smoke.cleanup()
    smoke.report.result = {devlib.EXIT_OK: "PASS", devlib.EXIT_BLOCKED: "BLOCKED"}.get(code, "FAIL")
    smoke.report.finished_at = datetime.now(UTC).isoformat(timespec="seconds")
    text = json.dumps(asdict(smoke.report), indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
