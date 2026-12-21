# SPDX-License-Identifier: Apache-2.0
"""BugClone model providers and the guarded structured caller.

Public API (guide §6)::

    ProviderConfig, get_provider(config) -> ModelProvider
    MockProvider (deterministic rule-based / replay provider, CI default)
    StructuredCaller(provider, *, policy, case_allows_external, approved_external).call(request, schema, budget)

The LLM is never the judge (§8.1): results feed planners and reviewers, verdicts come from the oracle.
"""

from bugclone_llm.config import ProviderConfig, config_from_env, locality_for_url, provider_locality
from bugclone_llm.errors import ModelError, StructuredCallError, raise_for_result
from bugclone_llm.factory import get_provider, provider_from_env
from bugclone_llm.fingerprint import estimate_tokens, request_fingerprint
from bugclone_llm.providers import (
    AnthropicProvider,
    MockProvider,
    MockRule,
    OllamaProvider,
    OpenAICompatibleProvider,
    OpenAIProvider,
    RecordingProvider,
    rule_factory,
)
from bugclone_llm.scanner import (
    PRIVACY_REMEDIATION,
    DefaultEgressScanner,
    EgressFinding,
    EgressScanner,
    PrivacyScannerUnavailableError,
    combine_scanners,
    json_literals,
    privacy_scanner,
    scanner_from_privacy,
    with_decoded_json,
)
from bugclone_llm.schema_tools import is_strict_compatible, minimal_instance, validation_errors
from bugclone_llm.structured import EgressDecision, StructuredCaller, egress_decision

__all__ = [
    "PRIVACY_REMEDIATION",
    "AnthropicProvider",
    "DefaultEgressScanner",
    "EgressDecision",
    "EgressFinding",
    "EgressScanner",
    "MockProvider",
    "MockRule",
    "ModelError",
    "OllamaProvider",
    "OpenAICompatibleProvider",
    "OpenAIProvider",
    "PrivacyScannerUnavailableError",
    "ProviderConfig",
    "RecordingProvider",
    "StructuredCallError",
    "StructuredCaller",
    "combine_scanners",
    "config_from_env",
    "egress_decision",
    "estimate_tokens",
    "get_provider",
    "is_strict_compatible",
    "json_literals",
    "locality_for_url",
    "minimal_instance",
    "privacy_scanner",
    "provider_from_env",
    "provider_locality",
    "raise_for_result",
    "request_fingerprint",
    "rule_factory",
    "scanner_from_privacy",
    "validation_errors",
    "with_decoded_json",
]
