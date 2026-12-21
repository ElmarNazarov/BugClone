# SPDX-License-Identifier: Apache-2.0
"""Model provider implementations (all over httpx; no vendor SDKs)."""

from bugclone_llm.providers.anthropic import AnthropicProvider
from bugclone_llm.providers.base import BaseProvider, RawCompletion, classify_http_error
from bugclone_llm.providers.mock import MockProvider, MockRule, load_rule_plugins, rule_factory
from bugclone_llm.providers.ollama import OllamaProvider
from bugclone_llm.providers.openai import OpenAICompatibleProvider, OpenAIProvider
from bugclone_llm.providers.recording import RecordingProvider

__all__ = [
    "AnthropicProvider",
    "BaseProvider",
    "MockProvider",
    "MockRule",
    "OllamaProvider",
    "OpenAICompatibleProvider",
    "OpenAIProvider",
    "RawCompletion",
    "RecordingProvider",
    "classify_http_error",
    "load_rule_plugins",
    "rule_factory",
]
