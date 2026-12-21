# SPDX-License-Identifier: Apache-2.0
"""EngineClient transport behaviour against a scripted stand-in process, and engine discovery."""

from __future__ import annotations

import asyncio
import errno
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from bugclone_domain.enums import EngineErrorCode, ErrorCode
from bugclone_domain.errors import BackendUnavailableError
from bugclone_engine import client as client_mod
from bugclone_engine.client import (
    ENV_ENGINE_BIN,
    ENV_ENGINE_IMAGE,
    EngineCallError,
    EngineClient,
    find_engine_binary,
    resolve_engine_command,
)

FAKE_ENGINE = r"""
import json
import os
import sys
import time

mode = sys.argv[1]
marker = sys.argv[2]
for line in sys.stdin:
    req = json.loads(line)
    rid = req["request_id"]
    if mode == "crash-once" and not os.path.exists(marker):
        open(marker, "w").close()
        sys.stderr.write("engine panicked at crates/x.rs:1\n")
        sys.stderr.flush()
        os._exit(101)
    if mode == "always-crash":
        sys.stderr.write("fatal: engine panicked\n")
        sys.stderr.flush()
        os._exit(101)
    if mode == "hang":
        time.sleep(60)
    if mode == "wrong-id":
        rid = "someone-else"
    if mode == "garbage":
        sys.stdout.write("this is not json\n")
        sys.stdout.flush()
        continue
    if req["operation"] == "fail":
        resp = {"request_id": rid, "ok": False, "result": None, "engine_version": "0.0.0",
                "error": {"code": req["input"]["code"], "message": "synthetic failure", "details": {"table": "t"}}}
    else:
        resp = {"request_id": rid, "ok": True, "error": None, "engine_version": "0.0.0",
                "result": {"echo": req["input"], "pid": os.getpid(), "protocol": req["protocol_version"],
                           "operation": req["operation"]}}
    sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
    sys.stdout.flush()
"""


MakeClient = Callable[..., EngineClient]


@pytest.fixture
def fake(tmp_path: Path) -> MakeClient:
    script = tmp_path / "fake_engine.py"
    script.write_text(FAKE_ENGINE, encoding="utf-8")

    def make(mode: str, timeout_s: float = 10.0) -> EngineClient:
        return EngineClient.from_command([sys.executable, str(script), mode, str(tmp_path / "marker")], timeout_s)

    return make


@pytest.mark.req("FR-31")
async def test_round_trip_preserves_payload_and_protocol(fake: MakeClient) -> None:
    payload = {"text": "Zo\u00eb \u2013 \u6771\u4eac \U0001f680 \u2028", "n": 2**63 - 1, "nested": {"a": [None, True]}}
    async with fake("echo") as engine:
        result = await engine.call("graph.validate", payload)
        assert result["echo"] == payload
        assert result["protocol"] == "bugclone.engine.v1"
        assert result["operation"] == "graph.validate"
        second = await engine.call("graph.scc", {})
        assert second["pid"] == result["pid"], "one long-lived process serves consecutive calls"


@pytest.mark.req("FR-31")
async def test_concurrent_calls_are_serialized(fake: MakeClient) -> None:
    async with fake("echo") as engine:
        results = await asyncio.gather(*(engine.call("graph.scc", {"i": i}) for i in range(20)))
    assert [r["echo"]["i"] for r in results] == list(range(20))


@pytest.mark.req("FR-31", "T-11")
@pytest.mark.reliability
async def test_crashed_engine_is_restarted_once(fake: MakeClient) -> None:
    async with fake("crash-once") as engine:
        result = await engine.call("graph.scc", {"x": 1})
        assert result["echo"] == {"x": 1}
        assert engine.restarts == 1


@pytest.mark.req("FR-31", "T-11")
@pytest.mark.reliability
async def test_repeated_crash_raises_engine_error_with_stderr_tail(fake: MakeClient) -> None:
    async with fake("always-crash") as engine:
        with pytest.raises(EngineCallError) as info:
            await engine.call("graph.scc", {})
    err = info.value
    assert err.code is EngineErrorCode.ENGINE_ERROR
    assert err.details["exit_code"] == 101
    assert "engine panicked" in err.details["stderr_tail"]
    assert err.error_code is ErrorCode.ENGINE_ERROR


