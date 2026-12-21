# SPDX-License-Identifier: Apache-2.0
"""Model providers, egress scanning and the analysis roles' structured caller (FR-05, TH-05, T-10).

Every :class:`bugclone_llm.StructuredCaller` the worker builds (the analysis roles and the fix
proposer) scans its outgoing requests with :func:`egress_scanner`:
``bugclone_llm.privacy_scanner(canaries=..., sensitive_values=...)``, i.e. ``bugclone_privacy.scan_text``
plus the built-in detector, over the text and its decoded JSON literals, with the case's canaries and
sensitive values. A request with a canary, a secret or a sensitive value never reaches the provider.

The analysis roles are optional: ``OrchestratorConfig.analysis_llm_calls`` (default 0) caps the model
calls of one analysis; within the case budget (``max_llm_calls`` / ``max_tokens``) they disambiguate,
investigate and review the deterministic plan. They never decide a verdict. An external provider is
not used for analysis (no approval flow there); the analysis then stays deterministic and says so.
"""

from __future__ import annotations

import os
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from bugclone_domain.enums import ProviderLocality
from bugclone_domain.models.case import CaseSpec
from bugclone_domain.models.evidence import Observation
from bugclone_domain.models.llm import BudgetLease
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_domain.protocols import ModelProvider
from bugclone_orchestrator.logs import get_logger

log = get_logger("llm_roles")
ProviderFactory = Callable[[Any], ModelProvider]
MIN_SENSITIVE_CHARS = 4
_CANARY_FALLBACK = re.compile(r"bcx_canary_[A-Za-z0-9]{6,}")


def provider_environment(settings: Any, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """``BUGCLONE_LLM_*`` view of the settings (settings win; extras such as the fixtures dir stay)."""
    env = dict(os.environ if environ is None else environ)
    env["BUGCLONE_LLM_PROVIDER"] = str(getattr(settings, "llm_provider", None) or "mock")
    for attr, name in (
        ("llm_model", "BUGCLONE_LLM_MODEL"),
        ("llm_base_url", "BUGCLONE_LLM_BASE_URL"),
        ("llm_api_key_ref", "BUGCLONE_LLM_API_KEY_REF"),
    ):
        value = getattr(settings, attr, None)
        if value:
            env[name] = str(value)
    return env


def settings_provider(settings: Any) -> ModelProvider:
    """The provider configured in the settings (default: the deterministic mock provider, no egress)."""
    from bugclone_llm import config_from_env, get_provider

    env = provider_environment(settings)
    return get_provider(config_from_env(env), environ=env)


def egress_scanner(*, canaries: Iterable[str] = (), sensitive_values: Iterable[str] = ()) -> Any:
    """The pre-egress scanner of every structured caller of the worker (fails closed)."""
    import bugclone_llm

    canary_list = sorted({c for c in canaries if c})
    sensitive_list = sorted({v for v in sensitive_values if v and len(v) >= MIN_SENSITIVE_CHARS})
    factory = getattr(bugclone_llm, "privacy_scanner", None)
    if factory is not None:
        return factory(canaries=canary_list, sensitive_values=sensitive_list)
    # bugclone-llm before wave 4: the privacy scanner through the adapter (still fail-closed)
    from bugclone_privacy import scan_text

    return bugclone_llm.scanner_from_privacy(scan_text, canaries=canary_list, sensitive_values=sensitive_list)


def find_canaries(texts: Iterable[str]) -> list[str]:
    """Seeded ``bcx_canary_*`` values present in the case material (always scanned for anyway)."""
    try:
        from bugclone_privacy.canary import CANARY_PATTERN
    except ImportError:  # pragma: no cover - the workspace installs bugclone-privacy
        pattern = _CANARY_FALLBACK
    else:
        pattern = CANARY_PATTERN
    found: set[str] = set()
    for text in texts:
        found.update(pattern.findall(text or ""))
    return sorted(found)


def case_material(case: CaseSpec, observations: Iterable[Observation] = ()) -> list[str]:
    """The texts of a case an analysis prompt may quote (canary search input; never logged)."""
    texts = [case.title, case.description or ""]
    for predicate in (case.expected, case.observed):
        if predicate is not None:
            texts.append(predicate.text)
    for observation in observations:
        texts.append(observation.text_sanitized or "")
        if observation.data:
            texts.extend(str(v) for v in observation.data.values() if isinstance(v, str))
    return texts


@dataclass
class AnalysisRoles:
    """The caller and budget of one analysis, or the reason why the analysis stays deterministic."""

    caller: Any | None = None
    budget: BudgetLease | None = None
    warnings: list[str] = field(default_factory=list)
    _close: Callable[[], Awaitable[Any]] | None = None

    @property
    def calls(self) -> int:
        return int(self.caller.stats.calls) if self.caller is not None else 0

    def tokens(self) -> tuple[int, int]:
        if self.caller is None:
            return 0, 0
        usage = self.caller.stats.usage
        return int(usage.input_tokens), int(usage.output_tokens)

    async def aclose(self) -> None:
        if self._close is not None:
            close, self._close = self._close, None
            await close()


async def analysis_roles(
    ctx: Any,
    *,
    case: CaseSpec,
    policy: ProjectPolicy,
    observations: Iterable[Observation] = (),
    sensitive_values: Iterable[str] = (),
    calls_available: int | None = None,
    tokens_available: int | None = None,
    lease_id: str,
    provider_factory: ProviderFactory | None = None,
) -> AnalysisRoles:
    """Build the analysis roles' caller when the configuration and the budgets allow model calls."""
    cap = int(getattr(ctx.config, "analysis_llm_calls", 0) or 0)
    budgets = case.budgets
    calls = min(cap, budgets.max_llm_calls, calls_available if calls_available is not None else cap)
    tokens = min(budgets.max_tokens, tokens_available if tokens_available is not None else budgets.max_tokens)
    if cap <= 0:
        return AnalysisRoles()
    if calls <= 0 or tokens <= 0:
        return AnalysisRoles(warnings=["LLM roles skipped: the case budget allows no further model calls"])
    from bugclone_llm import StructuredCaller

    provider = (provider_factory or settings_provider)(ctx.settings)
    close = getattr(provider, "aclose", None)
    try:
        caps = await provider.capabilities()
        if caps.locality == ProviderLocality.REMOTE:
            if close is not None:
                await close()
            return AnalysisRoles(
                warnings=[
                    f"LLM roles skipped: the configured provider {caps.provider!r} is external; analysis prompts "
                    "are sent to local or mock providers only"
                ]
            )
        material = case_material(case, observations)
        caller = StructuredCaller(
            provider,
            policy=policy,
            case_allows_external=case.external_provider_allowed,
            approved_external=False,
            scanner=egress_scanner(canaries=find_canaries(material), sensitive_values=sensitive_values),
        )
    except BaseException:
        if close is not None:
            await close()
        raise
    lease = BudgetLease(lease_id=lease_id[:120], calls_remaining=calls, tokens_remaining=tokens)
    return AnalysisRoles(caller=caller, budget=lease, _close=close)
