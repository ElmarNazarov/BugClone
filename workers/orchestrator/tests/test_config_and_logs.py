# SPDX-License-Identifier: Apache-2.0
"""Configuration from the environment, redacted structured logs and the capsule signing key."""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

import pytest

from bugclone_orchestrator.config import OrchestratorConfig
from bugclone_orchestrator.logs import configure_logging, get_logger
from bugclone_orchestrator.signing import key_path, public_key, signing_key


@pytest.mark.req("NFR-12")
def test_config_reads_prefixed_environment_and_overrides() -> None:
    env = {"BUGCLONE_ORCHESTRATOR_CONCURRENCY": "4", "BUGCLONE_ORCHESTRATOR_RETRY_BASE_S": "0.5"}
    config = OrchestratorConfig.from_env(env, poll_interval_s=0.2, concurrency=None)
    assert config.concurrency == 4 and config.retry_base_s == 0.5 and config.poll_interval_s == 0.2
    assert config.retry_delay(1) == 0.5 and config.retry_delay(3) == 2.0
    assert OrchestratorConfig(retry_base_s=100, retry_max_s=120).retry_delay(5) == 120
    with pytest.raises(ValueError, match="BUGCLONE_ORCHESTRATOR_CONCURRENCY"):
        OrchestratorConfig.from_env({"BUGCLONE_ORCHESTRATOR_CONCURRENCY": "many"})


@pytest.mark.req("NFR-16", "TH-13")
def test_structured_logs_are_json_and_redact_secrets() -> None:
    stream = io.StringIO()
    configure_logging("INFO", stream=stream)
    try:
        get_logger("test").info(
            "connecting with token ghp_abcdefghijklmnopqrstuvwxyz0123456789",
            extra={"run_id": "r1", "dsn": "postgresql://app:s3cret-pass@db:5432/x"},
        )
        line = stream.getvalue().strip().splitlines()[-1]
        record = json.loads(line)
        assert record["run_id"] == "r1" and record["level"] == "info"
        assert "ghp_abcdefghijklmnopqrstuvwxyz0123456789" not in line
        assert "s3cret-pass" not in line
    finally:
        logging.getLogger("bugclone_orchestrator").handlers.clear()


@pytest.mark.req("FR-29", "TH-11")
def test_signing_key_is_created_once_and_private(tmp_path: Path) -> None:
    first = signing_key(tmp_path)
    again = signing_key(tmp_path)
    assert key_path(tmp_path).is_file()
    pub = public_key(tmp_path)
    assert pub is not None and b"PUBLIC KEY" in pub
    assert first.key_id == again.key_id