@pytest.mark.req("FR-31", "T-11")
@pytest.mark.reliability
async def test_timeout_kills_engine_and_raises_budget(fake: MakeClient) -> None:
    async with fake("hang", timeout_s=0.5) as engine:
        pid = engine.pid
        with pytest.raises(EngineCallError) as info:
            await engine.call("graph.validate", {})
        assert info.value.code is EngineErrorCode.BUDGET
        assert info.value.error_code is ErrorCode.BUDGET_EXHAUSTED
        assert engine.pid is None and pid is not None


@pytest.mark.req("FR-31")
async def test_mismatched_request_id_is_rejected(fake: MakeClient) -> None:
    async with fake("wrong-id") as engine:
        with pytest.raises(EngineCallError, match="does not match"):
            await engine.call("graph.scc", {})


@pytest.mark.req("FR-31")
async def test_malformed_response_is_rejected(fake: MakeClient) -> None:
    async with fake("garbage") as engine:
        with pytest.raises(EngineCallError, match="malformed"):
            await engine.call("graph.scc", {})


@pytest.mark.req("FR-31", "T-07")
@pytest.mark.parametrize(
    ("code", "platform_code"),
    [
        ("SCHEMA_MISMATCH", ErrorCode.SCHEMA_MISMATCH),
        ("UNSUPPORTED_CONSTRAINT", ErrorCode.UNSUPPORTED_CONSTRAINT),
        ("BUDGET", ErrorCode.BUDGET_EXHAUSTED),
        ("INVALID_INPUT", ErrorCode.VALIDATION_FAILED),
        ("ENGINE_ERROR", ErrorCode.ENGINE_ERROR),
    ],
)
async def test_engine_errors_map_to_typed_exceptions(fake: MakeClient, code: str, platform_code: ErrorCode) -> None:
    async with fake("echo") as engine:
        with pytest.raises(EngineCallError) as info:
            await engine.call("fail", {"code": code})
    err = info.value
    assert err.code == EngineErrorCode(code)
    assert err.message == "synthetic failure"
    assert err.details == {"operation": "fail", "table": "t"}
    converted = err.to_bugclone_error()
    assert converted.code == platform_code
    assert converted.details["engine_code"] == code


@pytest.mark.req("FR-31")
async def test_close_is_idempotent_and_restart_on_demand(fake: MakeClient) -> None:
    engine = fake("echo")
    await engine.close()
    first = (await engine.call("graph.scc", {}))["pid"]
    await engine.close()
    await engine.close()
    second = (await engine.call("graph.scc", {}))["pid"]
    assert first != second
    await engine.close()


def test_invalid_construction_is_rejected() -> None:
    with pytest.raises(ValueError, match="timeout_s"):
        EngineClient(timeout_s=0)
    with pytest.raises(ValueError, match="argv"):
        EngineClient.from_command([])


# ------------------------------------------------------------------------------ discovery


@pytest.mark.req("FR-31")
def test_env_binary_takes_precedence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    binary = tmp_path / "engine-bin"
    binary.write_bytes(b"")
    monkeypatch.setenv(ENV_ENGINE_BIN, str(binary))
    monkeypatch.setenv(ENV_ENGINE_IMAGE, "bugclone/engine:dev")
    assert find_engine_binary() == str(binary)
    assert resolve_engine_command() == [str(binary), "serve"]
    assert resolve_engine_command("explicit") == ["explicit", "serve"]


@pytest.mark.req("FR-31")
def test_env_binary_pointing_nowhere_is_backend_unavailable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(ENV_ENGINE_BIN, str(tmp_path / "missing"))
    with pytest.raises(BackendUnavailableError) as info:
        find_engine_binary()
    assert info.value.details["remediation"] == "just build-engine"
    assert str(tmp_path) not in info.value.message


