# SPDX-License-Identifier: Apache-2.0
"""``python -m bugclone_discovery`` (BD-20/21/22, DT-16/18)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from bugclone_discovery.__main__ import main

REPO = Path(__file__).resolve().parents[3]
WAREHOUSE = REPO / "examples" / "warehouse-crm"
TRUTH = Path(__file__).resolve().parent / "data" / "warehouse-crm.ground-truth.json"


@pytest.mark.req("BD-02", "BD-20")
def test_model_command_prints_the_capability_model(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["model", str(WAREHOUSE)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["name"] == "warehouse-crm"
    assert len(data["operations"]) == 13
    assert {i["id"] for i in data["invariants"]} >= {"allocation-lte-order-v1", "shipped-lte-order-v1"}


@pytest.mark.req("BD-22", "DT-18")
def test_bench_command_scores_the_inprocess_replica(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["bench", str(WAREHOUSE), "--truth", str(TRUTH), "--inprocess", "--seed", "3"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["score"]["precision"] == 1.0
    assert summary["score"]["recall"] == 1.0
    assert summary["stop_reason"] == "completed"


@pytest.mark.req("BD-22", "DT-17")
def test_bench_without_a_replica_is_an_explicit_unsupported_result(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import shutil

    other = tmp_path / "other-demo"
    shutil.copytree(WAREHOUSE, other, ignore=shutil.ignore_patterns("__pycache__"))
    manifest = other / "bugclone.app.yaml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace("name: warehouse-crm", "name: other-demo"), encoding="utf-8"
    )
    assert main(["bench", str(other), "--truth", str(TRUTH), "--inprocess"]) == 2
    assert "remediation" in capsys.readouterr().err


@pytest.mark.req("BD-21", "DT-16")
def test_schedules_tick_runs_against_the_home_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from bugclone_api.db import Database, init_db
    from bugclone_api.settings import Settings

    home = tmp_path / "bugclone-home"
    monkeypatch.setenv("BUGCLONE_HOME", str(home))
    settings = Settings(home=home)
    home.mkdir(parents=True, exist_ok=True)

    async def migrate() -> None:
        database = Database(settings.resolved_database_url())
        try:
            await init_db(database.engine)
        finally:
            await database.dispose()

    asyncio.run(migrate())
    assert main(["schedules", "tick", "--home", str(home)]) == 0
    assert json.loads(capsys.readouterr().out) == {"started_campaigns": []}
