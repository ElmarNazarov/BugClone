# SPDX-License-Identifier: Apache-2.0
"""Shared pieces of the NFR measurement benchmarks: host facts, the report model, writers and helpers.

Every NFR report states what ran, on which host and with which tool versions, the raw samples'
summary statistics and a verdict computed from the measured numbers only. A measurement that
cannot run here is ``BLOCKED`` with a remediation; nothing is estimated or simulated.
"""

from __future__ import annotations

import json
import os
import platform
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from bugclone_bench.hostinfo import docker_server_version, git_commit, memory_bytes
from bugclone_bench.metrics import percentile
from bugclone_bench.paths import repo_root
from bugclone_bench.version import BENCH_VERSION
from bugclone_domain.version import TOOL_VERSION

NFR_REPORT_SCHEMA = "bugclone.nfr-report.v1"
Verdict = Literal["PASS", "FAIL", "PARTIAL", "BLOCKED"]
DOCKER_LABEL = "org.bugclone.test=nfr-bench"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HostFacts(_Model):
    """The machine the numbers were measured on (no host or user names)."""

    os: str
    platform: str
    machine: str
    cpu_model: str | None = None
    logical_cpus: int | None = None
    memory_bytes: int | None = None
    python: str
    docker_server: str | None = None
    git_commit: str | None = None
    git_dirty: bool | None = None
    tool_version: str = TOOL_VERSION
    bench_version: str = BENCH_VERSION


class LatencyStats(_Model):
    """Summary of latency samples in milliseconds (linear-interpolated percentiles)."""

    count: int
    errors: int = 0
    min_ms: float | None = None
    p50_ms: float | None = None
    p95_ms: float | None = None
    p99_ms: float | None = None
    max_ms: float | None = None
    mean_ms: float | None = None


class NfrReport(_Model):
    schema_version: Literal["bugclone.nfr-report.v1"] = "bugclone.nfr-report.v1"
    requirement: str = Field(description="Master requirement ID, e.g. NFR-02")
    title: str
    run_label: str
    started_at: datetime
    finished_at: datetime
    executed_by: str = Field(
        default="automated agent (bugclone_bench nfr); not a maintainer review",
        description="Who/what produced the measurement",
    )
    command: str = Field(description="Command line that reproduces the measurement")
    host: HostFacts
    method: list[str] = Field(default_factory=list)
    parameters: dict[str, Any] = Field(default_factory=dict)
    results: dict[str, Any] = Field(default_factory=dict)
    verdict: Verdict
    verdict_reason: str
    notes: list[str] = Field(default_factory=list)


def cpu_model() -> str | None:
    if sys.platform == "win32":
        try:
            import winreg

            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
            return str(value).strip() or None
        except OSError:
            return platform.processor() or None
    if sys.platform.startswith("linux"):
        try:
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip() or None
        except OSError:
            return None
    return platform.processor() or None


def _git_dirty(repo: Path) -> bool | None:
    if shutil.which("git") is None:
        return None
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=repo,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return None if proc.returncode != 0 else bool(proc.stdout.strip())


def host_facts(*, probe_docker: bool = True) -> HostFacts:
    try:
        root: Path | None = repo_root()
    except Exception:  # an installed package outside a checkout: no commit to report
        root = None
    return HostFacts(
        os=f"{platform.system()} {platform.release()} (build {platform.version()})",
        platform=platform.platform(terse=True),
        machine=platform.machine(),
        cpu_model=cpu_model(),
        logical_cpus=os.cpu_count(),
        memory_bytes=memory_bytes(),
        python=platform.python_version(),
        docker_server=docker_server_version() if probe_docker else None,
        git_commit=git_commit(root),
        git_dirty=_git_dirty(root) if root is not None else None,
    )


