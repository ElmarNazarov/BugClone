# SPDX-License-Identifier: Apache-2.0
"""Fixture recorder: wraps any provider and stores successful structured outputs as replay fixtures
for :class:`~bugclone_llm.providers.mock.MockProvider`.

Only the request hash, purpose, prompt version, the validated structured response and usage are
written. Prompts and attachments are never persisted (they may contain sanitized project data).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bugclone_domain.models.llm import BudgetLease, ModelCapabilities, SanitizedModelRequest, StructuredModelResult
from bugclone_domain.protocols import ModelProvider


class RecordingProvider:
    def __init__(self, inner: ModelProvider, fixtures_dir: str | Path) -> None:
        self.inner = inner
        self.fixtures_dir = Path(fixtures_dir)

    async def capabilities(self) -> ModelCapabilities:
        return await self.inner.capabilities()

    async def generate(
        self, request: SanitizedModelRequest, schema: dict[str, Any], budget: BudgetLease
    ) -> StructuredModelResult:
        result = await self.inner.generate(request, schema, budget)
        if result.ok and result.data is not None:
            self.fixtures_dir.mkdir(parents=True, exist_ok=True)
            entry = {
                "request_hash": result.prompt_hash,
                "purpose": request.purpose,
                "prompt_version": request.prompt_version,
                "recorded_from": {"provider": result.provider, "model": result.model},
                "response": result.data,
                "usage": result.usage.model_dump(mode="json"),
            }
            target = self.fixtures_dir / f"{result.prompt_hash.split(':', 1)[-1]}.json"
            tmp = target.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(entry, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
            )
            tmp.replace(target)
        return result

    async def aclose(self) -> None:
        close = getattr(self.inner, "aclose", None)
        if close is not None:
            await close()
