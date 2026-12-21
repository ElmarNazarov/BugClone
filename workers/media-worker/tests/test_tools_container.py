# SPDX-License-Identifier: Apache-2.0
"""Media tool resolution and the locked-down container mode, with a stand-in ``docker`` CLI.

The real container runs are in ``test_media_container_docker.py`` (marked ``docker``/``slow``).
"""

from __future__ import annotations

import csv
import io
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from bugclone_domain.enums import SupportLevel
from bugclone_media import cli as cli_module
from bugclone_media import extract_keyframes, ocr_image, tool_availability
from bugclone_media import tools as tools_module
from bugclone_media.tools import (
    CONTAINER_IN_DIR,
    CONTAINER_OUT_DIR,
    ContainerLimits,
    ToolInfo,
    ToolTimeoutError,
    ToolUnavailableError,
    container_argv,
    image_problem,
    run_tool,
    tool_info,
)

IMAGE = "bugclone/media-tools:dev"
DOCKER = "docker-cli-stand-in"
REAL_RUN = subprocess.run

RunHandler = Callable[[str, list[str], dict[str, tuple[Path, bool]]], subprocess.CompletedProcess[bytes]]


def _mounts(argv: list[str]) -> dict[str, tuple[Path, bool]]:
    mounts: dict[str, tuple[Path, bool]] = {}
    for index, arg in enumerate(argv):
        if arg != "--mount":
            continue
        fields = next(csv.reader(io.StringIO(argv[index + 1])))
        spec = dict(f.split("=", 1) if "=" in f else (f, "true") for f in fields)
        mounts[spec["target"]] = (Path(spec["source"]), spec.get("readonly") == "true")
    return mounts


