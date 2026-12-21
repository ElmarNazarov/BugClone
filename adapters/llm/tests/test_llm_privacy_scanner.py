# SPDX-License-Identifier: Apache-2.0
"""Pre-egress privacy wiring: ``privacy_scanner`` plugs ``bugclone_privacy.scan_text`` into the structured
caller so a canary or secret in a prompt is never sent, to a local or a remote provider (FR-05, T-10)."""

from __future__ import annotations

import json
import sys
from typing import Any

import httpx
import pytest
import respx

from bugclone_domain.enums import ModelErrorClass, ProviderLocality
from bugclone_domain.models.llm import ModelCapabilities, SanitizedModelRequest
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_llm import (
    PRIVACY_REMEDIATION,
    DefaultEgressScanner,
    EgressFinding,
    MockProvider,
    OpenAIProvider,
    PrivacyScannerUnavailableError,
    ProviderConfig,
    StructuredCaller,
    combine_scanners,
    json_literals,
    privacy_scanner,
    scanner_from_privacy,
)

privacy = pytest.importorskip("bugclone_privacy")

VALID = {"summary": "ok", "items": [1]}
ENV = {"TEST_LLM_KEY": "sk-test-0123456789abcdefghijklmnop"}
OPEN = ProjectPolicy(external_provider_allowed=True, allowed_providers=["mock", "openai", "local-mock"])


class LocalProvider(MockProvider):
    """A mock that reports itself as a local model."""

    async def capabilities(self) -> ModelCapabilities:
        caps = await super().capabilities()
        return caps.model_copy(update={"locality": ProviderLocality.LOCAL, "provider": "local-mock"})


def _caller(provider: Any, scanner: Any, *, remote: bool = False) -> StructuredCaller:
    return StructuredCaller(
        provider,
        policy=OPEN if remote else ProjectPolicy(),
        case_allows_external=remote,
        approved_external=remote,
        scanner=scanner,
    )


def _always_valid(request: SanitizedModelRequest, schema: dict[str, Any]) -> dict[str, Any]:
    return dict(VALID)


@pytest.mark.req("FR-05", "T-10", "TH-05")
@pytest.mark.parametrize("provider_kind", ["mock", "local"])
async def test_canary_or_secret_in_a_prompt_never_reaches_the_provider(
    provider_kind: str, schema: dict[str, Any], make_request: Any, make_lease: Any
) -> None:
    canary = privacy.make_canary()
    scanner = privacy_scanner(canaries=[canary], sensitive_values=["Synthetic Customer 0042"])
    prompts = [
        f"observation: retry header carried {canary}",
        "observation: request cookie sessionid=0a1b2c3d4e5f6a7b8c9d0e1f",  # privacy-only detector
        "observation: db password: s3cr3t-synthetic-value",
        "observation: invoice owner Synthetic Customer 0042",
        "observation: -----BEGIN PRIVATE KEY----- MIIB...",
    ]
    for prompt in prompts:
        provider = (LocalProvider if provider_kind == "local" else MockProvider)(rules=[_always_valid])
        lease = make_lease()
        result = await _caller(provider, scanner).call(make_request(prompt), schema, lease)
        assert result.error_class is ModelErrorClass.DENIED_BY_POLICY, prompt
        assert "pre-egress scan blocked" in (result.error_message or "")
        assert canary not in (result.error_message or "") and "s3cr3t" not in (result.error_message or "")
        assert provider.calls == [], "nothing is sent"
        assert lease.calls_remaining == 10, "no budget is consumed"
    clean = MockProvider(rules=[_always_valid])
    ok = await _caller(clean, scanner).call(
        make_request("case 3f2b6c1e-8a4d-4c2b-9f1e-2a7d5b9c0e11: GET /orders/42 returned 500"), schema, make_lease()
    )
    assert ok.ok and len(clean.calls) == 1


