# SPDX-License-Identifier: Apache-2.0
"""Local commands: capsule inspect/verify/extract, replay, doctor, gc, init, up/down/status."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import textwrap
import time
import types
import zipfile
from pathlib import Path
from typing import Any

import pytest

from bugclone_cli import doctor as doctor_mod
from bugclone_cli import runtime
from bugclone_domain.enums import ExitCode


def tamper(src: Path, dest: Path) -> Path:
    """Copy a .bcz, changing one byte of the fixture file (hash mismatch)."""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "fixtures/synthetic-data.sql":
                data = data.replace(b"15", b"99")
            zout.writestr(info, data)
    return dest


# ------------------------------------------------------------------------------------------- capsules
@pytest.mark.req("FR-36", "T-16")
def test_capsule_inspect_and_verify_valid(cli: Any, capsule_bcz: Path, as_json: Any) -> None:
    result = cli("capsule", "inspect", str(capsule_bcz), "--json")
    assert result.exit_code == 0, result.stdout + result.stderr
    data = as_json(result)
    assert data["valid"] is True
    assert data["capsule_id"] == "cap1"
    human = cli("capsule", "verify", str(capsule_bcz), "--manifest-hash", data["manifest_hash"])
    assert human.exit_code == 0
    assert "VALID" in human.stdout


@pytest.mark.req("T-16", "FR-36")
def test_tampered_capsule_is_denied(cli: Any, capsule_bcz: Path, tmp_path: Path, as_json: Any) -> None:
    bad = tamper(capsule_bcz, tmp_path / "bad.bcz")
    result = cli("capsule", "verify", str(bad), "--json")
    assert result.exit_code == ExitCode.DENIED
    codes = {i["code"] for i in as_json(result)["issues"]}
    assert "HASH_MISMATCH" in codes or "CHECKSUM_MISMATCH" in codes
    assert cli("capsule", "inspect", str(tmp_path / "missing.bcz")).exit_code == ExitCode.INFRA_OR_CONFIG


@pytest.mark.req("FR-36", "T-16")
def test_capsule_signature_required(cli: Any, capsule_bcz: Path) -> None:
    result = cli("capsule", "verify", str(capsule_bcz), "--require-signature")
    assert result.exit_code == ExitCode.DENIED
    assert "SIGNATURE_MISSING" in result.stdout


@pytest.mark.req("FR-37", "T-16")
def test_capsule_extract(cli: Any, capsule_bcz: Path, tmp_path: Path, as_json: Any) -> None:
    dest = tmp_path / "x"
    result = cli("capsule", "extract", str(capsule_bcz), str(dest), "--json")
    assert result.exit_code == 0, result.stderr
    assert "manifest.json" in as_json(result)["files"]
    assert (dest / "README.md").is_file()
    again = cli("capsule", "extract", str(capsule_bcz), str(dest))
    assert again.exit_code == ExitCode.INFRA_OR_CONFIG  # destination not empty
    bad = tamper(capsule_bcz, tmp_path / "bad.bcz")
    refused = cli("capsule", "extract", str(bad), str(tmp_path / "y"))
    assert refused.exit_code == ExitCode.DENIED
    assert not (tmp_path / "y").exists() or not any((tmp_path / "y").iterdir())


# ------------------------------------------------------------------------------------------- replay
@pytest.mark.req("FR-37", "T-17")
def test_local_replay_without_orchestrator_is_blocked(
    cli: Any, capsule_bcz: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(name: str) -> Any:
        raise ModuleNotFoundError(f"No module named {name!r}")

    monkeypatch.setattr("bugclone_cli.commands.capsules.importlib.import_module", missing)
    result = cli("replay", str(capsule_bcz))
    assert result.exit_code == ExitCode.INFRA_OR_CONFIG
    assert "bugclone_orchestrator" in result.stderr
    assert "hint:" in result.stderr


@pytest.mark.req("FR-37", "T-17")
@pytest.mark.parametrize(
    ("result_payload", "expect", "code"),
    [
        ({"verdict": "VERIFIED_REPRODUCTION", "status": "COMPLETED"}, [], ExitCode.DEFECT_REPRODUCED),
        ({"verdict": "VERIFIED_REPRODUCTION"}, ["--expect", "defect"], ExitCode.OK),
        ({"report": {"verdict": "NO_REPRODUCTION"}}, [], ExitCode.PASSED_WHERE_FAILURE_EXPECTED),
        ({"verdict": "FLAKY"}, [], ExitCode.DIFFERENT_OR_UNKNOWN),
        ({"status": "FAILED"}, [], ExitCode.INFRA_OR_CONFIG),
    ],
)
def test_local_replay_maps_orchestrator_result(
    cli: Any,
    capsule_bcz: Path,
    monkeypatch: pytest.MonkeyPatch,
    as_json: Any,
    result_payload: dict[str, Any],
    expect: list[str],
    code: int,
) -> None:
    calls: list[dict[str, Any]] = []

    def replay_capsule(path: Path, *, repetitions: int | None = None, home: Path | None = None) -> dict[str, Any]:
        calls.append({"path": path, "repetitions": repetitions, "home": home})
        return result_payload

    fake = types.ModuleType("bugclone_orchestrator")
    fake.replay_capsule = replay_capsule  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "bugclone_orchestrator", fake)
    result = cli("replay", str(capsule_bcz), "--repetitions", "5", *expect, "--json")
    assert result.exit_code == code, result.stderr
    assert as_json(result)["mode"] == "local"
    assert calls[0]["repetitions"] == 5  # only parameters the orchestrator accepts are passed
    assert calls[0]["path"] == capsule_bcz


@pytest.mark.req("FR-37", "T-16")
def test_local_replay_refuses_tampered_capsule(
    cli: Any, capsule_bcz: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, as_json: Any
) -> None:
    called: list[Path] = []
    fake = types.ModuleType("bugclone_orchestrator")
    fake.replay_capsule = lambda path, **kw: called.append(path)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "bugclone_orchestrator", fake)
    result = cli("replay", str(tamper(capsule_bcz, tmp_path / "bad.bcz")), "--json")
    assert result.exit_code == ExitCode.DENIED
    assert as_json(result)["error"]["code"] == "INTEGRITY_ERROR"
    assert not called


@pytest.mark.req("FR-37")
def test_async_orchestrator_replay_is_awaited(cli: Any, capsule_bcz: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def replay_capsule(path: Path, **kwargs: Any) -> dict[str, Any]:
        return {"verdict": "VERIFIED_REPRODUCTION"}

    fake = types.ModuleType("bugclone_orchestrator")
    fake.replay_capsule = replay_capsule  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "bugclone_orchestrator", fake)
    assert cli("replay", str(capsule_bcz)).exit_code == ExitCode.DEFECT_REPRODUCED


# ------------------------------------------------------------------------------------------- doctor
def fake_runner(responses: dict[str, tuple[int, str]]) -> Any:
    def run(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        key = " ".join(Path(argv[0]).name.split(".")[:1] + argv[1:3])
        for prefix, (code, out) in responses.items():
            if key.startswith(prefix):
                return subprocess.CompletedProcess(argv, code, out, "")
        return subprocess.CompletedProcess(argv, 1, "", "unknown")

    return run


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.mark.req("FR-48", "NFR-01")
def test_doctor_reports_capabilities_without_secrets(
    cli: Any, home: Path, monkeypatch: pytest.MonkeyPatch, as_json: Any
) -> None:
    home.mkdir(parents=True)
    (home / "token").write_text("bct_doctor_secret", encoding="utf-8")
    monkeypatch.setattr(doctor_mod, "DEFAULT_PORTS", {"api": free_port(), "web": free_port(), "mcp": free_port()})
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        doctor_mod,
        "_default_runner",
        fake_runner(
            {
                "docker version": (0, "29.7.2"),
                "docker compose": (0, "2.40.0"),
                "docker image": (0, "sha256:abc"),
                "node --version": (0, "v26.13.0"),
            }
        ),
    )
    monkeypatch.setattr(doctor_mod, "find_engine_binary", lambda start=None: None)
    monkeypatch.setattr(
        doctor_mod,
        "check_api",
        lambda url, token, home: doctor_mod.Check("api", doctor_mod.SupportLevel.UNSUPPORTED, "down"),
    )
    monkeypatch.setattr(doctor_mod, "cpu_threads", lambda: 2)
    monkeypatch.setattr(doctor_mod, "memory_bytes", lambda: 8 * 1024**3)
    result = cli("doctor", "--json")
    assert result.exit_code == 0, result.stdout + result.stderr
    data = as_json(result)
    levels = {c["component"]: c["level"] for c in data["components"]}
    rows = {c["component"]: c for c in data["components"]}
    assert (levels["cpu"], levels["memory"]) == ("experimental", "experimental")
    assert "Linux 8 CPU threads, 32 GiB RAM, 100 GB free disk" in rows["cpu"]["remediation"]
    assert rows["memory"]["facts"]["memory_bytes"] == 8 * 1024**3
    assert levels["docker"] == "supported"
    assert levels["compose"] == "supported"
    assert levels["engine"] == "unsupported"
    assert levels["home"] == "supported"
    assert "bct_doctor_secret" not in result.stdout + result.stderr
    assert data["ok"] is True


@pytest.mark.req("FR-48", "NFR-01")
def test_doctor_fails_without_docker(cli: Any, monkeypatch: pytest.MonkeyPatch, as_json: Any) -> None:
    monkeypatch.setattr(doctor_mod, "DEFAULT_PORTS", {"api": free_port()})
    real_which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name: None if name == "docker" else real_which(name))
    monkeypatch.setattr(
        doctor_mod,
        "check_api",
        lambda url, token, home: doctor_mod.Check("api", doctor_mod.SupportLevel.UNSUPPORTED, "down"),
    )
    result = cli("doctor")
    assert result.exit_code == ExitCode.INFRA_OR_CONFIG
    assert "docker" in result.stdout
    assert "required capabilities missing" in result.stderr


@pytest.mark.req("FR-48", "NFR-01")
@pytest.mark.parametrize(
    ("answer", "level", "server_os"),
    [
        ((0, "29.7.2 linux"), "supported", "linux"),
        ((0, "29.7.2"), "supported", None),  # an engine that does not report its OS is not penalised
        ((0, "29.7.2 windows"), "blocked", "windows"),  # the GitHub windows-latest engine (stage 22 run)
    ],
)
def test_doctor_requires_an_engine_that_runs_linux_containers(
    answer: tuple[int, str], level: str, server_os: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    runner = fake_runner({"docker version": answer, "docker compose": (0, "2.40.0")})
    engine = {c.component: c for c in doctor_mod.check_docker(runner)}["docker"]
    assert engine.level.value == level and engine.required
    assert engine.facts.get("server_os") == server_os
    if level == "blocked":
        assert "windows containers" in engine.detail
        assert engine.remediation is not None and "Linux containers" in engine.remediation


@pytest.mark.docker
@pytest.mark.req("FR-48", "NFR-01")
def test_doctor_against_real_docker(cli: Any, monkeypatch: pytest.MonkeyPatch, as_json: Any) -> None:
    docker = shutil.which("docker")
    if (
        docker is None
        or runtime.run_tool([docker, "version", "--format", "{{.Server.Version}}"], timeout=20).returncode
    ):
        pytest.skip("Docker engine not available")
    monkeypatch.setattr(doctor_mod, "DEFAULT_PORTS", {"api": free_port()})
    data = as_json(cli("doctor", "--json"))
    levels = {c["component"]: c["level"] for c in data["components"]}
    assert levels["docker"] == "supported"
    assert levels["compose"] in {"supported", "unsupported"}


# ------------------------------------------------------------------------------------------- gc
@pytest.mark.req("NFR-13", "T-22")
def test_gc_dry_run_then_execute(cli: Any, home: Path, as_json: Any) -> None:
    logs = home / "logs"
    logs.mkdir(parents=True)
    (logs / "worker.pid").write_text(
        '{"name": "worker", "pid": 999999, "started_at": "", "argv": []}', encoding="utf-8"
    )
    old_log = logs / "api.log.1"
    old_log.write_text("old", encoding="utf-8")
    fresh_log = logs / "api.log"
    fresh_log.write_text("fresh", encoding="utf-8")
    sandbox = home / "sandboxes" / "rt-1"
    sandbox.mkdir(parents=True)
    (sandbox / "compose.yaml").write_text("services: {}", encoding="utf-8")
    past = time.time() - 30 * 86400
    for path in (old_log, sandbox, sandbox / "compose.yaml"):
        os.utime(path, (past, past))
    outside = home.parent / "keep.log"
    outside.write_text("not ours", encoding="utf-8")

    dry = as_json(cli("gc", "--json"))
    kinds = sorted(c["kind"] for c in dry["candidates"])
    assert kinds == ["old_log", "stale_pid_file", "stale_sandbox"]
    assert dry["dry_run"] is True
    assert old_log.exists() and sandbox.exists()

    executed = as_json(cli("gc", "--execute", "--json"))
    assert executed["freed_bytes"] > 0
    assert not old_log.exists() and not sandbox.exists() and not (logs / "worker.pid").exists()
    assert fresh_log.exists() and outside.exists()


# ------------------------------------------------------------------------------------------- init/up/down
FAKE_API = textwrap.dedent(
    """
    import argparse, json, os, sys
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    boot = sub.add_parser("bootstrap"); boot.add_argument("--home", required=True)
    serve = sub.add_parser("serve"); serve.add_argument("--host"); serve.add_argument("--port", type=int)
    args = parser.parse_args()
    if args.cmd == "bootstrap":
        token = "bct_bootstrap_" + os.environ.get("BUGCLONE_PROFILE", "none")
        Path(args.home, "token").write_text(token, encoding="utf-8")
        print("created token", token)
        print("warning: demo bootstrap, token " + token, file=sys.stderr)
        sys.exit(int(os.environ.get("FAKE_BOOTSTRAP_EXIT", "0")))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = {"ready": True, "dependencies": {"db": True}} if self.path == "/readyz" else {"status": "ok", "build_version": "0.9.0"}
            data = json.dumps(body).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
        def log_message(self, *a):
            pass

    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()
    """
)

FAKE_WORKER = "import time\nwhile True:\n    time.sleep(0.2)\n"


@pytest.fixture
def fake_packages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "fakepkgs"
    for name, main in (("bugclone_api", FAKE_API), ("bugclone_orchestrator", FAKE_WORKER)):
        pkg = root / name
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "__main__.py").write_text(main, encoding="utf-8")
    monkeypatch.syspath_prepend(str(root))
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(root), os.environ.get("PYTHONPATH", "")]).rstrip(os.pathsep))
    return root


@pytest.mark.req("FR-48", "FT-27")
def test_init_runs_bootstrap_and_never_prints_the_token(
    cli: Any, home: Path, fake_packages: Path, as_json: Any
) -> None:
    result = cli("init", "--profile", "local-trusted", "--json")
    assert result.exit_code == 0, result.stderr
    data = as_json(result)
    assert data["token_present"] is True
    assert (home / "token").read_text(encoding="utf-8") == "bct_bootstrap_local_trusted"
    assert "bct_bootstrap" not in result.stdout + result.stderr


@pytest.mark.req("FR-48")
def test_init_failure_redacts_token(cli: Any, home: Path, fake_packages: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_BOOTSTRAP_EXIT", "3")
    result = cli("init")
    assert result.exit_code == ExitCode.INFRA_OR_CONFIG
    assert "demo bootstrap, token ***" in result.stderr
    assert "bct_bootstrap" not in result.stdout + result.stderr


@pytest.mark.req("FR-48")
def test_init_and_up_without_api_package_are_blocked(cli: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bugclone_cli.runtime.module_available", lambda name: False)
    for args in (("init",), ("up",)):
        result = cli(*args)
        assert result.exit_code == ExitCode.INFRA_OR_CONFIG
        assert "not installed" in result.stderr
        assert "uv sync --all-packages" in result.stderr


@pytest.mark.req("FR-48", "FT-27", "FR-46")
def test_up_status_down_lite(cli: Any, home: Path, fake_packages: Path, as_json: Any) -> None:
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    try:
        up = cli("--api-url", url, "up", "--timeout", "60", "--json")
        assert up.exit_code == 0, up.stdout + up.stderr
        data = as_json(up)
        assert data["readiness"]["ready"] is True
        running = {s["service"]: s for s in data["services"]}
        assert running["api"]["running"] and running["worker"]["running"]
        assert (home / "logs" / "api.pid").is_file() and (home / "logs" / "api.log").is_file()

        again = cli("--api-url", url, "up", "--json")
        assert again.exit_code == 0
        assert "already running" in again.stderr

        status = cli("--api-url", url, "status", "--json")
        assert status.exit_code == 0
        assert as_json(status)["readiness"]["ready"] is True
    finally:
        down = cli("--api-url", url, "down", "--json")
    assert down.exit_code == 0, down.stderr
    actions = {s["service"]: s["action"] for s in as_json(down)["services"]}
    assert actions == {"api": "stopped", "worker": "stopped"}
    assert not (home / "logs" / "api.pid").exists()
    assert not runtime.port_in_use("127.0.0.1", port)
    stopped = cli("--api-url", url, "status")
    assert stopped.exit_code == ExitCode.INFRA_OR_CONFIG


@pytest.mark.req("FR-48")
def test_up_refuses_busy_port(cli: Any, home: Path, fake_packages: Path) -> None:
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        result = cli("--api-url", f"http://127.0.0.1:{port}", "up", "--api-only")
    assert result.exit_code == ExitCode.INFRA_OR_CONFIG
    assert "already in use" in result.stderr
    assert not (home / "logs" / "api.pid").exists()


@pytest.mark.req("FR-48", "NFR-25")
def test_down_never_kills_recycled_pid(cli: Any, home: Path, as_json: Any) -> None:
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        runtime.write_record(
            home,
            runtime.PidRecord(name="api", pid=proc.pid, started_at="", marker="not-the-same-process", argv=[]),
        )
        result = cli("down", "--json")
        actions = {s["service"]: s["action"] for s in as_json(result)["services"]}
        assert actions["api"] == "stale_pid_file_removed"
        assert proc.poll() is None  # the unrelated process is still alive
    finally:
        proc.kill()
        proc.wait(timeout=10)


@pytest.mark.req("FR-48")
def test_compose_mode_without_compose_file(cli: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(runtime, "docker_compose_available", lambda: (True, "2.40.0"))
    result = cli("up", "--compose")
    assert result.exit_code == ExitCode.INFRA_OR_CONFIG
    assert "compose file not found" in result.stderr
    monkeypatch.setattr(runtime, "docker_compose_available", lambda: (False, "docker CLI not found on PATH"))
    assert "docker CLI not found" in cli("down", "--compose").stderr


@pytest.mark.req("NFR-01")
@pytest.mark.parametrize(
    ("threads", "memory", "status", "phrase"),
    [
        (2, 8 * 1024**3, "experimental", "below the small profile"),
        (4, 16 * 1024**3, "supported", "meets the small profile, below the NFR-01 reference profile"),
        (8, 32 * 1024**3, "supported", "meets the NFR-01 reference profile"),
        (None, None, "experimental", "could not be determined"),
    ],
)
def test_doctor_checks_cpu_and_memory_against_nfr01(
    threads: int | None, memory: int | None, status: str, phrase: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor_mod, "cpu_threads", lambda: threads)
    monkeypatch.setattr(doctor_mod, "memory_bytes", lambda: memory)
    checks = {c.component: c for c in doctor_mod.check_host_resources()}
    assert set(checks) == {"cpu", "memory"}
    for check in checks.values():
        assert check.level.value == status
        assert phrase in check.detail
        assert not check.required  # a small host is a warning, never a failed doctor run
        assert check.facts["reference_profile"] == {
            "os": "Linux",
            "cpu_threads": 8,
            "memory_bytes": 32 * 1024**3,
            "free_disk_bytes": 100 * 10**9,
        }
        if status == "experimental":
            assert check.remediation


@pytest.mark.req("NFR-01")
@pytest.mark.parametrize(
    ("free", "level", "phrase"),
    [
        (150 * 10**9, "supported", "meets the NFR-01 reference profile (100 GB free disk)"),
        (60 * 10**9, "supported", "below the NFR-01 reference profile (100 GB free disk)"),
        (10 * 1024**3, "experimental", "below the NFR-01 reference profile (100 GB free disk)"),
        (1 * 1024**3, "blocked", "below the NFR-01 reference profile (100 GB free disk)"),
    ],
)
def test_doctor_compares_free_disk_with_the_nfr01_reference(
    free: int, level: str, phrase: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = types.SimpleNamespace(total=2 * free + 1, used=free, free=free)
    monkeypatch.setattr(doctor_mod.shutil, "disk_usage", lambda path: usage)
    check = doctor_mod.check_disk(tmp_path)
    assert check.level.value == level
    assert phrase in check.detail
    assert check.facts["free_bytes"] == free
    assert check.facts["reference_free_disk_bytes"] == 100 * 10**9


@pytest.mark.req("NFR-01")
@pytest.mark.parametrize(
    ("answer", "cpu", "memory"),
    [
        ((0, "4 16766996480"), ("supported", "meets the small profile"), ("experimental", "below the small profile")),
        ((0, "8 34359738368"), ("supported", "meets the NFR-01"), ("supported", "meets the NFR-01")),
        ((0, "2 8589934592"), ("experimental", "below the small profile"), ("experimental", "below the small")),
        ((1, ""), ("experimental", "could not be determined"), ("experimental", "could not be determined")),
    ],
)
def test_doctor_checks_docker_vm_limits_against_nfr01(
    answer: tuple[int, str], cpu: tuple[str, str], memory: tuple[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    checks = {c.component: c for c in doctor_mod.check_docker_resources(fake_runner({"docker info": answer}), True)}
    assert set(checks) == {"docker-cpu", "docker-memory"}
    for check, (level, phrase) in ((checks["docker-cpu"], cpu), (checks["docker-memory"], memory)):
        assert check.level.value == level
        assert phrase in check.detail
        assert "Docker" in check.detail
        assert not check.required
        if level == "experimental":
            assert check.remediation
    if answer[0] == 0:
        threads, mem = (int(v) for v in answer[1].split())
        assert checks["docker-cpu"].facts["docker_cpu_threads"] == threads
        assert checks["docker-memory"].facts["docker_memory_bytes"] == mem


@pytest.mark.req("NFR-01")
def test_doctor_skips_docker_vm_limits_without_an_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    assert doctor_mod.check_docker_resources(fake_runner({}), False) == []
