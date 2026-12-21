# SPDX-License-Identifier: Apache-2.0
"""Thin async wrapper around the ``docker`` CLI (argv lists, minimal environment, bounded output)."""

from __future__ import annotations

import json
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from bugclone_runner.proc import DEFAULT_MAX_OUTPUT, ProcResult, minimal_env, run_process


class DockerCLI:
    """Executes ``docker`` sub-commands. Replaceable in tests (only :meth:`run` is used by callers)."""

    def __init__(self, docker: str | None = None, *, env: Mapping[str, str] | None = None) -> None:
        self.docker = docker or shutil.which("docker") or "docker"
        self._env = dict(env) if env is not None else minimal_env()

    async def run(
        self,
        args: Sequence[str],
        *,
        input_bytes: bytes | None = None,
        timeout_s: float = 60.0,
        max_output: int = DEFAULT_MAX_OUTPUT,
    ) -> ProcResult:
        try:
            return await run_process(
                [self.docker, *args],
                input_bytes=input_bytes,
                timeout_s=timeout_s,
                env=self._env,
                max_output=max_output,
            )
        except FileNotFoundError:
            return ProcResult(
                argv=[self.docker, *args],
                returncode=127,
                stdout=b"",
                stderr=b"docker CLI not found",
                duration_ms=0,
            )

    async def compose(
        self,
        project: str,
        compose_file: Path | None,
        args: Sequence[str],
        *,
        input_bytes: bytes | None = None,
        timeout_s: float = 60.0,
        max_output: int = DEFAULT_MAX_OUTPUT,
    ) -> ProcResult:
        base = ["compose", "--project-name", project]
        if compose_file is not None:
            base += ["--file", str(compose_file), "--project-directory", str(compose_file.parent)]
        return await self.run([*base, *args], input_bytes=input_bytes, timeout_s=timeout_s, max_output=max_output)

    async def ids_by_label(self, kind: str, label_filter: str) -> list[str]:
        """Resource ids/names of ``kind`` (container|network|volume|image) matching ``label=...``."""
        if kind == "container":
            args = ["ps", "-a", "-q", "--no-trunc", "--filter", f"label={label_filter}"]
        elif kind == "network":
            args = ["network", "ls", "-q", "--no-trunc", "--filter", f"label={label_filter}"]
        elif kind == "volume":
            args = ["volume", "ls", "-q", "--filter", f"label={label_filter}"]
        elif kind == "image":
            args = ["image", "ls", "-q", "--no-trunc", "--filter", f"label={label_filter}"]
        else:
            raise ValueError(f"unknown resource kind {kind!r}")
        result = await self.run(args, timeout_s=30)
        if not result.ok:
            return []
        return [line.strip() for line in result.text().splitlines() if line.strip()]

    async def labels_of(self, kind: str, ident: str) -> dict[str, str]:
        if kind == "container":
            args = ["container", "inspect", "--format", "{{json .Config.Labels}}", ident]
        elif kind == "network":
            args = ["network", "inspect", "--format", "{{json .Labels}}", ident]
        elif kind == "volume":
            args = ["volume", "inspect", "--format", "{{json .Labels}}", ident]
        elif kind == "image":
            args = ["image", "inspect", "--format", "{{json .Config.Labels}}", ident]
        else:
            raise ValueError(f"unknown resource kind {kind!r}")
        result = await self.run(args, timeout_s=30)
        if not result.ok:
            return {}
        try:
            data: Any = json.loads(result.text().strip() or "null")
        except ValueError:
            return {}
        return {str(k): str(v) for k, v in (data or {}).items()}
