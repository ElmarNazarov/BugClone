# SPDX-License-Identifier: Apache-2.0
"""Optional media tools (ffmpeg, ffprobe, tesseract): native, container or honest ``BLOCKED``.

Resolution order for each tool (guide INTERFACES 4):

1. ``BUGCLONE_<TOOL>_BIN`` override or the tool on ``PATH`` -> **native** mode (the binary must answer
   its version probe; a binary that cannot run, e.g. one blocked by Windows Application Control, is
   treated as absent);
2. otherwise, when ``BUGCLONE_MEDIA_IMAGE`` names a pinned image (for example
   ``bugclone/media-tools:dev`` built from ``infrastructure/docker/media-tools.Dockerfile``) that is
   present locally and the ``docker`` CLI works -> **container** mode;
3. otherwise the tool is unavailable and callers return a typed ``BLOCKED`` result with remediation.

``BUGCLONE_MEDIA_TOOLS=native|container|auto`` (default ``auto``) restricts the modes that are tried.

Container mode starts one short-lived container per call with ``--network none --read-only
--cap-drop ALL --security-opt no-new-privileges:true``, memory/CPU/PID limits, a small ``noexec``
tmpfs, the single input file copied into a private staging directory mounted read-only at ``/in`` and
a fresh output directory mounted at ``/out``. The entrypoint is always the tool itself (never a shell)
and the argv is a list. On a timeout the container is removed (``docker rm -f``). Nothing is faked:
a missing tool or image stays ``BLOCKED``.
"""

from __future__ import annotations

import csv
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal

from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.platform import CapabilityReport

ToolMode = Literal["native", "container"]

TOOLS: tuple[str, ...] = ("ffmpeg", "ffprobe", "tesseract")
TOOL_ENV = {"ffmpeg": "BUGCLONE_FFMPEG_BIN", "ffprobe": "BUGCLONE_FFPROBE_BIN", "tesseract": "BUGCLONE_TESSERACT_BIN"}
ENV_MEDIA_IMAGE = "BUGCLONE_MEDIA_IMAGE"
ENV_MEDIA_MODE = "BUGCLONE_MEDIA_TOOLS"
ENV_CONTAINER_PREFIX = "BUGCLONE_MEDIA_CONTAINER_PREFIX"
DEFAULT_CONTAINER_PREFIX = "bc-media"
#: Tag built by ``python -m bugclone_media image-build`` (never used unless ``BUGCLONE_MEDIA_IMAGE`` is set).
MEDIA_IMAGE_TAG = "bugclone/media-tools:dev"
MEDIA_DOCKERFILE = "infrastructure/docker/media-tools.Dockerfile"
IMAGE_BUILD_HINT = (
    f"docker build -f {MEDIA_DOCKERFILE} -t {MEDIA_IMAGE_TAG} . (or `uv run python -m bugclone_media image-build`), "
    f"then set {ENV_MEDIA_IMAGE}={MEDIA_IMAGE_TAG}"
)

REMEDIATION = {
    "ffmpeg": (
        "Install FFmpeg >= 5.1 (Windows: `winget install Gyan.FFmpeg`; Debian/Ubuntu: `apt-get install ffmpeg`; "
        "macOS: `brew install ffmpeg`) or set BUGCLONE_FFMPEG_BIN, or run it in the media tools container: "
        f"{IMAGE_BUILD_HINT}. Until then video keyframe extraction is BLOCKED."
    ),
    "ffprobe": (
        "Install FFmpeg (ships ffprobe) or set BUGCLONE_FFPROBE_BIN, or use the media tools container "
        f"({IMAGE_BUILD_HINT}). Without it video metadata comes from the built-in MP4/Matroska/AVI header parser only."
    ),
    "tesseract": (
        "Install Tesseract OCR >= 4 with the 'eng' language data (Windows: UB-Mannheim installer or "
        "`winget install UB-Mannheim.TesseractOCR`; Debian/Ubuntu: `apt-get install tesseract-ocr`; macOS: "
        "`brew install tesseract`) or set BUGCLONE_TESSERACT_BIN, or run it in the media tools container: "
        f"{IMAGE_BUILD_HINT}. Until then OCR is BLOCKED."
    ),
}