def latency_stats(samples_ms: Iterable[float], *, errors: int = 0) -> LatencyStats:
    data = sorted(float(v) for v in samples_ms)
    if not data:
        return LatencyStats(count=0, errors=errors)

    def r(x: float) -> float:
        return round(x, 3)

    return LatencyStats(
        count=len(data),
        errors=errors,
        min_ms=r(data[0]),
        p50_ms=r(percentile(data, 0.50)),
        p95_ms=r(percentile(data, 0.95)),
        p99_ms=r(percentile(data, 0.99)),
        max_ms=r(data[-1]),
        mean_ms=r(sum(data) / len(data)),
    )


def free_port() -> int:
    """An ephemeral loopback port (never the product ports 7460-7462)."""
    for _ in range(20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = int(sock.getsockname()[1])
        if port not in (7460, 7461, 7462):
            return port
    raise OSError("no free ephemeral port")


def short_temp_dir(prefix: str) -> Path:
    """A short temporary directory (deep paths overflow Windows MAX_PATH in the API's artifact store)."""
    base = Path(tempfile.gettempdir())
    if sys.platform == "win32" and len(str(base)) > 40:
        drive = Path(os.environ.get("SystemDrive", "C:") + "\\")
        candidate = drive / "bctmp"
        try:
            candidate.mkdir(exist_ok=True)
            base = candidate
        except OSError:
            pass
    return Path(tempfile.mkdtemp(prefix=prefix, dir=base))


def docker_available() -> str | None:
    """``None`` when the Docker daemon answers, else the reason."""
    if shutil.which("docker") is None:
        return "docker CLI not found"
    try:
        proc = subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"docker unavailable ({exc.__class__.__name__})"
    return None if proc.returncode == 0 else "docker daemon not reachable"


def docker(*args: str, timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
    """``docker`` with UTF-8 output (``docker build`` progress is UTF-8 whatever the console code page)."""
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def image_present(image: str) -> bool:
    return docker("image", "inspect", image, "--format", "{{.Id}}", timeout=30).returncode == 0


def random_name(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(4)}"


def write_nfr_report(report: NfrReport, out_dir: Path, markdown: str, *, stem: str | None = None) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    name = stem or report.run_label
    json_path = out_dir / f"{name}.json"
    md_path = out_dir / f"{name}.md"
    json_path.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    md_path.write_text(markdown if markdown.endswith("\n") else markdown + "\n", encoding="utf-8", newline="\n")
    return json_path, md_path


def host_markdown(host: HostFacts) -> list[str]:
    memory = f"{host.memory_bytes / 1024**3:.1f} GiB" if host.memory_bytes else "unknown"
    lines = [
        "| Host fact | Value |",
        "|---|---|",
        f"| OS | {host.os} |",
        f"| Platform | {host.platform} ({host.machine}) |",
        f"| CPU | {host.cpu_model or 'unknown'}, {host.logical_cpus or '?'} logical CPUs |",
        f"| Memory | {memory} |",
        f"| Python | {host.python} |",
        f"| Docker server | {host.docker_server or 'not probed / unavailable'} |",
        f"| Git commit | `{host.git_commit or 'unknown'}`{' (dirty tree)' if host.git_dirty else ''} |",
        f"| BugClone / bench | {host.tool_version} / {host.bench_version} |",
    ]
    return lines


def header_markdown(report: NfrReport) -> list[str]:
    return [
        f"# {report.requirement}: {report.title}",
        "",
        f"* Run label: `{report.run_label}`",
        f"* Started: {report.started_at.isoformat()}; finished: {report.finished_at.isoformat()}",
        f"* Executed by: {report.executed_by}",
        f"* Command: `{report.command}`",
        f"* **Verdict: {report.verdict}** ({report.verdict_reason})",
        "",
        "## Host",
        "",
        *host_markdown(report.host),
        "",
        "## Method",
        "",
        *[f"* {m}" for m in report.method],
        "",
    ]


def notes_markdown(notes: Sequence[str]) -> list[str]:
    if not notes:
        return []
    return ["## Notes and limitations", "", *[f"* {n}" for n in notes], ""]


def now() -> datetime:
    return datetime.now(UTC)


def dumps(value: Any) -> str:
    return json.dumps(value, indent=2, sort_keys=True)
