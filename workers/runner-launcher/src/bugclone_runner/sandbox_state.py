# SPDX-License-Identifier: Apache-2.0
"""Per-sandbox state persisted in ``{BUGCLONE_HOME}/sandboxes/<runtime_id>/state.json``.

The record lets a restarted launcher resume, execute and clean up a sandbox (NFR-12/13). It contains
no secret values: injected env values are re-derived (see :mod:`bugclone_runner.envs`).
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from bugclone_domain.enums import SandboxState
from bugclone_domain.errors import NotFoundError
from bugclone_domain.models.app import LaunchManifest, LeaseToken

STATE_FILE = "state.json"
COMPOSE_FILE = "compose.yaml"
TOMBSTONE_FILE = "cleanup.json"


class FaultProxyState(BaseModel):
    """A placed FP-14 fault proxy (enough to fetch its events and to restore the target after a restart)."""

    service: str
    container: str
    port: int
    origin_alias: str
    aliases: list[str] = Field(default_factory=list, description="Target's aliases before the proxy took its name")
    readdressed: bool = Field(default=False, description="The target got a new address when it was re-attached")
    profile: dict[str, Any] = Field(description="The approved domain FaultProfile (JSON)")
    fingerprint: str


class SandboxRecord(BaseModel):
    runtime_id: str
    run_id: str
    project_id: str
    executor_id: str
    backend: str = "docker"
    manifest: LaunchManifest
    lease: LeaseToken | None = None
    status: SandboxState = SandboxState.PROVISIONING
    created_at: datetime
    expires_at: datetime
    project_name: str
    network_name: str
    endpoints: dict[str, str] = Field(default_factory=dict)
    built_images: dict[str, str] = Field(default_factory=dict)
    health: dict[str, Any] = Field(default_factory=dict)
    exec_seq: int = 0
    notes: list[str] = Field(default_factory=list)
    fault_proxies: dict[str, FaultProxyState] = Field(default_factory=dict)
    #: Last attempt number sent to the sandbox's fault proxies (never reused inside one sandbox).
    fault_attempt: int = 0
    #: Hardened profile: the sandbox subnet and the static service addresses resolved via /etc/hosts.
    subnet: str | None = None
    static_hosts: dict[str, str] = Field(default_factory=dict)


def sandboxes_root(home: Path) -> Path:
    return home / "sandboxes"


def sandbox_dir(home: Path, runtime_id: str) -> Path:
    if not runtime_id or any(c in runtime_id for c in "/\\.:") or len(runtime_id) > 64:
        raise NotFoundError("unknown runtime")
    return sandboxes_root(home) / runtime_id


def write_record(home: Path, record: SandboxRecord) -> None:
    directory = sandbox_dir(home, record.runtime_id)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / STATE_FILE
    tmp = directory / (STATE_FILE + ".tmp")
    tmp.write_text(record.model_dump_json(indent=2), encoding="utf-8")
    os.replace(tmp, target)


def read_record(home: Path, runtime_id: str) -> SandboxRecord:
    path = sandbox_dir(home, runtime_id) / STATE_FILE
    if not path.is_file():
        raise NotFoundError("unknown runtime", details={"runtime_id": runtime_id})
    return SandboxRecord.model_validate_json(path.read_text(encoding="utf-8"))


def list_records(home: Path) -> list[SandboxRecord]:
    root = sandboxes_root(home)
    if not root.is_dir():
        return []
    out: list[SandboxRecord] = []
    for entry in sorted(root.iterdir()):
        state = entry / STATE_FILE
        if entry.is_dir() and state.is_file():
            try:
                out.append(SandboxRecord.model_validate_json(state.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
    return out


def write_tombstone(directory: Path, payload: dict[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / TOMBSTONE_FILE).write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