VERSION_TIMEOUT_S = 10
CONTAINER_PROBE_TIMEOUT_S = 60
CONTAINER_START_GRACE_S = 30
CLEANUP_TIMEOUT_S = 30
MAX_OUTPUT_FILES = 5000
MAX_OUTPUT_BYTES = 2 * 1024 * 1024 * 1024
_IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/:@+-]{0,254}$")
_SUFFIX_RE = re.compile(r"^\.[a-z0-9]{1,8}$")
_PLACEHOLDER_RE = re.compile(r"\{(in|out)\}")
#: In-container exchange paths.
CONTAINER_IN_DIR = "/in"
CONTAINER_OUT_DIR = "/out"
#: Small ``noexec`` tmpfs inside the read-only container (a container path, not a host temp file).
CONTAINER_TMP_DIR = "/tmp"  # noqa: S108


@dataclass(frozen=True)
class ContainerLimits:
    """Resource limits of one media tool container (TH-09)."""

    memory: str = "1g"
    cpus: str = "2"
    pids: int = 128
    tmpfs_mib: int = 64


DEFAULT_LIMITS = ContainerLimits()


@dataclass(frozen=True)
class ToolInfo:
    """How a tool runs. ``argv`` is the native argv prefix, or ``(docker,)`` in container mode;
    ``None`` when the tool is unavailable (``error`` explains why when something was found)."""

    name: str
    argv: tuple[str, ...] | None
    version: str | None
    error: str | None = None
    mode: ToolMode = "native"
    image: str | None = None

    @property
    def available(self) -> bool:
        return self.argv is not None


@dataclass(frozen=True)
class ToolRun:
    """Completed tool invocation (stdout/stderr bytes, exit code, how it ran)."""

    returncode: int
    stdout: bytes
    stderr: bytes
    mode: ToolMode
    duration_s: float
    container_name: str | None = None


class ToolUnavailableError(RuntimeError):
    """``run_tool`` was called for a tool that is not available (check ``ToolInfo.available`` first)."""


class ToolTimeoutError(TimeoutError):
    """The tool exceeded its wall-clock budget; a container was removed."""

    def __init__(self, tool: str, timeout_s: float) -> None:
        super().__init__(f"{tool} exceeded {timeout_s:.0f}s")
        self.tool = tool
        self.timeout_s = timeout_s


# ------------------------------------------------------------------------------------------ resolution


def media_tools_mode() -> Literal["auto", "native", "container"]:
    raw = os.environ.get(ENV_MEDIA_MODE, "").strip().lower()
    if raw in ("native", "container"):
        return raw  # type: ignore[return-value]
    return "auto"


def media_image() -> str | None:
    image = os.environ.get(ENV_MEDIA_IMAGE, "").strip()
    return image or None


def image_problem(image: str) -> str | None:
    """Why ``image`` may not be used (``None`` when it is a pinned, well-formed reference)."""
    if not _IMAGE_RE.match(image):
        return "image reference is not a valid lowercase Docker reference"
    if "@sha256:" in image:
        return None
    last = image.rsplit("/", 1)[-1]
    if ":" not in last:
        return "image must be pinned with a tag or digest (never an implicit latest)"
    if last.rsplit(":", 1)[1] == "latest":
        return "image tag 'latest' is not allowed; pin a version tag or digest"
    return None


def resolve_tool(name: str) -> list[str] | None:
    """Native argv prefix for ``name`` (env override first, then PATH), or ``None`` when absent."""
    override = os.environ.get(TOOL_ENV.get(name, ""), "").strip()
    if override:
        return [override] if os.path.isfile(override) else None
    found = shutil.which(name)
    return [found] if found else None


def _version_flag(name: str) -> str:
    return "-version" if name in ("ffmpeg", "ffprobe") else "--version"


def _first_line(proc: subprocess.CompletedProcess[bytes]) -> str | None:
    for stream in (proc.stdout, proc.stderr):
        lines = (stream or b"").decode("utf-8", "replace").strip().splitlines()
        if lines:
            return lines[0][:200]
    return None