@pytest.mark.req("FR-05", "FR-45", "T-10")
@respx.mock
async def test_remote_provider_receives_nothing_when_privacy_flags_the_prompt(
    schema: dict[str, Any], make_request: Any, make_lease: Any
) -> None:
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(return_value=httpx.Response(500))
    provider = OpenAIProvider(ProviderConfig(kind="openai", model="m", api_key_ref="TEST_LLM_KEY"), environ=ENV)
    canary = privacy.make_canary("email")
    scanner = privacy_scanner(canaries=[canary])
    for prompt in (f"reply to {canary}", "support line +1 202 555 0143", '{"api_token": "abcd1234efgh5678"}'):
        result = await _caller(provider, scanner, remote=True).call(make_request(prompt), schema, make_lease())
        assert result.error_class is ModelErrorClass.DENIED_BY_POLICY, prompt
        assert result.attempts == 0
    assert not route.called


@pytest.mark.req("FR-05", "T-10")
async def test_personal_data_blocks_remote_but_not_local_models(
    schema: dict[str, Any], make_request: Any, make_lease: Any
) -> None:
    scanner = privacy_scanner()
    prompt = make_request("reporter phone +1 202 555 0143")
    local = LocalProvider(rules=[_always_valid])
    assert (await _caller(local, scanner).call(prompt, schema, make_lease())).ok
    findings = scanner("reporter phone +1 202 555 0143")
    assert [(f.kind, f.secret) for f in findings] == [("phone", False)]


@pytest.mark.req("FR-05", "T-10")
async def test_scanners_fail_closed(schema: dict[str, Any], make_request: Any, make_lease: Any) -> None:
    def broken(text: str) -> list[EgressFinding]:
        raise RuntimeError("detector crashed")

    def broken_scan_text(text: str, **_: Any) -> Any:
        raise ValueError("bad pattern")

    for scanner in (broken, combine_scanners(DefaultEgressScanner(), broken), scanner_from_privacy(broken_scan_text)):
        provider = MockProvider(rules=[_always_valid])
        result = await _caller(provider, scanner).call(make_request("plain text"), schema, make_lease())
        assert result.error_class is ModelErrorClass.DENIED_BY_POLICY
        assert "scanner_error" in (result.error_message or "")
        assert "detector crashed" not in (result.error_message or "")
        assert provider.calls == []
    with pytest.raises(ValueError):
        combine_scanners()


@pytest.mark.req("FR-05", "T-10")
def test_combined_findings_are_deduplicated_and_value_free() -> None:
    canary = privacy.make_canary()
    findings = privacy_scanner(canaries=[canary])(f"token={canary} and again {canary}")
    assert findings and all(canary not in f"{f.kind}{f.rule}" for f in findings)
    assert len({(f.kind, f.rule) for f in findings}) == len(findings)
    assert {f.kind for f in findings} >= {"canary"}


@pytest.mark.req("FR-05", "T-10", "TH-05")
def test_secrets_nested_or_escaped_in_json_evidence_are_found() -> None:
    scanner = privacy_scanner()
    nested = json.dumps({"evidence": [{"id": "obs-1", "text": "reading sessionid=0a1b2c3d4e5f6a7b8c9d0e1f"}]})
    assert [f.kind for f in scanner(nested)] == ["token"]
    escaped = '{"text": "key \\u0073k-ant-0123456789abcdefghijklmnop"}'
    assert "sk-ant" not in escaped and json.loads(escaped)["text"].endswith("sk-ant-0123456789abcdefghijklmnop")
    assert {f.kind for f in scanner(escaped)} == {"api_key"}
    assert json_literals('{"a": "short", "b": "x", "c": "not \\q json"}') == ["short"]
    assert scanner(json.dumps({"case": "GET /orders/42 returned 500", "id": "3f2b6c1e-8a4d"})) == []


@pytest.mark.req("FR-05", "T-10")
def test_missing_privacy_package_is_reported_not_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "bugclone_privacy", None)
    with pytest.raises(PrivacyScannerUnavailableError) as info:
        privacy_scanner()
    assert PRIVACY_REMEDIATION in str(info.value)
    assert isinstance(info.value, ImportError)
