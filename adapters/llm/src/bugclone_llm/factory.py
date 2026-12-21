# SPDX-License-Identifier: Apache-2.0
"""Provider factory (guide §6: ``get_provider(config) -> ModelProvider``)."""

from __future__ import annotations

from collections.abc import Mapping

import httpx

from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.protocols import ModelProvider
from bugclone_llm.config import ProviderConfig, config_from_env
from bugclone_llm.providers.anthropic import AnthropicProvider
from bugclone_llm.providers.base import BaseProvider
from bugclone_llm.providers.mock import MockProvider, load_rule_plugins
from bugclone_llm.providers.ollama import OllamaProvider
from bugclone_llm.providers.openai import OpenAICompatibleProvider, OpenAIProvider

_HTTP_PROVIDERS: dict[str, type[BaseProvider]] = {
    "ollama": OllamaProvider,
    "openai_compatible": OpenAICompatibleProvider,
    "openai": OpenAIProvider,
    "anthropic": AnthropicProvider,
}


def get_provider(
    config: ProviderConfig,
    *,
    client: httpx.AsyncClient | None = None,
    environ: Mapping[str, str] | None = None,
    load_plugins: bool = True,
) -> ModelProvider:
    """Instantiate the configured provider. Never falls back to a different provider kind."""
    if config.kind == "mock":
        return MockProvider(
            model=config.model,
            fixtures_dir=config.fixtures_dir,
            replay_only=config.replay_only,
            rules=load_rule_plugins() if load_plugins else (),
            supports_vision=True if config.supports_vision is None else config.supports_vision,
            context_limit=config.context_limit or 128_000,
        )
    provider_cls = _HTTP_PROVIDERS.get(config.kind)
    if provider_cls is None:  # pragma: no cover - Literal type prevents this
        raise ValidationFailedError(f"unknown provider kind {config.kind!r}")
    return provider_cls(config, client=client, environ=environ)


def provider_from_env(environ: Mapping[str, str] | None = None) -> ModelProvider:
    """``get_provider(config_from_env())`` - the default is the mock provider (no egress)."""
    return get_provider(config_from_env(environ), environ=environ)
