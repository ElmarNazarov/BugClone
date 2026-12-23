# SPDX-License-Identifier: Apache-2.0
"""``bugclone doctor``: host capability diagnostics (Master spec §10.2, §19.4, NFR-01).

Every check returns an honest level, ``supported``, ``experimental``, ``unsupported`` or
``blocked``, plus remediation. No secrets are read or printed: the token is reported only as
present or absent.

CPU threads and memory are compared with the NFR-01 profiles: the reference profile (Linux, 8 CPU threads,
32 GiB RAM, 100 GB free disk) on which the performance targets are measured, and the small profile
(4 threads, 16 GiB) that is the minimum for the demo. The same comparison is made for the CPUs and memory
the Docker engine reports (``docker info``; on Windows and macOS that is the Docker Desktop VM), and free disk
space is compared with the reference 100 GB. Below the small profile the check warns (``experimental``); it
never blocks, because a host can still run smaller cases.
"""

from __future__ import annotations

import ctypes
import os
import platform
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import anyio

from bugclone_cli import runtime
from bugclone_domain.enums import SupportLevel
from bugclone_sdk import NO_RETRY, BugCloneClient
from bugclone_sdk.errors import BugCloneAPIError

MIN_FREE_BYTES = 5 * 1024**3
WARN_FREE_BYTES = 20 * 1024**3
DEFAULT_PORTS = {"api": 7460, "web": 7461, "mcp": 7462}

#: NFR-01 reference profile (performance targets are measured on it) and the small demo minimum.
REFERENCE_CPU_THREADS = 8
REFERENCE_MEMORY_BYTES = 32 * 1024**3
REFERENCE_FREE_DISK_BYTES = 100 * 10**9
SMALL_CPU_THREADS = 4
SMALL_MEMORY_BYTES = 16 * 1024**3
REFERENCE_PROFILE: dict[str, object] = {
    "os": "Linux",
    "cpu_threads": REFERENCE_CPU_THREADS,
    "memory_bytes": REFERENCE_MEMORY_BYTES,
    "free_disk_bytes": REFERENCE_FREE_DISK_BYTES,
}
SMALL_PROFILE: dict[str, object] = {"cpu_threads": SMALL_CPU_THREADS, "memory_bytes": SMALL_MEMORY_BYTES}
REFERENCE_TEXT = "NFR-01 reference profile: Linux 8 CPU threads, 32 GiB RAM, 100 GB free disk"
SMALL_TEXT = "small profile (demo minimum): 4 CPU threads, 16 GiB RAM"

Runner = Callable[[list[str], float], subprocess.CompletedProcess[str]]


@dataclass
class Check:
    component: str
    level: SupportLevel
    detail: str
    required: bool = False
    remediation: str | None = None
    facts: dict[str, object] = field(default_factory=dict)

    @property
    def failed(self) -> bool:
        return self.required and self.level in (SupportLevel.UNSUPPORTED, SupportLevel.BLOCKED)

    def as_dict(self) -> dict[str, object]:
        return {
            "component": self.component,
            "level": self.level.value,
            "detail": self.detail,
            "required": self.required,
            "remediation": self.remediation,
            "facts": self.facts,
        }


def _default_runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return runtime.run_tool(argv, timeout=timeout)


def _probe(runner: Runner, argv: list[str], timeout: float = 20.0) -> tuple[int, str]:
    try:
        result = runner(argv, timeout)
    except FileNotFoundError:
        return 127, "not found"
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    except OSError as exc:
        return 126, type(exc).__name__
    output = (result.stdout or "").strip() or (result.stderr or "").strip()
    return result.returncode, output.splitlines()[0][:200] if output else ""


def check_python() -> Check:
    version = platform.python_version()
    ok = sys.version_info >= (3, 12)
    return Check(
        "python",
        SupportLevel.SUPPORTED if ok else SupportLevel.UNSUPPORTED,
        f"Python {version} ({platform.system()} {platform.machine()})",
        required=True,
        remediation=None if ok else "install Python 3.12 or newer",
    )


def cpu_threads() -> int | None:
    """CPU threads this process may use (affinity-aware where the OS reports it)."""
    affinity = getattr(os, "sched_getaffinity", None)
    if affinity is not None:
        try:
            return len(affinity(0)) or None
        except OSError:
            pass
    return os.cpu_count()


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def memory_bytes() -> int | None:
    """Physical memory of the host in bytes, or ``None`` when the OS does not report it."""
    if sys.platform == "win32":
        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        try:
            ok = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        except (AttributeError, OSError):
            return None
        return int(status.ullTotalPhys) if ok else None
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
    except (AttributeError, ValueError, OSError):
        return None
    return pages * page_size if pages > 0 and page_size > 0 else None