def _version(argv: list[str], name: str) -> tuple[str | None, str | None]:
    try:
        proc = subprocess.run([*argv, _version_flag(name)], capture_output=True, timeout=VERSION_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, type(exc).__name__
    line = _first_line(proc)
    if proc.returncode != 0 or not line:
        return None, f"exit code {proc.returncode}"
    return line, None


@lru_cache(maxsize=16)
def _probe(name: str, argv_key: tuple[str, ...]) -> ToolInfo:
    if not argv_key:
        return ToolInfo(name=name, argv=None, version=None)
    version, error = _version(list(argv_key), name)
    if error is not None:
        return ToolInfo(name=name, argv=None, version=None, error=error)
    return ToolInfo(name=name, argv=argv_key, version=version)


@lru_cache(maxsize=16)
def _probe_container(name: str, image: str, docker: str | None) -> ToolInfo:
    def unavailable(error: str) -> ToolInfo:
        return ToolInfo(name=name, argv=None, version=None, error=error, mode="container", image=image)

    problem = image_problem(image)
    if problem is not None:
        return unavailable(f"{ENV_MEDIA_IMAGE}: {problem}")
    if docker is None:
        return unavailable("docker CLI not found")
    try:
        inspect = subprocess.run(
            [docker, "image", "inspect", "--format", "{{.Id}}", image],
            capture_output=True,
            timeout=CONTAINER_PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return unavailable(f"docker image inspect failed ({type(exc).__name__})")
    if inspect.returncode != 0:
        return unavailable(f"image {image} is not present locally (build it: {IMAGE_BUILD_HINT})")
    candidate = ToolInfo(name=name, argv=(docker,), version=None, mode="container", image=image)
    try:
        proc = run_tool(candidate, [_version_flag(name)], timeout_s=CONTAINER_PROBE_TIMEOUT_S)
    except (ToolTimeoutError, OSError) as exc:
        return unavailable(f"version probe in the container failed ({type(exc).__name__})")
    line = _first_line(subprocess.CompletedProcess([], proc.returncode, proc.stdout, proc.stderr))
    if proc.returncode != 0 or not line:
        return unavailable(f"{name} is not runnable in {image} (exit code {proc.returncode})")
    return ToolInfo(name=name, argv=(docker,), version=line, mode="container", image=image)


def tool_info(name: str) -> ToolInfo:
    """How ``name`` runs on this host (cached; :func:`clear_tool_cache` resets)."""
    if name not in TOOLS:
        raise ValueError(f"unknown media tool {name!r}")
    mode = media_tools_mode()
    native: ToolInfo | None = None
    if mode != "container":
        native = _probe(name, tuple(resolve_tool(name) or ()))
        if native.available or mode == "native":
            return native
    image = media_image()
    if image is None:
        if native is not None:
            return native
        return ToolInfo(
            name=name, argv=None, version=None, error=f"{ENV_MEDIA_MODE}=container but {ENV_MEDIA_IMAGE} is not set"
        )
    container = _probe_container(name, image, shutil.which("docker"))
    if container.available or native is None or native.error is None:
        return container
    return ToolInfo(
        name=name,
        argv=None,
        version=None,
        error=f"native: {native.error}; container: {container.error}",
        mode="container",
        image=image,
    )


def clear_tool_cache() -> None:
    _probe.cache_clear()
    _probe_container.cache_clear()


# ------------------------------------------------------------------------------------------ execution


def _substitute(args: Sequence[str], values: Mapping[str, str]) -> list[str]:
    """Single-pass ``{in}``/``{out}`` substitution (inserted values are never re-scanned)."""

    def one(arg: str) -> str:
        return _PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1), m.group(0)), arg)

    return [one(str(a)) for a in args]


def _mount_spec(source: Path, target: str, *, readonly: bool) -> str:
    """``--mount`` value as one CSV record (Docker parses it as CSV), so commas/quotes stay inert."""
    fields = ["type=bind", f"source={source}", f"target={target}"]
    if readonly:
        fields.append("readonly")
    buf = io.StringIO()
    csv.writer(buf, lineterminator="").writerow(fields)
    return buf.getvalue()


def _container_prefix() -> str:
    raw = os.environ.get(ENV_CONTAINER_PREFIX, "").strip()
    return raw if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,30}", raw) else DEFAULT_CONTAINER_PREFIX


