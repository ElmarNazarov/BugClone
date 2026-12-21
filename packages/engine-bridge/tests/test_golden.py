# SPDX-License-Identifier: Apache-2.0
"""Golden JSONL fixtures: generator in sync with the committed files, live engine replays them."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.enums import EngineErrorCode
from bugclone_engine import golden
from bugclone_engine.client import EngineCallError, EngineClient


@pytest.mark.req("FR-28", "T-07")
def test_committed_requests_match_generator(golden_path: Path) -> None:
    assert (golden_path / "requests.jsonl").read_text(encoding="utf-8") == golden.jsonl(golden.requests())


@pytest.mark.req("FR-32", "T-09")
def test_committed_hashes_match_domain_content_hash(golden_path: Path) -> None:
    committed = json.loads((golden_path / "hashes.json").read_text(encoding="utf-8"))
    assert committed == golden.hashes()


@pytest.mark.req("FR-28", "T-07")
def test_generator_cli_writes_identical_files(tmp_path: Path, golden_path: Path) -> None:
    assert golden.main(["--write", "--dir", str(tmp_path)]) == 0
    for name in ("requests.jsonl", "hashes.json"):
        assert (tmp_path / name).read_bytes() == (golden_path / name).read_bytes()


@pytest.mark.req("FR-28", "FR-29", "FR-30", "T-07", "T-09")
def test_engine_serve_reproduces_golden_bytes(engine_command: tuple[str, ...], golden_path: Path) -> None:
    requests = (golden_path / "requests.jsonl").read_bytes()
    proc = subprocess.run(list(engine_command), input=requests, capture_output=True, timeout=300, check=False)
    assert proc.returncode == 0
    assert proc.stdout == (golden_path / "responses.jsonl").read_bytes()


@pytest.mark.req("FR-28", "FR-29", "FR-30", "T-07")
async def test_client_replays_golden_requests(
    engine: EngineClient, golden_requests: list[dict[str, Any]], golden_responses: dict[str, dict[str, Any]]
) -> None:
    for req in golden_requests:
        if req.get("protocol_version", "bugclone.engine.v1") != "bugclone.engine.v1":
            continue  # the client always speaks the current protocol
        expected = golden_responses[req["request_id"]]
        if expected["ok"]:
            assert await engine.call(req["operation"], req.get("input", {})) == expected["result"], req["request_id"]
        else:
            with pytest.raises(EngineCallError) as info:
                await engine.call(req["operation"], req.get("input", {}))
            err = expected["error"]
            assert info.value.code == EngineErrorCode(err["code"]), req["request_id"]
            assert info.value.message == err["message"]
            assert info.value.details == {"operation": req["operation"], **err["details"]}