def _gib(value: int) -> str:
    return f"{value / 1024**3:.1f} GiB"


def _profile_check(component: str, value: int | None, *, unit: str, subject: str) -> Check:
    """Compare one size (CPU threads or memory bytes) with the NFR-01 small and reference profiles."""
    threads = unit == "threads"
    small, reference = (
        (SMALL_CPU_THREADS, REFERENCE_CPU_THREADS) if threads else (SMALL_MEMORY_BYTES, REFERENCE_MEMORY_BYTES)
    )
    shown = "unknown" if value is None else (f"{value} CPU threads" if threads else _gib(value))
    key = component.replace("-", "_") + ("_threads" if threads else "_bytes")
    facts: dict[str, object] = {"reference_profile": REFERENCE_PROFILE, "small_profile": SMALL_PROFILE, key: value}
    if value is None:
        return Check(
            component,
            SupportLevel.EXPERIMENTAL,
            f"{subject} size could not be determined; {REFERENCE_TEXT}",
            remediation=f"make sure the host meets the {SMALL_TEXT}",
            facts=facts,
        )
    if value < small:
        return Check(
            component,
            SupportLevel.EXPERIMENTAL,
            f"{subject} {shown}: below the {SMALL_TEXT}",
            remediation=f"use a host with at least the small profile; {REFERENCE_TEXT}",
            facts=facts,
        )
    if value < reference:
        return Check(
            component,
            SupportLevel.SUPPORTED,
            f"{subject} {shown}: meets the small profile, below the {REFERENCE_TEXT}",
            facts=facts,
        )
    return Check(component, SupportLevel.SUPPORTED, f"{subject} {shown}: meets the {REFERENCE_TEXT}", facts=facts)


def check_host_resources(threads: int | None = None, memory: int | None = None) -> list[Check]:
    """CPU threads and memory against the NFR-01 reference and small profiles (warn below the small one)."""
    threads = cpu_threads() if threads is None else threads
    memory = memory_bytes() if memory is None else memory
    return [
        _profile_check("cpu", threads, unit="threads", subject="host"),
        _profile_check("memory", memory, unit="bytes", subject="host"),
    ]


def _int_or_none(text: str) -> int | None:
    try:
        value = int(text)
    except ValueError:
        return None
    return value if value > 0 else None


def check_docker_resources(runner: Runner, docker_ok: bool) -> list[Check]:
    """CPU threads and memory the Docker engine (the Docker Desktop VM on Windows/macOS) can give containers."""
    docker = shutil.which("docker")
    if not docker_ok or docker is None:
        return []
    code, out = _probe(runner, [docker, "info", "--format", "{{.NCPU}} {{.MemTotal}}"])
    parts = out.split() if code == 0 else []
    threads, memory = (_int_or_none(parts[0]), _int_or_none(parts[1])) if len(parts) == 2 else (None, None)
    checks = [
        _profile_check("docker-cpu", threads, unit="threads", subject="Docker engine"),
        _profile_check("docker-memory", memory, unit="bytes", subject="Docker engine"),
    ]
    for check in checks:
        if check.level != SupportLevel.SUPPORTED:
            check.remediation = (
                f"{check.remediation}; on Windows and macOS raise the Docker Desktop VM limits (Settings > Resources)"
            )
    return checks


def check_packages() -> list[Check]:
    packages = [
        ("bugclone_api", "API server (bugclone up)", "uv sync --all-packages"),
        ("bugclone_orchestrator", "run worker and local capsule replay", "install bugclone-orchestrator"),
        ("bugclone_mcp", "MCP server (bugclone mcp serve)", "install bugclone-mcp"),
        ("bugclone_capsule", "capsule inspect/verify/extract", "install bugclone-capsule"),
    ]
    out = []
    for module, purpose, fix in packages:
        present = runtime.module_available(module)
        out.append(
            Check(
                f"package:{module}",
                SupportLevel.SUPPORTED if present else SupportLevel.UNSUPPORTED,
                f"{purpose}: {'installed' if present else 'not installed'}",
                remediation=None if present else fix,
            )
        )
    return out


