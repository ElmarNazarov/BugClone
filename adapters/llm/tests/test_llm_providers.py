# SPDX-License-Identifier: Apache-2.0
"""HTTP providers against respx-mocked endpoints (no real network)."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx
import pytest
import respx

from bugclone_domain.enums import DataClassification, ModelErrorClass, ProviderLocality
from bugclone_domain.models.llm import ModelAttachment
from bugclone_llm import (
    AnthropicProvider,
    OllamaProvider,
    OpenAICompatibleProvider,
    OpenAIProvider,
    ProviderConfig,
    get_provider,
)

KEY = "sk-test-0123456789abcdefghijklmnop"
ENV = {"TEST_LLM_KEY": KEY}


def openai_reply(content: str, *, finish: str = "stop", refusal: str | None = None) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish,
                "message": {"role": "assistant", "content": content, "refusal": refusal},
            }
        ],
        "usage": {"prompt_tokens": 120, "completion_tokens": 30},
    }


def anthropic_reply(tool_input: dict[str, Any] | None, *, stop: str = "tool_use") -> dict[str, Any]:
    content: list[dict[str, Any]] = []
    if tool_input is not None:
        content.append({"type": "tool_use", "id": "toolu_1", "name": "emit_structured_result", "input": tool_input})
    return {
        "id": "msg_1",
        "type": "message",
        "content": content,
        "stop_reason": stop,
        "usage": {"input_tokens": 90, "output_tokens": 25},
    }


# ------------------------------------------------------------------------------------------- ollama
@pytest.mark.req("FR-45", "FP-23")
@respx.mock
async def test_ollama_chat_uses_json_schema_format(schema, make_request, make_lease, valid_output) -> None:
    show = respx.post("http://127.0.0.1:11434/api/show").mock(
        return_value=httpx.Response(
            200, json={"capabilities": ["completion"], "model_info": {"llama.context_length": 32768}}
        )
    )
    chat = respx.post("http://127.0.0.1:11434/api/chat").mock(
        return_value=httpx.Response(
            200,
            json={
                "message": {"role": "assistant", "content": json.dumps(valid_output)},
                "prompt_eval_count": 50,
                "eval_count": 12,
                "done": True,
                "done_reason": "stop",
            },
        )
    )
    provider = OllamaProvider(ProviderConfig(kind="ollama", model="local-model"))
    caps = await provider.capabilities()
    assert caps.locality == ProviderLocality.LOCAL
    assert caps.context_limit == 32768 and caps.supports_vision is False
    result = await provider.generate(make_request(), schema, make_lease())
    await provider.aclose()
    assert result.ok and result.data == valid_output
    assert result.usage.input_tokens == 50 and result.usage.output_tokens == 12
    body = json.loads(chat.calls.last.request.content)
    assert body["format"] == schema
    assert body["stream"] is False
    assert body["model"] == "local-model"
    assert body["messages"][0]["role"] == "system"
    assert show.called


@pytest.mark.req("T-27", "FR-45")
@respx.mock
async def test_ollama_model_missing_is_unavailable_without_retry(
    schema, make_request, make_lease, sleeper, no_sleep
) -> None:
    respx.post("http://127.0.0.1:11434/api/show").mock(
        return_value=httpx.Response(404, json={"error": "model 'x' not found"})
    )
    chat = respx.post("http://127.0.0.1:11434/api/chat").mock(
        return_value=httpx.Response(404, json={"error": "model 'x' not found, try pulling it first"})
    )
    provider = OllamaProvider(ProviderConfig(kind="ollama", model="x"), sleep=sleeper)
    result = await provider.generate(make_request(), schema, make_lease())
    assert not result.ok
    assert result.error_class == ModelErrorClass.UNAVAILABLE
    assert "pulling" not in (result.error_message or "")  # provider free text is never echoed
    assert chat.call_count == 1 and no_sleep == []


@pytest.mark.req("T-27")
@respx.mock
async def test_ollama_connection_refused_retries_then_fails(
    schema, make_request, make_lease, sleeper, no_sleep
) -> None:
    chat = respx.post("http://127.0.0.1:11434/api/chat").mock(side_effect=httpx.ConnectError("refused"))
    provider = OllamaProvider(
        ProviderConfig(kind="ollama", model="m", supports_vision=False, context_limit=4096, max_retries=2),
        sleep=sleeper,
    )
    result = await provider.generate(make_request(), schema, make_lease())
    assert result.error_class == ModelErrorClass.UNAVAILABLE
    assert chat.call_count == 3  # 1 + 2 bounded retries
    assert no_sleep == [0.5, 1.0]


@pytest.mark.req("T-27")
@respx.mock
async def test_ollama_unparseable_output_is_invalid_schema(schema, make_request, make_lease) -> None:
    respx.post("http://ollama:11434/api/chat").mock(
        return_value=httpx.Response(
            200, json={"message": {"role": "assistant", "content": "Sure! Here you go: {oops"}, "done": True}
        )
    )
    provider = OllamaProvider(
        ProviderConfig(
            kind="ollama", base_url="http://ollama:11434", model="m", supports_vision=False, context_limit=4096
        )
    )
    assert (await provider.capabilities()).locality == ProviderLocality.LOCAL  # compose service name
    result = await provider.generate(make_request(), schema, make_lease())
    assert result.error_class == ModelErrorClass.INVALID_SCHEMA
    assert result.data is None


@pytest.mark.req("FR-05")
@respx.mock
async def test_remote_ollama_does_not_query_metadata(schema) -> None:
    show = respx.post("https://llm.example.com/api/show").mock(return_value=httpx.Response(200, json={}))
    provider = OllamaProvider(ProviderConfig(kind="ollama", base_url="https://llm.example.com", model="m"))
    caps = await provider.capabilities()
    assert caps.locality == ProviderLocality.REMOTE
    assert not show.called


# ------------------------------------------------------------------------------- openai-compatible
@pytest.mark.req("FR-45", "FP-23")
@respx.mock
async def test_openai_compatible_response_format_json_schema(schema, make_request, make_lease, valid_output) -> None:
    route = respx.post("http://127.0.0.1:8080/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=openai_reply(json.dumps(valid_output)))
    )
    provider = OpenAICompatibleProvider(
        ProviderConfig(kind="openai_compatible", base_url="http://127.0.0.1:8080", model="qwen-local")
    )
    assert (await provider.capabilities()).locality == ProviderLocality.LOCAL
    result = await provider.generate(make_request(), schema, make_lease())
    assert result.ok and result.data == valid_output
    assert result.usage.input_tokens == 120 and result.usage.output_tokens == 30
    request = route.calls.last.request
    body = json.loads(request.content)
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"] == schema
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["max_tokens"] == 2048
    assert "authorization" not in request.headers  # no key configured


@pytest.mark.req("FR-45")
@respx.mock
async def test_openai_compatible_base_url_with_v1_and_non_strict_schema(make_request, make_lease) -> None:
    loose = {"type": "object", "properties": {"a": {"type": "string"}}}
    route = respx.post("https://gateway.example.net/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=openai_reply('```json\n{"a": "x"}\n```'))
    )
    provider = OpenAICompatibleProvider(
        ProviderConfig(
            kind="openai_compatible",
            base_url="https://gateway.example.net/v1",
            model="m",
            api_key_ref="env:TEST_LLM_KEY",
        ),
        environ=ENV,
    )
    assert (await provider.capabilities()).locality == ProviderLocality.REMOTE
    result = await provider.generate(make_request(), loose, make_lease())
    assert result.ok and result.data == {"a": "x"}
    body = json.loads(route.calls.last.request.content)
    assert body["response_format"]["json_schema"]["strict"] is False
    assert route.calls.last.request.headers["authorization"] == f"Bearer {KEY}"


@pytest.mark.req("T-27", "FR-45")
@respx.mock
async def test_openai_rate_limit_retries_with_retry_after(
    schema, make_request, make_lease, valid_output, sleeper, no_sleep
) -> None:
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        side_effect=[
            httpx.Response(
                429, headers={"retry-after": "2"}, json={"error": {"type": "requests", "code": "rate_limit_exceeded"}}
            ),
            httpx.Response(503, json={"error": {"type": "server_error"}}),
            httpx.Response(200, json=openai_reply(json.dumps(valid_output))),
        ]
    )
    provider = OpenAIProvider(
        ProviderConfig(kind="openai", model="configured-model", api_key_ref="TEST_LLM_KEY"), environ=ENV, sleep=sleeper
    )
    result = await provider.generate(make_request(), schema, make_lease())
    assert result.ok
    assert route.call_count == 3
    assert no_sleep == [2.0, 1.0]
    body = json.loads(route.calls.last.request.content)
    assert body["max_completion_tokens"] == 2048 and "max_tokens" not in body
    assert body["model"] == "configured-model"


@pytest.mark.req("T-27", "FR-45")
@respx.mock
async def test_openai_insufficient_quota_is_not_retried(schema, make_request, make_lease, sleeper) -> None:
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(429, json={"error": {"type": "insufficient_quota", "code": "insufficient_quota"}})
    )
    provider = OpenAIProvider(
        ProviderConfig(kind="openai", model="m", api_key_ref="TEST_LLM_KEY"), environ=ENV, sleep=sleeper
    )
    result = await provider.generate(make_request(), schema, make_lease())
    assert result.error_class == ModelErrorClass.QUOTA
    assert route.call_count == 1


@pytest.mark.req("T-27")
@respx.mock
async def test_openai_timeout_is_typed(schema, make_request, make_lease, sleeper) -> None:
    respx.post("https://api.openai.com/v1/chat/completions").mock(side_effect=httpx.ReadTimeout("slow"))
    provider = OpenAIProvider(
        ProviderConfig(kind="openai", model="m", api_key_ref="TEST_LLM_KEY", max_retries=1), environ=ENV, sleep=sleeper
    )
    result = await provider.generate(make_request(), schema, make_lease())
    assert result.error_class == ModelErrorClass.TIMEOUT


@pytest.mark.req("FR-45", "TH-13")
@respx.mock
async def test_openai_auth_failure_and_missing_key_never_leak_secret(schema, make_request, make_lease, caplog) -> None:
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(
            401,
            json={
                "error": {
                    "type": "invalid_request_error",
                    "code": "invalid_api_key",
                    "message": f"Incorrect API key provided: {KEY}",
                }
            },
        )
    )
    caplog.set_level(logging.DEBUG)
    provider = OpenAIProvider(ProviderConfig(kind="openai", model="m", api_key_ref="TEST_LLM_KEY"), environ=ENV)
    result = await provider.generate(make_request(), schema, make_lease())
    assert result.error_class == ModelErrorClass.UNAVAILABLE
    assert KEY not in (result.error_message or "")
    assert KEY not in caplog.text
    assert "Summarize the sanitized observation" not in caplog.text  # prompt content is never logged

    missing = OpenAIProvider(ProviderConfig(kind="openai", model="m", api_key_ref="env:NOT_SET_ANYWHERE"), environ={})
    result = await missing.generate(make_request(), schema, make_lease())
    assert result.error_class == ModelErrorClass.UNAVAILABLE
    assert "NOT_SET_ANYWHERE" in (result.error_message or "")


@pytest.mark.req("T-27")
@respx.mock
async def test_openai_truncated_and_refused_outputs(schema, make_request, make_lease) -> None:
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        side_effect=[
            httpx.Response(200, json=openai_reply('{"summary": "partial', finish="length")),
            httpx.Response(200, json=openai_reply("", refusal="I can't help with that")),
        ]
    )
    provider = OpenAIProvider(ProviderConfig(kind="openai", model="m", api_key_ref="TEST_LLM_KEY"), environ=ENV)
    truncated = await provider.generate(make_request(), schema, make_lease())
    refused = await provider.generate(make_request(), schema, make_lease())
    assert truncated.error_class == ModelErrorClass.INVALID_SCHEMA
    assert refused.error_class == ModelErrorClass.DENIED_BY_POLICY
    assert route.call_count == 2


@pytest.mark.req("FR-19", "T-27")
@respx.mock
async def test_schema_mismatch_returns_data_for_repair(schema, make_request, make_lease) -> None:
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=openai_reply(json.dumps({"summary": "", "items": ["a"], "extra": 1})))
    )
    provider = OpenAIProvider(ProviderConfig(kind="openai", model="m", api_key_ref="TEST_LLM_KEY"), environ=ENV)
    result = await provider.generate(make_request(), schema, make_lease())
    assert not result.ok and result.error_class == ModelErrorClass.INVALID_SCHEMA
    assert result.data is not None
    assert "$.items[0]: expected type integer" in (result.error_message or "")
    assert "unexpected properties ['extra']" in (result.error_message or "")


@pytest.mark.req("FR-05", "FT-13")
@respx.mock
async def test_attachments_need_vision_and_supported_media(schema, make_request, make_lease, valid_output) -> None:
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=openai_reply(json.dumps(valid_output)))
    )
    image = ModelAttachment(
        artifact_id="a1",
        media_type="image/png",
        classification=DataClassification.PROJECT_SANITIZED,
        bytes_b64="iVBORw0KGgo=",
    )
    pdf = ModelAttachment(
        artifact_id="a2",
        media_type="application/pdf",
        classification=DataClassification.PROJECT_SANITIZED,
        bytes_b64="JVBERi0=",
    )
    provider = OpenAIProvider(ProviderConfig(kind="openai", model="m", api_key_ref="TEST_LLM_KEY"), environ=ENV)
    ok = await provider.generate(make_request(attachments=[image]), schema, make_lease())
    assert ok.ok
    content = json.loads(route.calls.last.request.content)["messages"][-1]["content"]
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
    bad = await provider.generate(make_request(attachments=[pdf]), schema, make_lease())
    assert bad.error_class == ModelErrorClass.UNSUPPORTED_MEDIA
    no_vision = OpenAIProvider(
        ProviderConfig(kind="openai", model="m", api_key_ref="TEST_LLM_KEY", supports_vision=False), environ=ENV
    )
    denied = await no_vision.generate(make_request(attachments=[image]), schema, make_lease())
    assert denied.error_class == ModelErrorClass.UNSUPPORTED_MEDIA
    assert route.call_count == 1


@pytest.mark.req("T-27")
@respx.mock
async def test_response_size_limit(schema, make_request, make_lease) -> None:
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, content=b"{" + b" " * 5000 + b"}")
    )
    provider = OpenAIProvider(
        ProviderConfig(kind="openai", model="m", api_key_ref="TEST_LLM_KEY", max_response_bytes=1024), environ=ENV
    )
    result = await provider.generate(make_request(), schema, make_lease())
    assert result.error_class == ModelErrorClass.INVALID_SCHEMA
    assert "size limit" in (result.error_message or "")


# ------------------------------------------------------------------------------------------- anthropic
@pytest.mark.req("FR-45", "FP-23")
@respx.mock
async def test_anthropic_forced_tool_use(schema, make_request, make_lease, valid_output) -> None:
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(200, json=anthropic_reply(valid_output))
    )
    provider = AnthropicProvider(
        ProviderConfig(kind="anthropic", model="model-from-config", api_key_ref="env:TEST_LLM_KEY"), environ=ENV
    )
    caps = await provider.capabilities()
    assert caps.locality == ProviderLocality.REMOTE and caps.provider == "anthropic"
    result = await provider.generate(make_request(), schema, make_lease())
    assert result.ok and result.data == valid_output
    assert result.usage.input_tokens == 90 and result.usage.output_tokens == 25
    request = route.calls.last.request
    body = json.loads(request.content)
    assert body["model"] == "model-from-config"
    assert body["tool_choice"] == {"type": "tool", "name": "emit_structured_result"}
    assert body["tools"][0]["input_schema"] == schema
    assert body["system"] == "You return JSON only."
    assert [m["role"] for m in body["messages"]] == ["user"]
    assert request.headers["x-api-key"] == KEY
    assert request.headers["anthropic-version"] == "2023-06-01"


@pytest.mark.req("T-27")
@respx.mock
async def test_anthropic_overloaded_retries_and_error_classes(
    schema, make_request, make_lease, valid_output, sleeper, no_sleep
) -> None:
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        side_effect=[
            httpx.Response(529, json={"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}),
            httpx.Response(200, json=anthropic_reply(valid_output)),
            httpx.Response(403, json={"type": "error", "error": {"type": "permission_error", "message": "no"}}),
            httpx.Response(200, json=anthropic_reply(None, stop="max_tokens")),
            httpx.Response(
                200, json={"content": [{"type": "text", "text": "hello"}], "stop_reason": "end_turn", "usage": {}}
            ),
        ]
    )
    provider = AnthropicProvider(
        ProviderConfig(kind="anthropic", model="m", api_key_ref="TEST_LLM_KEY"), environ=ENV, sleep=sleeper
    )
    assert (await provider.generate(make_request(), schema, make_lease())).ok
    assert no_sleep == [0.5]
    assert (
        await provider.generate(make_request(), schema, make_lease())
    ).error_class == ModelErrorClass.DENIED_BY_POLICY
    assert (await provider.generate(make_request(), schema, make_lease())).error_class == ModelErrorClass.INVALID_SCHEMA
    assert (await provider.generate(make_request(), schema, make_lease())).error_class == ModelErrorClass.INVALID_SCHEMA
    assert route.call_count == 5


@pytest.mark.req("FR-45")
@respx.mock
async def test_anthropic_image_blocks(schema, make_request, make_lease, valid_output) -> None:
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(200, json=anthropic_reply(valid_output))
    )
    image = ModelAttachment(
        artifact_id="a1",
        media_type="image/jpeg",
        classification=DataClassification.PROJECT_SANITIZED,
        bytes_b64="/9j/4AAQ",
    )
    provider = AnthropicProvider(ProviderConfig(kind="anthropic", model="m", api_key_ref="TEST_LLM_KEY"), environ=ENV)
    assert (await provider.generate(make_request(attachments=[image]), schema, make_lease())).ok
    blocks = json.loads(route.calls.last.request.content)["messages"][0]["content"]
    assert blocks[0]["type"] == "image" and blocks[0]["source"]["media_type"] == "image/jpeg"
    assert blocks[-1]["type"] == "text"


# ------------------------------------------------------------------------------------------- factory
@pytest.mark.req("FR-45")
def test_factory_builds_each_kind() -> None:
    assert isinstance(get_provider(ProviderConfig(kind="ollama", model="m")), OllamaProvider)
    assert isinstance(
        get_provider(ProviderConfig(kind="openai_compatible", base_url="http://localhost:1234", model="m")),
        OpenAICompatibleProvider,
    )
    assert isinstance(get_provider(ProviderConfig(kind="openai", model="m", api_key_ref="K")), OpenAIProvider)
    assert isinstance(get_provider(ProviderConfig(kind="anthropic", model="m", api_key_ref="K")), AnthropicProvider)
    assert type(get_provider(ProviderConfig(kind="mock", model="m"))).__name__ == "MockProvider"


@pytest.mark.req("T-27", "NFR-14")
async def test_budget_exhausted_provider_makes_no_request(schema, make_request, make_lease) -> None:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post("https://api.anthropic.com/v1/messages")
        provider = AnthropicProvider(
            ProviderConfig(kind="anthropic", model="m", api_key_ref="TEST_LLM_KEY"), environ=ENV
        )
        result = await provider.generate(make_request(), schema, make_lease(calls=0))
        assert result.error_class == ModelErrorClass.QUOTA
        assert not route.called
