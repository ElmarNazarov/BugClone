# SPDX-License-Identifier: Apache-2.0
"""Deterministic mock / replay provider (CI default, no network egress).

Resolution order for a request:

1. **Replay**: a recorded fixture whose ``request_hash`` equals the request fingerprint
   (:func:`bugclone_llm.fingerprint.request_fingerprint`). Fixtures come from an in-memory mapping
   and/or a directory of ``*.json`` files (``{"request_hash", "response" | "error", "usage"}``).
2. **Rules**: deterministic rule callables ``rule(request, schema) -> dict | None`` (first non-None
   wins). Packages contribute rules through the ``bugclone.llm.mock_rules`` entry-point group
   (only distributions named ``bugclone-*`` are loaded).
3. **Fallback**: ``replay_only`` -> ``unavailable``; otherwise a deterministic minimal instance of
   the schema.

Outputs are validated against the schema exactly like real providers.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping, Sequence
from importlib import metadata
from pathlib import Path
from typing import Any

from bugclone_domain.canonical import canonical_json
from bugclone_domain.enums import ModelErrorClass, ProviderLocality
from bugclone_domain.models.llm import (
    BudgetLease,
    ModelCapabilities,
    ModelUsage,
    SanitizedModelRequest,
    StructuredModelResult,
)
from bugclone_llm.budget import lease_expired
from bugclone_llm.config import DEFAULT_MOCK_MODEL
from bugclone_llm.errors import ModelError
from bugclone_llm.fingerprint import estimate_tokens, request_fingerprint
from bugclone_llm.schema_tools import check_schema, minimal_instance, validation_errors

logger = logging.getLogger("bugclone.llm.mock")

MockRule = Callable[[SanitizedModelRequest, dict[str, Any]], dict[str, Any] | None]
MOCK_RULES_ENTRY_POINT = "bugclone.llm.mock_rules"
MAX_FIXTURE_BYTES = 4 * 1024 * 1024


def _strip(digest: str) -> str:
    return digest.split(":", 1)[1] if digest.startswith("sha256:") else digest


def load_fixture_dir(path: Path) -> dict[str, dict[str, Any]]:
    """Load replay fixtures (``*.json``) from ``path`` keyed by bare request hash."""
    fixtures: dict[str, dict[str, Any]] = {}
    if not path.is_dir():
        return fixtures
    for file in sorted(path.glob("*.json")):
        if file.stat().st_size > MAX_FIXTURE_BYTES:
            logger.warning("skipping oversized mock fixture %s", file.name)
            continue
        try:
            entry = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            logger.warning("skipping unreadable mock fixture %s", file.name)
            continue
        if isinstance(entry, dict) and isinstance(entry.get("request_hash"), str):
            fixtures[_strip(entry["request_hash"])] = entry
    return fixtures


def load_rule_plugins() -> list[MockRule]:
    """Rules published by installed ``bugclone-*`` distributions (entry point ``bugclone.llm.mock_rules``).

    An entry point may reference a rule callable or a sequence of rule callables.
    """
    rules: list[MockRule] = []
    for ep in sorted(metadata.entry_points(group=MOCK_RULES_ENTRY_POINT), key=lambda e: e.name):
        dist_name = (ep.dist.name if ep.dist is not None else "").lower().replace("_", "-")
        if not dist_name.startswith("bugclone-"):
            logger.warning("ignoring mock rule plugin %s from untrusted distribution", ep.name)
            continue
        try:
            loaded = ep.load()
        except Exception:  # a broken plugin must not break the CI default provider
            logger.warning("failed to load mock rule plugin %s", ep.name)
            continue
        if callable(loaded):
            candidate = loaded() if getattr(loaded, "__bugclone_rule_factory__", False) else loaded
        else:
            candidate = loaded
        if callable(candidate):
            rules.append(candidate)
        elif isinstance(candidate, Iterable):
            rules.extend(r for r in candidate if callable(r))
    return rules


class MockProvider:
    """In-process deterministic provider. ``locality = mock``; nothing leaves the process."""

    kind = "mock"

    def __init__(
        self,
        *,
        model: str = DEFAULT_MOCK_MODEL,
        fixtures: Mapping[str, Mapping[str, Any]] | None = None,
        fixtures_dir: str | Path | None = None,
        rules: Sequence[MockRule] = (),
        replay_only: bool = False,
        supports_vision: bool = True,
        context_limit: int = 128_000,
    ) -> None:
        self.model = model
        self._fixtures: dict[str, dict[str, Any]] = {}
        if fixtures_dir is not None:
            self._fixtures.update(load_fixture_dir(Path(fixtures_dir)))
        for key, entry in (fixtures or {}).items():
            self._fixtures[_strip(key)] = dict(entry)
        self._rules = list(rules)
        self.replay_only = replay_only
        self._supports_vision = supports_vision
        self._context_limit = context_limit
        self.calls: list[str] = []  # request fingerprints, for test assertions / audit

    def add_fixture(
        self, request_hash: str, *, response: dict[str, Any] | None = None, error: str | None = None
    ) -> None:
        entry: dict[str, Any] = {"request_hash": request_hash}
        if response is not None:
            entry["response"] = response
        if error is not None:
            entry["error"] = {"error_class": error, "message": f"recorded {error}"}
        self._fixtures[_strip(request_hash)] = entry

    def add_rule(self, rule: MockRule) -> None:
        self._rules.append(rule)

    async def capabilities(self) -> ModelCapabilities:
        return ModelCapabilities(
            provider=self.kind,
            model_id=self.model,
            locality=ProviderLocality.MOCK,
            supports_vision=self._supports_vision,
            supports_structured_output=True,
            supports_tools=True,
            context_limit=self._context_limit,
            destination="in-process mock provider (no network egress)",
        )

    async def aclose(self) -> None:
        return None

    async def generate(
        self, request: SanitizedModelRequest, schema: dict[str, Any], budget: BudgetLease
    ) -> StructuredModelResult:
        check_schema(schema)
        prompt_hash = request_fingerprint(request, schema)
        self.calls.append(prompt_hash)

        def result(**kw: Any) -> StructuredModelResult:
            return StructuredModelResult(
                provider=self.kind,
                model=self.model,
                prompt_version=request.prompt_version,
                prompt_hash=prompt_hash,
                **kw,
            )

        if budget.calls_remaining <= 0 or lease_expired(budget):
            return result(ok=False, error_class=ModelErrorClass.QUOTA, error_message="budget lease exhausted")
        input_tokens = sum(estimate_tokens(m.content) for m in request.messages)
        try:
            data, usage = self._resolve(request, schema, prompt_hash, input_tokens)
        except ModelError as exc:
            return result(
                ok=False,
                error_class=exc.error_class,
                error_message=exc.message,
                usage=ModelUsage(input_tokens=input_tokens, output_tokens=0, estimated_cost_usd=0.0),
            )
        errors = validation_errors(schema, data)
        if errors:
            return result(
                ok=False,
                data=data,
                error_class=ModelErrorClass.INVALID_SCHEMA,
                error_message="output does not match schema: " + "; ".join(errors),
                usage=usage,
            )
        return result(ok=True, data=data, usage=usage)

    def _resolve(
        self, request: SanitizedModelRequest, schema: dict[str, Any], prompt_hash: str, input_tokens: int
    ) -> tuple[dict[str, Any], ModelUsage]:
        entry = self._fixtures.get(_strip(prompt_hash))
        if entry is not None:
            return self._from_fixture(entry, input_tokens)
        for rule in self._rules:
            produced = rule(request, schema)
            if produced is not None:
                return produced, self._usage(input_tokens, produced)
        if self.replay_only:
            raise ModelError(
                ModelErrorClass.UNAVAILABLE,
                "mock provider has no recorded fixture for this request (replay_only)",
                retryable=False,
                details={"request_hash": prompt_hash},
            )
        produced = minimal_instance(schema)
        if not isinstance(produced, dict):
            produced = {}
        return produced, self._usage(input_tokens, produced)

    def _from_fixture(self, entry: Mapping[str, Any], input_tokens: int) -> tuple[dict[str, Any], ModelUsage]:
        error = entry.get("error")
        if isinstance(error, Mapping):
            try:
                error_class = ModelErrorClass(str(error.get("error_class", "unavailable")))
            except ValueError:
                error_class = ModelErrorClass.UNAVAILABLE
            raise ModelError(error_class, str(error.get("message") or f"recorded {error_class.value}")[:300])
        response = entry.get("response")
        if not isinstance(response, dict):
            raise ModelError(ModelErrorClass.INVALID_SCHEMA, "recorded fixture has no JSON object response")
        usage_raw = entry.get("usage")
        if isinstance(usage_raw, Mapping):
            usage = ModelUsage(
                input_tokens=int(usage_raw.get("input_tokens", input_tokens)),
                output_tokens=int(usage_raw.get("output_tokens", 0)),
                estimated_cost_usd=0.0,
            )
        else:
            usage = self._usage(input_tokens, response)
        return dict(response), usage

    @staticmethod
    def _usage(input_tokens: int, output: Mapping[str, Any]) -> ModelUsage:
        return ModelUsage(
            input_tokens=input_tokens,
            output_tokens=estimate_tokens(canonical_json(output)),
            estimated_cost_usd=0.0,
            cost_is_estimate=False,
        )


def rule_factory(fn: Callable[[], Sequence[MockRule] | MockRule]) -> Callable[[], Sequence[MockRule] | MockRule]:
    """Mark an entry-point target as a factory that must be called to obtain the rules."""
    fn.__bugclone_rule_factory__ = True  # type: ignore[attr-defined]
    return fn