def container_argv(
    docker: str,
    image: str,
    tool: str,
    args: Sequence[str],
    *,
    name: str,
    in_dir: Path | None,
    out_dir: Path | None,
    limits: ContainerLimits = DEFAULT_LIMITS,
    expires_at: int | None = None,
) -> list[str]:
    """The locked-down ``docker run`` argv for one tool call (exposed for tests and audits)."""
    if tool not in TOOLS:
        raise ValueError(f"unknown media tool {tool!r}")
    argv = [
        docker, "run", "--rm", "--name", name,
        "--network", "none",
        "--read-only",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges:true",
        "--pids-limit", str(limits.pids),
        "--memory", limits.memory,
        "--memory-swap", limits.memory,
        "--cpus", limits.cpus,
        "--tmpfs", f"{CONTAINER_TMP_DIR}:rw,noexec,nosuid,nodev,size={limits.tmpfs_mib}m",
        "--label", "org.bugclone.component=media-tool",
        "--label", "org.bugclone.role=media",
        "--label", "io.bugclone.managed=true",
        "--log-driver", "none",
    ]  # fmt: skip
    if expires_at is not None:
        argv += ["--label", f"org.bugclone.expires_at={expires_at}"]
    getuid = getattr(os, "getuid", None)
    getgid = getattr(os, "getgid", None)
    if callable(getuid) and callable(getgid) and sys.platform != "win32":
        argv += ["--user", f"{getuid()}:{getgid()}"]  # write access to the host-owned output dir
    if in_dir is not None:
        argv += ["--mount", _mount_spec(in_dir, CONTAINER_IN_DIR, readonly=True)]
    if out_dir is not None:
        argv += ["--mount", _mount_spec(out_dir, CONTAINER_OUT_DIR, readonly=False)]
    argv += ["--entrypoint", tool, image, *args]
    return argv


def _remove_container(docker: str, name: str) -> None:
    try:
        subprocess.run([docker, "rm", "-f", name], capture_output=True, timeout=CLEANUP_TIMEOUT_S, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _collect_outputs(stage: Path, output_dir: Path) -> None:
    """Move regular files written by the container into ``output_dir`` (bounded, no links)."""
    output_dir.mkdir(parents=True, exist_ok=True)
    total = 0
    for count, entry in enumerate(sorted(stage.iterdir(), key=lambda p: p.name)):
        if count >= MAX_OUTPUT_FILES:
            break
        if entry.is_symlink() or not entry.is_file():
            continue
        total += entry.stat().st_size
        if total > MAX_OUTPUT_BYTES:
            break
        shutil.move(str(entry), str(output_dir / entry.name))


def _input_suffix(path: Path) -> str:
    suffix = path.suffix.lower()
    return suffix if _SUFFIX_RE.match(suffix) else ""


def run_tool(
    info: ToolInfo,
    args: Sequence[str],
    *,
    input_path: Path | None = None,
    output_dir: Path | None = None,
    timeout_s: float,
    limits: ContainerLimits = DEFAULT_LIMITS,
    staging_root: Path | None = None,
    start_grace_s: float = CONTAINER_START_GRACE_S,
) -> ToolRun:
    """Run ``info`` with ``args`` (``{in}`` = the input file, ``{out}`` = the output directory).

    Native: the placeholders become the resolved host paths. Container: the input is copied into a
    private staging directory mounted read-only (``/in/input<suffix>``), outputs are written to a
    fresh directory mounted at ``/out`` and moved into ``output_dir`` afterwards; the wall-clock budget
    is ``timeout_s`` plus ``start_grace_s`` for container start-up.
    Raises :class:`ToolTimeoutError` (container removed) or :class:`ToolUnavailableError`.
    """
    if not info.available or info.argv is None:
        raise ToolUnavailableError(f"{info.name} is not available")
    started = time.monotonic()
    if info.mode == "native":
        values: dict[str, str] = {}
        if input_path is not None:
            values["in"] = str(Path(input_path).resolve())
        if output_dir is not None:
            Path(output_dir).mkdir(parents=True, exist_ok=True)
            values["out"] = str(Path(output_dir).resolve())
        argv = [*info.argv, *_substitute(args, values)]
        try:
            proc = subprocess.run(argv, capture_output=True, timeout=timeout_s, check=False)
        except subprocess.TimeoutExpired as exc:
            raise ToolTimeoutError(info.name, timeout_s) from exc
        return ToolRun(proc.returncode, proc.stdout or b"", proc.stderr or b"", "native", time.monotonic() - started)

    if info.image is None:
        raise ToolUnavailableError(f"{info.name}: container mode without an image")
    docker = info.argv[0]
    root = Path(staging_root) if staging_root is not None else Path(tempfile.gettempdir())
    root.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="bcm-", dir=root))
    name = f"{_container_prefix()}-{uuid.uuid4().hex[:12]}"
    try:
        in_dir = out_stage = None
        values = {}
        if input_path is not None:
            in_dir = stage / "in"
            in_dir.mkdir()
            target = f"input{_input_suffix(Path(input_path))}"
            shutil.copyfile(Path(input_path), in_dir / target)
            values["in"] = f"{CONTAINER_IN_DIR}/{target}"
        if output_dir is not None:
            out_stage = stage / "out"
            out_stage.mkdir()
            values["out"] = CONTAINER_OUT_DIR
        argv = container_argv(
            docker,
            info.image,
            info.name,
            _substitute(args, values),
            name=name,
            in_dir=in_dir,
            out_dir=out_stage,
            limits=limits,
            expires_at=int(time.time() + timeout_s + start_grace_s + 60),
        )
        try:
            proc = subprocess.run(argv, capture_output=True, timeout=timeout_s + start_grace_s, check=False)
        except subprocess.TimeoutExpired as exc:
            _remove_container(docker, name)
            raise ToolTimeoutError(info.name, timeout_s) from exc
        if out_stage is not None and output_dir is not None:
            _collect_outputs(out_stage, Path(output_dir))
        return ToolRun(
            proc.returncode,
            proc.stdout or b"",
            proc.stderr or b"",
            "container",
            time.monotonic() - started,
            container_name=name,
        )
    finally:
        shutil.rmtree(stage, ignore_errors=True)


