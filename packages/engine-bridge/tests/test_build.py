# SPDX-License-Identifier: Apache-2.0
"""Build helper decisions (native cargo, Docker fallback, BLOCKED) with stubbed processes."""

from __future__ import annotations

import errno
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from bugclone_engine import build


class _Proc:
    def __init__(self, returncode: int, stdout: bytes = b"") -> None:
        self.returncode = returncode
        self.stdout = stdout


class _Blocked(OSError):
    winerror = 4551


def _stub(monkeypatch: pytest.MonkeyPatch, tools: dict[str, str | None], outcomes: dict[str, int]) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setattr("bugclone_engine.build.shutil.which", lambda name: tools.get(name))

    def run(argv: list[str], **_: Any) -> _Proc:
        calls.append(list(argv))
        if argv[1:2] == ["build"] and argv[0] == tools.get("cargo"):
            return _Proc(outcomes.get("cargo", 0))
        if argv[1:2] == ["build"]:
            return _Proc(outcomes.get("docker-build", 0))
        if argv[1:2] == ["run"]:
            return _Proc(outcomes.get("docker-run", 0), b"bugclone-engine 0.9.0\n")
        if argv[-1] == "--version":
            return _Proc(outcomes.get("probe", 0), b"bugclone-engine 0.9.0\n")
        raise AssertionError(f"unexpected command {argv}")

    monkeypatch.setattr("bugclone_engine.build.subprocess.run", run)
    return calls


def _report(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    out: dict[str, Any] = json.loads(capsys.readouterr().out)
    return out


@pytest.mark.req("FR-28")
def test_native_release_build(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    calls = _stub(monkeypatch, {"cargo": "/bin/cargo", "docker": "/bin/docker"}, {})
    assert build.main([]) == 0
    report = _report(capsys)
    assert report["status"] == "OK" and report["mode"] == "native"
    cargo = calls[0]
    assert cargo[:2] == ["/bin/cargo", "build"] and "--locked" in cargo and "--release" in cargo
    assert Path(cargo[cargo.index("--manifest-path") + 1]).name == "Cargo.toml"
    assert calls[1][-1] == "--version"
    assert not any(c[0] == "/bin/docker" for c in calls)


@pytest.mark.req("FR-28")
def test_auto_falls_back_to_docker(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    calls = _stub(monkeypatch, {"cargo": "/bin/cargo", "docker": "/bin/docker"}, {"cargo": 101})
    assert build.main(["--image", "bctest-engine:unit"]) == 0
    report = _report(capsys)
    assert report["mode"] == "docker" and report["image"] == "bctest-engine:unit"
    assert ["/bin/docker", "run", "--rm", "--network", "none", "bctest-engine:unit", "--version"] in calls


@pytest.mark.req("FR-28")
def test_native_only_failure_is_reported(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _stub(monkeypatch, {"cargo": "/bin/cargo"}, {"cargo": 101})
    assert build.main(["--mode", "native", "--debug"]) == 1
    assert _report(capsys)["status"] == "FAILED"


@pytest.mark.req("FR-28")
def test_no_toolchain_is_blocked(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _stub(monkeypatch, {}, {})
    assert build.main([]) == 2
    report = _report(capsys)
    assert report["status"] == "BLOCKED"
    assert "rustup" in report["remediation"]


@pytest.mark.req("FR-28")
def test_probe_reports_application_control(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def blocked(*_: Any, **__: Any) -> subprocess.CompletedProcess[bytes]:
        raise _Blocked(errno.EACCES, "blocked")

    monkeypatch.setattr("bugclone_engine.build.subprocess.run", blocked)
    ok, reason = build.probe(tmp_path / "bugclone-engine")
    assert not ok and "Application Control" in reason


def test_engine_dir_is_found() -> None:
    assert (build.engine_dir() / "Cargo.toml").is_file()