class FakeDocker:
    """Records docker argv lists and emulates ``image inspect``, ``run`` and ``rm``."""

    def __init__(self, *, image_present: bool = True, handler: RunHandler | None = None) -> None:
        self.image_present = image_present
        self.handler = handler
        self.calls: list[list[str]] = []

    def __call__(self, argv: Any, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        argv = [str(a) for a in argv]
        if argv[0] != DOCKER:
            return REAL_RUN(argv, **kwargs)  # native probes of other tests
        assert kwargs.get("shell") is not True
        self.calls.append(argv)
        if argv[1:3] == ["image", "inspect"]:
            return subprocess.CompletedProcess(argv, 0 if self.image_present else 1, b"sha256:abc\n", b"")
        if argv[1] == "rm":
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        assert argv[1] == "run"
        entry = argv.index("--entrypoint")
        tool, args = argv[entry + 1], argv[entry + 3 :]
        assert argv[entry + 2] == IMAGE
        if args in (["-version"], ["--version"]):
            return subprocess.CompletedProcess(argv, 0, f"{tool} 9.9 stand-in\n".encode(), b"")
        assert self.handler is not None, f"unexpected run of {tool} {args}"
        return self.handler(tool, args, _mounts(argv))

    def runs(self) -> list[list[str]]:
        return [c for c in self.calls if c[1] == "run" and c[-1] not in ("-version", "--version")]


@pytest.fixture
def container_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[..., FakeDocker]:
    def install(*, image: str = IMAGE, image_present: bool = True, handler: RunHandler | None = None) -> FakeDocker:
        for env in ("BUGCLONE_FFMPEG_BIN", "BUGCLONE_FFPROBE_BIN", "BUGCLONE_TESSERACT_BIN"):
            monkeypatch.setenv(env, str(tmp_path / "missing-tool"))
        monkeypatch.setenv("BUGCLONE_MEDIA_IMAGE", image)
        monkeypatch.setenv("BUGCLONE_MEDIA_CONTAINER_PREFIX", "bctest-media")
        fake = FakeDocker(image_present=image_present, handler=handler)
        monkeypatch.setattr(tools_module.subprocess, "run", fake)
        monkeypatch.setattr(tools_module.shutil, "which", lambda name: DOCKER if name == "docker" else None)
        return fake

    return install


@pytest.mark.req("TH-03", "TH-09", "FR-08")
def test_container_argv_is_locked_down(tmp_path: Path) -> None:
    argv = container_argv(
        "docker",
        IMAGE,
        "tesseract",
        ["/in/input.png", "stdout", "tsv"],
        name="bctest-media-1",
        in_dir=tmp_path / "in",
        out_dir=tmp_path / "out",
        limits=ContainerLimits(memory="512m", cpus="1", pids=32, tmpfs_mib=16),
        expires_at=123,
    )
    joined = " ".join(argv)
    for flag in (
        "--rm",
        "--network none",
        "--read-only",
        "--cap-drop ALL",
        "--security-opt no-new-privileges:true",
        "--pids-limit 32",
        "--memory 512m",
        "--memory-swap 512m",
        "--cpus 1",
        "--label io.bugclone.managed=true",
        "--label org.bugclone.expires_at=123",
        "--entrypoint tesseract",
    ):
        assert flag in joined
    assert "noexec" in argv[argv.index("--tmpfs") + 1]
    assert not {"--privileged", "-v", "--volume", "sh", "bash", "-c"} & set(argv)
    assert "--network host" not in joined and "docker.sock" not in joined and "--pid" not in argv
    mounts = _mounts(argv)
    assert mounts[CONTAINER_IN_DIR] == (tmp_path / "in", True)
    assert mounts[CONTAINER_OUT_DIR] == (tmp_path / "out", False)
    assert argv[argv.index("--entrypoint") + 2] == IMAGE and argv[-3:] == ["/in/input.png", "stdout", "tsv"]
    with pytest.raises(ValueError):
        container_argv("docker", IMAGE, "sh", [], name="x", in_dir=None, out_dir=None)


@pytest.mark.req("TH-03", "TH-06")
def test_mount_spec_keeps_commas_and_quotes_inert(tmp_path: Path) -> None:
    tricky = tmp_path / 'a,readonly=false,"b'
    argv = container_argv("docker", IMAGE, "ffmpeg", [], name="n", in_dir=tricky, out_dir=None)
    assert _mounts(argv) == {CONTAINER_IN_DIR: (tricky, True)}


@pytest.mark.req("TH-10")
def test_image_references_must_be_pinned() -> None:
    assert image_problem(IMAGE) is None
    assert image_problem("registry.local:5000/bugclone/media-tools@sha256:" + "a" * 64) is None
    assert "pinned" in (image_problem("bugclone/media-tools") or "")
    assert "latest" in (image_problem("bugclone/media-tools:latest") or "")
    assert image_problem("Bugclone/Media:dev") is not None
    assert image_problem("img:dev --privileged") is not None


@pytest.mark.req("NFR-08", "FR-08")
def test_container_mode_is_used_when_native_tools_are_missing(container_env: Callable[..., FakeDocker]) -> None:
    fake = container_env()
    info = tool_info("tesseract")
    assert info.available and info.mode == "container" and info.image == IMAGE
    assert info.version == "tesseract 9.9 stand-in" and info.argv == (DOCKER,)
    reports = {r.component: r for r in tool_availability()}
    for name in ("ffmpeg", "ffprobe", "tesseract"):
        assert reports[name].level is SupportLevel.SUPPORTED
        assert "container bugclone/media-tools:dev" in reports[name].detail
    version_runs = [c for c in fake.calls if c[1] == "run"]
    assert version_runs and all("--network" in c and "none" in c for c in version_runs)


@pytest.mark.req("NFR-08", "TH-10")
@pytest.mark.parametrize(
    ("image", "present", "expected"),
    [
        ("bugclone/media-tools", True, "pinned"),
        ("bugclone/media-tools:latest", True, "latest"),
        (IMAGE, False, "not present locally"),
    ],
)
def test_container_mode_blocks_honestly(
    container_env: Callable[..., FakeDocker], image: str, present: bool, expected: str
) -> None:
    fake = container_env(image=image, image_present=present)
    reports = {r.component: r for r in tool_availability()}
    for name in ("ffmpeg", "ffprobe", "tesseract"):
        assert reports[name].level is SupportLevel.BLOCKED
        assert expected in reports[name].detail
        assert "BUGCLONE_MEDIA_IMAGE" in (reports[name].remediation or "")
        assert "media-tools.Dockerfile" in (reports[name].remediation or "")
    assert not fake.runs()


@pytest.mark.req("NFR-08")
def test_blocked_without_docker_cli_or_image(
    container_env: Callable[..., FakeDocker], monkeypatch: pytest.MonkeyPatch
) -> None:
    container_env()
    monkeypatch.setattr(tools_module.shutil, "which", lambda name: None)
    info = tool_info("ffmpeg")
    assert not info.available and "docker CLI not found" in (info.error or "")
    tools_module.clear_tool_cache()
    monkeypatch.delenv("BUGCLONE_MEDIA_IMAGE")
    monkeypatch.setenv("BUGCLONE_MEDIA_TOOLS", "container")
    info = tool_info("ffmpeg")
    assert not info.available and "BUGCLONE_MEDIA_IMAGE is not set" in (info.error or "")


@pytest.mark.req("NFR-08")
def test_native_tool_wins_and_native_mode_never_uses_docker(
    container_env: Callable[..., FakeDocker], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = container_env()
    monkeypatch.setenv("BUGCLONE_TESSERACT_BIN", sys.executable)  # answers --version like a native binary
    info = tool_info("tesseract")
    assert info.available and info.mode == "native" and info.argv == (sys.executable,)
    monkeypatch.setenv("BUGCLONE_MEDIA_TOOLS", "native")
    tools_module.clear_tool_cache()
    assert not tool_info("ffmpeg").available
    assert fake.calls == []
    with pytest.raises(ValueError):
        tool_info("bash")


@pytest.mark.req("TH-03", "TH-06", "FR-08")
def test_run_tool_stages_a_copy_read_only_and_collects_outputs(
    container_env: Callable[..., FakeDocker], tmp_path: Path
) -> None:
    seen: dict[str, Any] = {}

    def handler(tool: str, args: list[str], mounts: dict[str, tuple[Path, bool]]) -> subprocess.CompletedProcess[bytes]:
        in_dir, readonly = mounts[CONTAINER_IN_DIR]
        out_dir, out_readonly = mounts[CONTAINER_OUT_DIR]
        seen.update(tool=tool, args=args, readonly=readonly, out_readonly=out_readonly, stage=in_dir.parent)
        assert (in_dir / "input.mp4").read_bytes() == b"synthetic-video"
        (out_dir / "frame_0001.png").write_bytes(b"png-1")
        (out_dir / "nested").mkdir()
        (out_dir / "nested" / "ignored.png").write_bytes(b"x")
        return subprocess.CompletedProcess(args, 0, b"out", b"err")

    container_env(handler=handler)
    source = tmp_path / "evidence with spaces & ;rm.mp4"
    source.write_bytes(b"synthetic-video")
    result = run_tool(
        tool_info("ffmpeg"),
        ["-i", "file:{in}", "{out}/frame_%04d.png", "{in}{out}"],
        input_path=source,
        output_dir=tmp_path / "frames",
        timeout_s=30,
    )
    assert result.mode == "container" and result.returncode == 0 and result.stdout == b"out"
    assert result.container_name and result.container_name.startswith("bctest-media-")
    assert seen["tool"] == "ffmpeg" and seen["readonly"] is True and seen["out_readonly"] is False
    assert seen["args"] == ["-i", "file:/in/input.mp4", "/out/frame_%04d.png", "/in/input.mp4/out"]
    assert sorted(p.name for p in (tmp_path / "frames").iterdir()) == ["frame_0001.png"]
    assert not seen["stage"].exists(), "staging directory must be removed"
    assert source.read_bytes() == b"synthetic-video"


@pytest.mark.req("TH-09", "TH-14", "T-22")
def test_container_timeout_removes_the_container(container_env: Callable[..., FakeDocker], tmp_path: Path) -> None:
    def handler(tool: str, args: list[str], mounts: dict[str, tuple[Path, bool]]) -> subprocess.CompletedProcess[bytes]:
        raise subprocess.TimeoutExpired(args, 1)

    fake = container_env(handler=handler)
    image = tmp_path / "s.png"
    Image.new("RGB", (40, 20), "white").save(image)
    with pytest.raises(ToolTimeoutError):
        run_tool(tool_info("tesseract"), ["{in}", "stdout"], input_path=image, timeout_s=1, start_grace_s=0)
    run = fake.runs()[-1]
    name = run[run.index("--name") + 1]
    assert [DOCKER, "rm", "-f", name] in fake.calls
    result = ocr_image(image, timeout_s=1)
    assert result.status == "TIMEOUT" and "container" in (result.tool_mode or "")
    with pytest.raises(ToolUnavailableError):
        run_tool(ToolInfo("tesseract", None, None), [], timeout_s=1)


TSV = (
    "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
    "5\t1\t1\t1\t1\t1\t10\t10\t40\t10\t96\tHTTP\n"
    "5\t1\t1\t1\t1\t2\t55\t10\t30\t10\t94\t500\n"
)


@pytest.mark.req("FR-08", "TH-05")
def test_ocr_and_keyframes_run_through_the_container(container_env: Callable[..., FakeDocker], tmp_path: Path) -> None:
    def handler(tool: str, args: list[str], mounts: dict[str, tuple[Path, bool]]) -> subprocess.CompletedProcess[bytes]:
        if tool == "tesseract":
            assert args[:2] == ["/in/input.png", "stdout"] and args[-1] == "tsv"
            return subprocess.CompletedProcess(args, 0, TSV.encode(), b"")
        assert tool == "ffmpeg" and args[args.index("-i") + 1] == "file:/in/input.mp4"
        assert args[-1] == "/out/frame_%04d.png" and "-threads" in args
        out_dir = mounts[CONTAINER_OUT_DIR][0]
        stderr = b""
        for index in range(2):
            Image.new("RGB", (32, 18), (index * 90, 0, 0)).save(out_dir / f"frame_{index + 1:04d}.png")
            stderr += f"[Parsed_showinfo_2 @ 0x1] n:{index} pts_time:{index * 2.0}\n".encode()
        return subprocess.CompletedProcess(args, 0, b"", stderr)

    container_env(handler=handler)
    image = tmp_path / "s.png"
    Image.new("RGB", (200, 100), "white").save(image)
    ocr = ocr_image(image)
    assert ocr.status == "OK" and "container" in (ocr.tool_mode or "") and (ocr.width, ocr.height) == (200, 100)
    assert [line.text_sanitized for line in ocr.lines] == ["HTTP 500"]
    assert ocr.lines[0].bbox == (0.05, 0.1, 0.425, 0.2)
    assert [w.text for w in ocr.lines[0].word_boxes] == ["HTTP", "500"]
    assert ocr.lines[0].word_boxes[1].bbox == (0.275, 0.1, 0.425, 0.2)
    video = tmp_path / "v.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypisom")
    frames = extract_keyframes(video, tmp_path / "frames", duration_s=5)
    assert frames.status == "OK" and [f.time_ms for f in frames.frames] == [0, 2000]
    assert all(Path(f.path).parent == tmp_path / "frames" for f in frames.frames)


@pytest.mark.req("TH-10")
def test_image_build_cli_refuses_unpinned_tags(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_module.main(["image-build", "--tag", "bugclone/media-tools:latest"]) == 13
    assert "latest" in capsys.readouterr().out