# ------------------------------------------------------------------------------------------ reports


def _python_library(component: str, module: str) -> CapabilityReport:
    try:
        imported = __import__(module)
    except ImportError as exc:  # pragma: no cover - dependency of this package
        return CapabilityReport(
            component=component,
            level=SupportLevel.BLOCKED,
            detail=f"import failed: {type(exc).__name__}",
            remediation=f"reinstall the bugclone-media package dependencies ({module})",
        )
    return CapabilityReport(
        component=component,
        level=SupportLevel.SUPPORTED,
        detail="bundled Python dependency",
        version=str(getattr(imported, "__version__", "")) or None,
    )


def describe_mode(info: ToolInfo) -> str:
    if info.mode == "container":
        return f"container {info.image} (--network none, read-only, no capabilities)"
    return "native binary"


def tool_availability() -> list[CapabilityReport]:
    """Capability reports for media tooling (guide §6): ``SUPPORTED`` or honest ``BLOCKED``."""
    reports: list[CapabilityReport] = []
    purposes = {
        "ffmpeg": "video keyframe extraction",
        "ffprobe": "video stream metadata",
        "tesseract": "OCR of screenshots and video frames",
    }
    for name, purpose in purposes.items():
        info = tool_info(name)
        if info.available:
            reports.append(
                CapabilityReport(
                    component=name,
                    level=SupportLevel.SUPPORTED,
                    detail=f"{purpose} available ({describe_mode(info)})",
                    version=info.version,
                )
            )
        else:
            if info.error is None:
                why = f"not found ({TOOL_ENV[name]}, PATH or {ENV_MEDIA_IMAGE})"
            else:
                why = f"not runnable: {info.error}"
            reports.append(
                CapabilityReport(
                    component=name,
                    level=SupportLevel.BLOCKED,
                    detail=f"{name} {why}; {purpose} is unavailable",
                    remediation=REMEDIATION[name],
                )
            )
    reports.append(_python_library("pillow", "PIL"))
    reports.append(_python_library("pypdf", "pypdf"))
    return reports


def build_image(
    *, repo_root: Path, tag: str = MEDIA_IMAGE_TAG, timeout_s: float = 1800
) -> subprocess.CompletedProcess[bytes]:
    """``docker build`` of the media tools image (argv list, empty build context)."""
    problem = image_problem(tag)
    if problem is not None:
        raise ValueError(problem)
    docker = shutil.which("docker")
    if docker is None:
        raise ToolUnavailableError("docker CLI not found")
    dockerfile = Path(repo_root) / MEDIA_DOCKERFILE
    if not dockerfile.is_file():
        raise FileNotFoundError(f"{MEDIA_DOCKERFILE} not found under {repo_root}")
    return subprocess.run(
        [docker, "build", "-f", str(dockerfile), "-t", tag, str(repo_root)],
        capture_output=True,
        timeout=timeout_s,
        check=False,
    )