def check_docker(runner: Runner) -> list[Check]:
    docker = shutil.which("docker")
    if docker is None:
        return [
            Check(
                "docker",
                SupportLevel.UNSUPPORTED,
                "docker CLI not found",
                required=True,
                remediation="install Docker Engine or Docker Desktop (sandboxed runs need it)",
            ),
            Check("compose", SupportLevel.UNSUPPORTED, "docker compose v2 unavailable", remediation="install Docker"),
        ]
    code, answer = _probe(runner, [docker, "version", "--format", "{{.Server.Version}} {{.Server.Os}}"])
    server, _, server_os = answer.partition(" ")
    if code == 0 and server and server_os.strip() not in ("", "linux"):
        # Sandboxes, the runner and the browser images are Linux containers; a Windows-containers engine
        # (Docker Desktop in Windows mode, the GitHub windows-latest engine) cannot run them.
        engine = Check(
            "docker",
            SupportLevel.BLOCKED,
            f"Docker Engine {server} runs {server_os.strip()} containers; BugClone sandboxes need Linux containers",
            required=True,
            remediation="switch Docker Desktop to Linux containers (WSL 2 backend) or use a Linux Docker engine",
            facts={"server_os": server_os.strip()},
        )
    elif code == 0 and server:
        facts: dict[str, object] = {"server_os": server_os.strip()} if server_os.strip() else {}
        engine = Check("docker", SupportLevel.SUPPORTED, f"Docker Engine {server}", required=True, facts=facts)
    else:
        engine = Check(
            "docker",
            SupportLevel.BLOCKED,
            "docker CLI present but the engine is not reachable",
            required=True,
            remediation="start Docker Desktop / the docker daemon and check permissions on its socket",
        )
    code, compose = _probe(runner, [docker, "compose", "version", "--short"])
    if code == 0 and compose:
        compose_check = Check("compose", SupportLevel.SUPPORTED, f"Docker Compose {compose}")
    else:
        compose_check = Check(
            "compose",
            SupportLevel.UNSUPPORTED,
            "docker compose v2 plugin not available",
            remediation="install the Compose v2 plugin (`docker compose`)",
        )
    return [engine, compose_check]


def check_images(runner: Runner, docker_ok: bool) -> list[Check]:
    images = {
        "runner-image": os.environ.get("BUGCLONE_RUNNER_IMAGE", "bugclone/runner:dev"),
        "browser-image": os.environ.get("BUGCLONE_BROWSER_IMAGE", "bugclone/browser-runner:dev"),
    }
    docker = shutil.which("docker")
    out = []
    for component, image in images.items():
        if not docker_ok or docker is None:
            out.append(Check(component, SupportLevel.BLOCKED, f"{image}: docker engine unavailable"))
            continue
        code, _ = _probe(runner, [docker, "image", "inspect", "--format", "{{.Id}}", image])
        if code == 0:
            out.append(Check(component, SupportLevel.SUPPORTED, f"{image} present", facts={"image": image}))
        else:
            out.append(
                Check(
                    component,
                    SupportLevel.UNSUPPORTED,
                    f"{image} not built or pulled",
                    remediation="build the runner images (see infrastructure/) before running sandboxes",
                    facts={"image": image},
                )
            )
    return out


