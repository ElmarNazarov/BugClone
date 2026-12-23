# SPDX-License-Identifier: Apache-2.0
"""Tunables of the local durable executor (Master §7.5, §19.4; NFR-12, NFR-13).

Defaults follow the specification: activity heartbeats every ~15 s, a 30-minute workflow budget
(`Budgets.wall_seconds`), cleanup within 60 s of a terminal state and an orphan reaper every 5 minutes.
Every value can be overridden with ``BUGCLONE_ORCHESTRATOR_<NAME>`` environment variables.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from typing import Any

ENV_PREFIX = "BUGCLONE_ORCHESTRATOR_"


@dataclass(frozen=True)
class OrchestratorConfig:
    pool_id: str = "local"
    concurrency: int = 2
    poll_interval_s: float = 1.0
    heartbeat_interval_s: float = 15.0
    run_lease_s: float = 60.0
    activity_lease_s: float = 120.0
    outbox_lease_s: float = 300.0
    outbox_batch: int = 10
    reaper_interval_s: float = 300.0
    schedule_interval_s: float = 60.0  # discovery schedule tick (cron is minute-grained)
    cleanup_timeout_s: float = 60.0
    max_run_retries: int = 3
    retry_base_s: float = 5.0
    retry_max_s: float = 300.0
    max_synthesis_candidates: int = 3
    max_consecutive_infra: int = 3
    infra_retries: int = 2
    execution_timeout_ms: int = 120_000
    analysis_llm_calls: int = 0  # model calls of the optional analysis roles (0 = deterministic analysis)
    approval_ttl_s: int | None = None
    metrics_port: int | None = None
    metrics_host: str = "127.0.0.1"
    # Device runs (FP-18..20): owner-provided builds live under this root on the device host
    # (default {home}/device-builds); plans name them by relative path and digest.
    device_builds_dir: str | None = None
    device_boot_timeout_s: float = 900.0
    device_install_timeout_s: float = 600.0
    device_xcuitest_timeout_s: float = 1800.0

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **overrides: Any) -> OrchestratorConfig:
        source = os.environ if env is None else env
        values: dict[str, Any] = {}
        for field in fields(cls):
            raw = source.get(ENV_PREFIX + field.name.upper())
            if raw is None or raw == "":
                continue
            values[field.name] = _coerce(field.type, raw, field.name)
        config = cls(**values)
        clean = {k: v for k, v in overrides.items() if v is not None}
        return replace(config, **clean) if clean else config

    def retry_delay(self, attempt: int) -> float:
        """Exponential backoff (``retry_base_s * 2**(attempt-1)``) capped at ``retry_max_s``."""
        return float(min(self.retry_max_s, self.retry_base_s * (2 ** max(0, attempt - 1))))


def _coerce(annotation: Any, raw: str, name: str) -> Any:
    text = str(annotation)
    try:
        if "int" in text and "float" not in text:
            return int(raw)
        if "float" in text:
            return float(raw)
    except ValueError as exc:
        raise ValueError(f"{ENV_PREFIX}{name.upper()} must be a number") from exc
    return raw
