# SPDX-License-Identifier: Apache-2.0
"""StructuredCaller: the only sanctioned way for BugClone components to call a model (§8.1, §8.4).

Guarantees, in order, for every call:

1. **Schema sanity** - the requested schema must be a valid JSON object schema.
2. **Egress guard** - local and mock providers are always allowed; a remote provider requires the
   project policy to allow external providers *and* list the provider kind, the case to allow
   external processing, and an explicit ``SEND_SANITIZED_TO_PROVIDER`` approval.
3. **Classification** - only ``PROJECT_SANITIZED`` / ``PUBLIC_FIXTURE`` content is ever sent.
4. **Pre-egress scan** - every outgoing text (including repair turns) is scanned; secret-class
   findings (canaries, keys, tokens, ...) block every destination, any finding blocks remote ones.
5. **Budget** - one call and the worst-case tokens are reserved from the :class:`BudgetLease`
   before the provider is awaited; unused tokens are refunded afterwards.
6. **Strict validation** - output is validated with ``jsonschema``; invalid output triggers at most
   ``max_repairs`` (default 2) repair attempts, then a typed ``invalid_schema`` failure.
7. **No provider switching** - failures are returned as typed results; nothing falls back to a
   different provider.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from bugclone_domain.canonical import canonical_json
from bugclone_domain.enums import DataClassification, ModelErrorClass, ProviderLocality
from bugclone_domain.models.llm import (
    BudgetLease,
    ModelCapabilities,
    ModelMessage,
    ModelUsage,
    SanitizedModelRequest,
    StructuredModelResult,
)
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_domain.protocols import ModelProvider
from bugclone_llm.budget import BudgetDeniedError, add_usage, reserve, settle
from bugclone_llm.fingerprint import estimate_request_tokens, request_fingerprint
from bugclone_llm.scanner import DefaultEgressScanner, EgressFinding, EgressScanner
from bugclone_llm.schema_tools import check_schema, validation_errors

logger = logging.getLogger("bugclone.llm.caller")

ALLOWED_CLASSIFICATIONS: frozenset[DataClassification] = frozenset(
    {DataClassification.PROJECT_SANITIZED, DataClassification.PUBLIC_FIXTURE}
)
DEFAULT_MAX_REPAIRS = 2
MAX_REPAIR_ECHO_CHARS = 8000


@dataclass(frozen=True, slots=True)
class EgressDecision:
    allowed: bool
    locality: ProviderLocality
    destination: str
    reasons: tuple[str, ...] = ()


def egress_decision(
    caps: ModelCapabilities,
    *,
    policy: ProjectPolicy,
    case_allows_external: bool,
    approved_external: bool,
) -> EgressDecision:
    """Decide whether data may be sent to the provider described by ``caps`` (pure, previewable)."""
    if caps.locality in (ProviderLocality.LOCAL, ProviderLocality.MOCK):
        return EgressDecision(True, caps.locality, caps.destination)
    reasons: list[str] = []
    if not policy.external_provider_allowed:
        reasons.append("project policy does not allow external model providers")
    if caps.provider not in policy.allowed_providers:
        reasons.append(f"provider {caps.provider!r} is not in the project's allowed_providers")
    if not case_allows_external:
        reasons.append("the case does not allow external model processing")
    if not approved_external:
        reasons.append("no SEND_SANITIZED_TO_PROVIDER approval for this transfer")
    return EgressDecision(not reasons, caps.locality, caps.destination, tuple(reasons))


@dataclass(slots=True)
class CallerStats:
    calls: int = 0
    provider_calls: int = 0
    denied: int = 0
    failures: int = 0
    usage: ModelUsage = field(default_factory=lambda: ModelUsage(cost_is_estimate=False))


class StructuredCaller:
    """Policy-, privacy- and budget-guarded structured model calls over one fixed provider."""

    def __init__(
        self,
        provider: ModelProvider,
        *,
        policy: ProjectPolicy,
        case_allows_external: bool,
        approved_external: bool,
        scanner: EgressScanner | None = None,
        max_repairs: int = DEFAULT_MAX_REPAIRS,
    ) -> None:
        if not 0 <= max_repairs <= DEFAULT_MAX_REPAIRS:
            raise ValueError("max_repairs must be between 0 and 2")
        self.provider = provider
        self.policy = policy
        self.case_allows_external = case_allows_external
        self.approved_external = approved_external
        self.scanner: EgressScanner = scanner or DefaultEgressScanner()
        self.max_repairs = max_repairs
        self.stats = CallerStats()
        self._caps: ModelCapabilities | None = None

    async def capabilities(self) -> ModelCapabilities:
        if self._caps is None:
            self._caps = await self.provider.capabilities()
        return self._caps

    async def preview(self) -> EgressDecision:
        """Destination + decision shown to users before anything is sent (§8.4)."""
        return egress_decision(
            await self.capabilities(),
            policy=self.policy,
            case_allows_external=self.case_allows_external,
            approved_external=self.approved_external,
        )

    async def call(
        self, request: SanitizedModelRequest, schema: dict[str, Any], budget: BudgetLease
    ) -> StructuredModelResult:
        check_schema(schema)
        caps = await self.capabilities()
        prompt_hash = request_fingerprint(request, schema)
        self.stats.calls += 1
        usage = ModelUsage(estimated_cost_usd=None, cost_is_estimate=False)

        def finish(
            *,
            ok: bool,
            attempts: int,
            data: dict[str, Any] | None = None,
            error: ModelErrorClass | None = None,
            message: str | None = None,
        ) -> StructuredModelResult:
            if not ok:
                self.stats.failures += 1
            result = StructuredModelResult(
                ok=ok,
                data=data if ok else None,
                error_class=error,
                error_message=message,
                provider=caps.provider,
                model=caps.model_id,
                prompt_version=request.prompt_version,
                prompt_hash=prompt_hash,
                usage=usage,
                attempts=attempts,
            )
            logger.info(
                "structured call %s",
                "ok" if ok else "failed",
                extra={
                    "llm_provider": caps.provider,
                    "llm_model": caps.model_id,
                    "llm_locality": caps.locality.value,
                    "llm_purpose": request.purpose,
                    "llm_prompt_version": request.prompt_version,
                    "llm_prompt_hash": prompt_hash,
                    "llm_attempts": attempts,
                    "llm_error_class": error.value if error else None,
                    "llm_input_tokens": usage.input_tokens,
                    "llm_output_tokens": usage.output_tokens,
                },
            )
            return result

        decision = egress_decision(
            caps,
            policy=self.policy,
            case_allows_external=self.case_allows_external,
            approved_external=self.approved_external,
        )
        if not decision.allowed:
            self.stats.denied += 1
            return finish(
                ok=False,
                attempts=0,
                error=ModelErrorClass.DENIED_BY_POLICY,
                message="egress denied: " + "; ".join(decision.reasons),
            )
        denial = self._classification_denial(request)
        if denial:
            self.stats.denied += 1
            return finish(ok=False, attempts=0, error=ModelErrorClass.DENIED_BY_POLICY, message=denial)

        current = request
        attempts = 0
        last_errors: list[str] = []
        while True:
            blocked = self._scan(current, caps.locality)
            if blocked:
                self.stats.denied += 1
                rules = sorted({f"{f.kind}:{f.rule}" for f in blocked})
                return finish(
                    ok=False,
                    attempts=attempts,
                    error=ModelErrorClass.DENIED_BY_POLICY,
                    message=f"pre-egress scan blocked the request ({', '.join(rules)})",
                )
            try:
                reservation = reserve(
                    budget,
                    estimated_input_tokens=estimate_request_tokens(current, schema),
                    requested_output_tokens=current.max_output_tokens,
                )
            except BudgetDeniedError as exc:
                suffix = f"; last output invalid: {'; '.join(last_errors[:5])}" if last_errors else ""
                return finish(ok=False, attempts=attempts, error=ModelErrorClass.QUOTA, message=exc.reason + suffix)
            attempts += 1
            self.stats.provider_calls += 1
            slice_lease = BudgetLease(
                lease_id=budget.lease_id,
                calls_remaining=1,
                tokens_remaining=reservation.tokens,
                expires_at=budget.expires_at,
            )
            outgoing = current.model_copy(update={"max_output_tokens": reservation.max_output_tokens})
            result = await self.provider.generate(outgoing, schema, slice_lease)
            settle(budget, reservation, result.usage)
            usage = add_usage(usage, result.usage)
            self.stats.usage = add_usage(self.stats.usage, result.usage)

            if result.ok and result.data is not None:
                errors = validation_errors(schema, result.data)
                if not errors:
                    return finish(ok=True, attempts=attempts, data=result.data)
            elif result.error_class not in (ModelErrorClass.INVALID_SCHEMA, None):
                return finish(
                    ok=False,
                    attempts=attempts,
                    error=result.error_class,
                    message=result.error_message or f"provider failed ({result.error_class})",
                )
            else:
                errors = (
                    validation_errors(schema, result.data)
                    if result.data is not None
                    else [result.error_message or "output was not a JSON object"]
                )
                errors = errors or [result.error_message or "output rejected by provider validation"]
            last_errors = errors
            if attempts > self.max_repairs:
                return finish(
                    ok=False,
                    attempts=attempts,
                    error=ModelErrorClass.INVALID_SCHEMA,
                    message=f"output failed strict schema validation after {attempts} attempts: "
                    + "; ".join(errors[:10]),
                )
            current = self._repair_request(request, result.data, errors, attempt=attempts)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _classification_denial(request: SanitizedModelRequest) -> str | None:
        if request.classification not in ALLOWED_CLASSIFICATIONS:
            return f"request classification {request.classification.value} may not be sent to a model provider"
        for attachment in request.attachments:
            if attachment.classification not in ALLOWED_CLASSIFICATIONS:
                return (
                    f"attachment {attachment.artifact_id} is {attachment.classification.value}; "
                    "only sanitized or public content may be sent"
                )
        return None

    def _scan(self, request: SanitizedModelRequest, locality: ProviderLocality) -> list[EgressFinding]:
        findings: list[EgressFinding] = []
        for index, message in enumerate(request.messages):
            try:
                found = list(self.scanner(message.content))
            except Exception as exc:  # a failing scanner blocks the request (fail closed)
                found = [EgressFinding(kind="scanner_error", rule=f"scanner-{type(exc).__name__}"[:80])]
            for finding in found:
                findings.append(EgressFinding(kind=finding.kind, rule=finding.rule, location=f"messages[{index}]"))
        if locality == ProviderLocality.REMOTE:
            return findings
        return [f for f in findings if f.secret]

    @staticmethod
    def _repair_request(
        original: SanitizedModelRequest, previous: dict[str, Any] | None, errors: Sequence[str], *, attempt: int
    ) -> SanitizedModelRequest:
        messages = list(original.messages)
        if previous is not None:
            echo = canonical_json(previous)
            if len(echo) > MAX_REPAIR_ECHO_CHARS:
                echo = echo[:MAX_REPAIR_ECHO_CHARS] + " ...[truncated]"
            messages.append(ModelMessage(role="assistant", content=echo))
        problems = "\n".join(f"- {e}" for e in list(errors)[:20])
        messages.append(
            ModelMessage(
                role="user",
                content=(
                    f"Repair attempt {attempt}: the previous answer did not satisfy the required JSON schema.\n"
                    f"Problems:\n{problems}\n"
                    "Return only one JSON object that satisfies the schema exactly. Do not add commentary or "
                    "properties that the schema does not define."
                ),
            )
        )
        return original.model_copy(update={"messages": messages})