@pytest.mark.req("FR-31")
def test_release_build_preferred_over_debug_then_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    release = tmp_path / "release" / client_mod.BINARY_NAME
    debug = tmp_path / "debug" / client_mod.BINARY_NAME
    monkeypatch.delenv(ENV_ENGINE_BIN, raising=False)
    monkeypatch.setattr(client_mod, "_candidate_binaries", lambda: iter([release, debug]))
    monkeypatch.setattr("bugclone_engine.client.shutil.which", lambda name: "/usr/bin/bugclone-engine")
    assert find_engine_binary() == "/usr/bin/bugclone-engine"
    debug.parent.mkdir()
    debug.write_bytes(b"")
    assert find_engine_binary() == str(debug)
    release.parent.mkdir()
    release.write_bytes(b"")
    assert find_engine_binary() == str(release)


@pytest.mark.req("FR-31")
def test_candidates_cover_workspace_and_cargo_target_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CARGO_TARGET_DIR", str(tmp_path))
    candidates = list(client_mod._candidate_binaries())
    assert candidates.index(tmp_path / "release" / client_mod.BINARY_NAME) < candidates.index(
        tmp_path / "debug" / client_mod.BINARY_NAME
    )
    workspace = [c for c in candidates if c.parts[-4:-2] == ("engine-rs", "target")]
    assert [c.parts[-2] for c in workspace][:1] == ["release"]


@pytest.mark.req("FR-31")
def test_missing_binary_reports_remediation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_ENGINE_BIN, raising=False)
    monkeypatch.delenv(ENV_ENGINE_IMAGE, raising=False)
    monkeypatch.setattr(client_mod, "_candidate_binaries", lambda: iter([]))
    monkeypatch.setattr("bugclone_engine.client.shutil.which", lambda name: None)
    with pytest.raises(BackendUnavailableError) as info:
        resolve_engine_command()
    assert info.value.code == ErrorCode.BACKEND_UNAVAILABLE
    assert info.value.details["remediation"] == "just build-engine"


@pytest.mark.req("FR-31", "T-05")
@pytest.mark.security
def test_container_mode_is_locked_down(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_ENGINE_BIN, raising=False)
    monkeypatch.setenv(ENV_ENGINE_IMAGE, "bugclone/engine:dev")
    monkeypatch.setattr("bugclone_engine.client.shutil.which", lambda name: "/usr/bin/docker")
    argv = resolve_engine_command()
    assert argv[:4] == ["/usr/bin/docker", "run", "--rm", "-i"]
    assert argv[-2:] == ["bugclone/engine:dev", "serve"]
    joined = " ".join(argv)
    for flag in ("--network none", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges:true"):
        assert flag in joined
    assert "--privileged" not in argv and "-v" not in argv


@pytest.mark.req("FR-31")
def test_container_mode_without_docker_is_backend_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_ENGINE_BIN, raising=False)
    monkeypatch.setenv(ENV_ENGINE_IMAGE, "bugclone/engine:dev")
    monkeypatch.setattr("bugclone_engine.client.shutil.which", lambda name: None)
    with pytest.raises(BackendUnavailableError, match="docker"):
        resolve_engine_command()


class _AppControlBlocked(OSError):
    winerror = 4551


@pytest.mark.req("FR-31")
def test_spawn_errors_are_typed() -> None:
    blocked = _AppControlBlocked(errno.EACCES, "blocked")
    err = client_mod._spawn_error("/opt/bugclone-engine", blocked)
    assert "Smart App Control" in err.message
    assert ENV_ENGINE_IMAGE in err.details["remediation"]
    generic = client_mod._spawn_error("/opt/bugclone-engine", OSError(errno.ENOENT, "missing"))
    assert generic.details == {"program": "bugclone-engine", "errno": errno.ENOENT, "remediation": "just build-engine"}


@pytest.mark.req("FR-31")
async def test_unstartable_program_raises_backend_unavailable(tmp_path: Path) -> None:
    engine = EngineClient.from_command([str(tmp_path / "does-not-exist"), "serve"])
    with pytest.raises(BackendUnavailableError):
        await engine.call("engine.info", {})