def find_engine_binary(start: Path | None = None) -> Path | None:
    explicit = os.environ.get("BUGCLONE_ENGINE_BIN")
    if explicit:
        path = Path(explicit)
        return path if path.is_file() else None
    name = "bugclone-engine.exe" if os.name == "nt" else "bugclone-engine"
    here = (start or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        candidate = folder / "target" / "release" / name
        if candidate.is_file():
            return candidate
    found = shutil.which("bugclone-engine")
    return Path(found) if found else None


def check_engine(runner: Runner) -> Check:
    binary = find_engine_binary()
    if binary is None:
        return Check(
            "engine",
            SupportLevel.UNSUPPORTED,
            "bugclone-engine binary not found (BUGCLONE_ENGINE_BIN, target/release, PATH)",
            remediation="build it with `cargo build --release -p bugclone-engine` or set BUGCLONE_ENGINE_BIN",
        )
    code, version = _probe(runner, [str(binary), "--version"])
    if code != 0:
        return Check(
            "engine",
            SupportLevel.BLOCKED,
            f"{binary.name} found but `--version` failed",
            remediation="rebuild the engine; on Windows check Application Control policy for unsigned binaries",
            facts={"path": str(binary)},
        )
    return Check("engine", SupportLevel.SUPPORTED, version or "bugclone-engine", facts={"path": str(binary)})


def check_node(runner: Runner) -> Check:
    node = shutil.which("node")
    if node is None:
        return Check(
            "node",
            SupportLevel.UNSUPPORTED,
            "Node.js not found (web UI and TypeScript SDK development only; browsers run in the runner image)",
            remediation="install Node.js 22+ if you develop the web UI",
        )
    code, version = _probe(runner, [node, "--version"])
    return Check("node", SupportLevel.SUPPORTED if code == 0 else SupportLevel.BLOCKED, f"Node.js {version}")


def check_disk(home: Path) -> Check:
    probe = home
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
    except OSError as exc:
        return Check("disk", SupportLevel.BLOCKED, f"cannot stat {probe}: {type(exc).__name__}", required=True)
    free_gib = usage.free / 1024**3
    facts: dict[str, object] = {
        "free_bytes": usage.free,
        "path": str(probe),
        "reference_free_disk_bytes": REFERENCE_FREE_DISK_BYTES,
    }
    relation = "meets" if usage.free >= REFERENCE_FREE_DISK_BYTES else "below"
    detail = f"{free_gib:.1f} GiB free; {relation} the NFR-01 reference profile (100 GB free disk)"
    if usage.free < MIN_FREE_BYTES:
        return Check(
            "disk",
            SupportLevel.BLOCKED,
            detail,
            required=True,
            remediation="free at least 5 GiB (images, sandboxes and the artifact store need space); try `bugclone gc`",
            facts=facts,
        )
    level = SupportLevel.SUPPORTED if usage.free >= WARN_FREE_BYTES else SupportLevel.EXPERIMENTAL
    remediation = (
        None if relation == "meets" else "free disk space with `bugclone gc` or move BUGCLONE_HOME to a larger disk"
    )
    return Check("disk", level, detail, required=True, remediation=remediation, facts=facts)


def check_home(home: Path) -> Check:
    token = home / "token"
    facts: dict[str, object] = {"home": str(home), "token_file_present": token.is_file()}
    if home.exists() and not os.access(home, os.W_OK):
        return Check("home", SupportLevel.BLOCKED, f"{home} is not writable", required=True, facts=facts)
    if not home.exists():
        return Check(
            "home",
            SupportLevel.EXPERIMENTAL,
            f"{home} does not exist yet",
            remediation="run `bugclone init`",
            facts=facts,
        )
    detail = "token file present" if token.is_file() else "no token file"
    return Check(
        "home",
        SupportLevel.SUPPORTED,
        f"{home} writable; {detail}",
        remediation=None if token.is_file() else "run `bugclone init` to create the bootstrap token",
        facts=facts,
    )


def check_ports(api_ready: bool) -> list[Check]:
    out = []
    for name, port in DEFAULT_PORTS.items():
        busy = runtime.port_in_use("127.0.0.1", port)
        if not busy:
            out.append(Check(f"port:{port}", SupportLevel.SUPPORTED, f"{name} port free", facts={"port": port}))
        elif name == "api" and api_ready:
            out.append(Check(f"port:{port}", SupportLevel.SUPPORTED, "BugClone API listening", facts={"port": port}))
        else:
            out.append(
                Check(
                    f"port:{port}",
                    SupportLevel.EXPERIMENTAL,
                    f"{name} port in use",
                    remediation=f"free port {port} or configure another port for the {name} service",
                    facts={"port": port},
                )
            )
    return out


def check_api(api_url: str | None, token: str | None, home: Path) -> Check:
    async def probe() -> tuple[bool, str]:
        async with BugCloneClient(api_url, token, home=home, retry=NO_RETRY, timeout=3.0) as client:
            ready = await client.readyz()
            down = sorted(k for k, ok in ready.dependencies.items() if not ok)
            return ready.ready, ", ".join(down)

    try:
        ready, down = anyio.run(probe)
    except BugCloneAPIError as exc:
        return Check(
            "api",
            SupportLevel.UNSUPPORTED,
            f"API not reachable ({exc.raw_code or exc.status_code or 'connection failed'})",
            remediation="start it with `bugclone up`",
        )
    except Exception as exc:  # configuration problems (bad URL, refused plain HTTP)
        return Check("api", SupportLevel.BLOCKED, f"API check failed: {type(exc).__name__}")
    if ready:
        return Check("api", SupportLevel.SUPPORTED, "API ready")
    return Check(
        "api",
        SupportLevel.BLOCKED,
        f"API not ready; unavailable: {down or 'unknown'}",
        remediation="see `bugclone status` and the API log in {BUGCLONE_HOME}/logs",
    )


def run_doctor(home: Path, api_url: str | None, token: str | None, *, runner: Runner | None = None) -> list[Check]:
    run = runner or _default_runner
    checks = [check_python(), check_home(home), check_disk(home), *check_host_resources()]
    docker_checks = check_docker(run)
    checks += docker_checks
    docker_ok = docker_checks[0].level == SupportLevel.SUPPORTED
    checks += check_docker_resources(run, docker_ok)
    checks += check_images(run, docker_ok)
    checks.append(check_engine(run))
    checks.append(check_node(run))
    checks += check_packages()
    api = check_api(api_url, token, home)
    checks.append(api)
    checks += check_ports(api.level == SupportLevel.SUPPORTED)
    return checks
