# SPDX-License-Identifier: Apache-2.0
"""StructuredCaller: egress guard, pre-egress scan, classification, budget, strict repair, no fallback."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx

from bugclone_domain.enums import DataClassification, ModelErrorClass, ProviderLocality
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.llm import ModelAttachment, ModelCapabilities, SanitizedModelRequest
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_llm import (
    DefaultEgressScanner,
    EgressFinding,
    MockProvider,
    OpenAIProvider,
    ProviderConfig,
    StructuredCaller,
    egress_decision,
    raise_for_result,
)
from bugclone_llm.errors import StructuredCallError

ENV = {"TEST_LLM_KEY": "sk-test-0123456789abcdefghijklmnop"}
OPEN = ProjectPolicy(external_provider_allowed=True, allowed_providers=["mock", "ollama", "openai", "anthropic"])


def remote_caps(provider: str = "openai") -> ModelCapabilities:
    return ModelCapabilities(
        provider=provider, model_id="m", locality=ProviderLocality.REMOTE, destination="remote:api"
    )


class ScriptedProvider:
    """Returns queued outputs (dicts) or raises queued error classes; records every request."""

    def __init__(self, outputs: list[Any], locality: ProviderLocality = ProviderLocality.MOCK) -> None:
        self.inner = MockProvider(rules=[self._rule])
        self.outputs = list(outputs)
        self.requests: list[SanitizedModelRequest] = []
        self.locality = locality

    def _rule(self, request: SanitizedModelRequest, schema: dict[str, Any]) -> dict[str, Any] | None:
        self.requests.append(request)
        item = self.outputs.pop(0)
        if isinstance(item, ModelErrorClass):
            from bugclone_llm.errors import ModelError

            raise ModelError(item, f"scripted {item.value}")
        return item

    async def capabilities(self) -> ModelCapabilities:
        caps = await self.inner.capabilities()
        return caps.model_copy(update={"locality": self.locality, "provider": "scripted"})

    async def generate(self, request, schema, budget):  # type: ignore[no-untyped-def]
        return await self.inner.generate(request, schema, budget)


def caller(provider: Any, **kw: Any) -> StructuredCaller:
    return StructuredCaller(
        provider,
        policy=kw.pop("policy", ProjectPolicy()),
        case_allows_external=kw.pop("case_allows_external", False),
        approved_external=kw.pop("approved_external", False),
        **kw,
    )


# --------------------------------------------------------------------------------------- egress guard
@pytest.mark.req("FR-05", "FR-45", "FT-13")
def test_egress_decision_matrix() -> None:
    local = ModelCapabilities(provider="ollama", model_id="m", locality=ProviderLocality.LOCAL)
    assert egress_decision(local, policy=ProjectPolicy(), case_allows_external=False, approved_external=False).allowed
    full = egress_decision(remote_caps(), policy=OPEN, case_allows_external=True, approved_external=True)
    assert full.allowed and full.reasons == ()
    for policy, case_ok, approved in [
        (ProjectPolicy(), True, True),
        (ProjectPolicy(external_provider_allowed=True), True, True),  # openai not in allowed_providers
        (OPEN, False, True),
        (OPEN, True, False),
    ]:
        decision = egress_decision(
            remote_caps(), policy=policy, case_allows_external=case_ok, approved_external=approved
        )
        assert not decision.allowed and decision.reasons


@pytest.mark.req("FR-05", "FR-45", "FT-13", "T-10")
@respx.mock
async def test_remote_provider_without_consent_sends_nothing(schema, make_request, make_lease) -> None:
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(return_value=httpx.Response(500))
    provider = OpenAIProvider(ProviderConfig(kind="openai", model="m", api_key_ref="TEST_LLM_KEY"), environ=ENV)
    lease = make_lease()
    result = await caller(provider, policy=OPEN, case_allows_external=True, approved_external=False).call(
        make_request(), schema, lease
    )
    assert result.error_class == ModelErrorClass.DENIED_BY_POLICY
    assert "SEND_SANITIZED_TO_PROVIDER" in (result.error_message or "")
    assert result.attempts == 0
    assert not route.called
    assert lease.calls_remaining == 10  # nothing consumed


@pytest.mark.req("FR-05", "FR-45")
@respx.mock
async def test_remote_provider_with_consent_succeeds(schema, make_request, make_lease, valid_output) -> None:
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(valid_output)}}],
                "usage": {"prompt_tokens": 40, "completion_tokens": 10},
            },
        )
    )
    provider = OpenAIProvider(ProviderConfig(kind="openai", model="m", api_key_ref="TEST_LLM_KEY"), environ=ENV)
    c = caller(provider, policy=OPEN, case_allows_external=True, approved_external=True)
    preview = await c.preview()
    assert preview.allowed and preview.destination == "remote:api.openai.com"
    lease = make_lease(tokens=10_000)
    result = await c.call(make_request(), schema, lease)
    assert result.ok and result.data == valid_output and result.attempts == 1
    assert route.call_count == 1
    assert lease.calls_remaining == 9
    assert lease.tokens_remaining == 10_000 - 50
    assert c.stats.usage.input_tokens == 40


# --------------------------------------------------------------------------------------- scanning
@pytest.mark.req("FR-05", "T-10", "TH-05")
async def test_canary_blocks_every_destination(schema, make_request, make_lease) -> None:
    provider = ScriptedProvider([{"summary": "x", "items": []}])
    canary = "bcx_canary_9f8e7d6c5b4a"
    result = await caller(provider).call(make_request(f"log line token={canary}"), schema, make_lease())
    assert result.error_class == ModelErrorClass.DENIED_BY_POLICY
    assert "canary" in (result.error_message or "")
    assert canary not in (result.error_message or "")
    assert provider.requests == []


@pytest.mark.req("FR-05", "T-10")
async def test_declared_canaries_and_injected_privacy_scanner(schema, make_request, make_lease) -> None:
    provider = ScriptedProvider([{"summary": "x", "items": []}])
    scanner = DefaultEgressScanner(canaries=["ZEBRA-CANARY-42"], sensitive_values=["Ivanov Petr"])
    c = caller(provider, scanner=scanner)
    assert (
        await c.call(make_request("value ZEBRA-CANARY-42"), schema, make_lease())
    ).error_class == ModelErrorClass.DENIED_BY_POLICY
    assert (
        await c.call(make_request("customer Ivanov Petr"), schema, make_lease())
    ).error_class == ModelErrorClass.DENIED_BY_POLICY

    calls: list[str] = []

    def privacy_like(text: str) -> list[EgressFinding]:
        calls.append(text)
        return [EgressFinding(kind="token", rule="privacy-rule")] if "session=" in text else []

    c2 = caller(ScriptedProvider([{"summary": "x", "items": []}]), scanner=privacy_like)
    assert (
        await c2.call(make_request("cookie session=abc"), schema, make_lease())
    ).error_class == ModelErrorClass.DENIED_BY_POLICY
    assert (await c2.call(make_request("clean text"), schema, make_lease())).ok
    assert any("clean text" in t for t in calls)


@pytest.mark.req("FR-05", "T-10")
async def test_pii_blocks_remote_but_not_local(schema, make_request, make_lease, valid_output) -> None:
    text = "reported by buyer.one@example.org"
    local = ScriptedProvider([valid_output], locality=ProviderLocality.LOCAL)
    assert (await caller(local).call(make_request(text), schema, make_lease())).ok
    remote = ScriptedProvider([valid_output], locality=ProviderLocality.REMOTE)
    policy = ProjectPolicy(external_provider_allowed=True, allowed_providers=["scripted"])
    result = await caller(remote, policy=policy, case_allows_external=True, approved_external=True).call(
        make_request(text), schema, make_lease()
    )
    assert result.error_class == ModelErrorClass.DENIED_BY_POLICY
    assert "email" in (result.error_message or "")
    assert remote.requests == []


@pytest.mark.req("FR-05", "TH-05")
async def test_restricted_classification_is_never_sent(schema, make_request, make_lease) -> None:
    provider = ScriptedProvider([{"summary": "x", "items": []}])
    c = caller(provider)
    restricted = make_request(classification=DataClassification.PROJECT_RESTRICTED)
    assert (await c.call(restricted, schema, make_lease())).error_class == ModelErrorClass.DENIED_BY_POLICY
    raw_image = ModelAttachment(
        artifact_id="raw-1",
        media_type="image/png",
        classification=DataClassification.PROJECT_RESTRICTED,
        bytes_b64="iVBORw0KGgo=",
    )
    result = await c.call(make_request(attachments=[raw_image]), schema, make_lease())
    assert result.error_class == ModelErrorClass.DENIED_BY_POLICY
    assert "raw-1" in (result.error_message or "")
    assert provider.requests == []


# --------------------------------------------------------------------------------------- budget
@pytest.mark.req("NFR-07", "FR-45", "TH-09", "NFR-14")
async def test_budget_calls_and_expiry_enforced(schema, make_request, make_lease, valid_output) -> None:
    provider = ScriptedProvider([valid_output, valid_output])
    c = caller(provider)
    lease = make_lease(calls=1)
    assert (await c.call(make_request(), schema, lease)).ok
    exhausted = await c.call(make_request(), schema, lease)
    assert exhausted.error_class == ModelErrorClass.QUOTA and exhausted.attempts == 0
    expired = make_lease(expires_at=datetime.now(UTC) - timedelta(seconds=1))
    assert (await c.call(make_request(), schema, expired)).error_class == ModelErrorClass.QUOTA
    assert len(provider.requests) == 1


@pytest.mark.req("NFR-07", "TH-09")
async def test_budget_tokens_clamp_output_and_never_go_negative(schema, make_request, make_lease, valid_output) -> None:
    provider = ScriptedProvider([valid_output])
    lease = make_lease(tokens=400)
    result = await caller(provider).call(make_request(max_output_tokens=4000), schema, lease)
    assert result.ok
    assert provider.requests[0].max_output_tokens < 400
    assert 0 <= lease.tokens_remaining < 400
    starving = make_lease(tokens=20)
    assert (
        await caller(ScriptedProvider([valid_output])).call(make_request(), schema, starving)
    ).error_class == ModelErrorClass.QUOTA


# --------------------------------------------------------------------------------------- repair
@pytest.mark.req("FR-19", "T-27")
async def test_invalid_output_is_repaired_once(schema, make_request, make_lease, valid_output) -> None:
    provider = ScriptedProvider([{"summary": "", "items": "nope"}, valid_output])
    lease = make_lease()
    result = await caller(provider).call(make_request(), schema, lease)
    assert result.ok and result.data == valid_output and result.attempts == 2
    repair = provider.requests[1]
    assert repair.messages[-2].role == "assistant"
    assert "Repair attempt 1" in repair.messages[-1].content
    assert "$.items: expected type array" in repair.messages[-1].content
    assert lease.calls_remaining == 8


@pytest.mark.req("FR-19", "T-27")
async def test_invalid_output_fails_after_two_repairs(schema, make_request, make_lease) -> None:
    provider = ScriptedProvider([{"summary": ""}, {"bad": 1}, {"items": [1]}, {"never": "used"}])
    result = await caller(provider).call(make_request(), schema, make_lease())
    assert not result.ok and result.error_class == ModelErrorClass.INVALID_SCHEMA
    assert result.attempts == 3 and result.data is None
    assert len(provider.requests) == 3
    with pytest.raises(StructuredCallError) as excinfo:
        raise_for_result(result)
    assert excinfo.value.error_class == ModelErrorClass.INVALID_SCHEMA


@pytest.mark.req("FR-19", "NFR-07")
async def test_budget_exhaustion_during_repair_is_quota(schema, make_request, make_lease) -> None:
    provider = ScriptedProvider([{"summary": ""}, {"summary": ""}])
    result = await caller(provider).call(make_request(), schema, make_lease(calls=1))
    assert result.error_class == ModelErrorClass.QUOTA
    assert "last output invalid" in (result.error_message or "")


# --------------------------------------------------------------------------------------- no fallback
@pytest.mark.req("T-27", "FR-45", "FT-13", "NFR-14")
async def test_unavailable_provider_has_no_fallback(schema, make_request, make_lease) -> None:
    provider = ScriptedProvider([ModelErrorClass.UNAVAILABLE, {"summary": "never", "items": []}])
    c = caller(provider)
    result = await c.call(make_request(), schema, make_lease())
    assert result.error_class == ModelErrorClass.UNAVAILABLE
    assert result.attempts == 1 and result.provider == "scripted"
    assert len(provider.requests) == 1  # timeouts/unavailability are not "repaired" either


@pytest.mark.req("FR-19")
async def test_invalid_schema_argument_is_a_programming_error(make_request, make_lease) -> None:
    with pytest.raises(ValidationFailedError):
        await caller(MockProvider()).call(make_request(), {"type": "array"}, make_lease())
    with pytest.raises(ValidationFailedError):
        await caller(MockProvider()).call(
            make_request(), {"type": "object", "properties": {"a": {"type": "nonsense"}}}, make_lease()
        )


@pytest.mark.req("FR-19", "T-27")
def test_max_repairs_is_bounded() -> None:
    with pytest.raises(ValueError):
        caller(MockProvider(), max_repairs=3)
