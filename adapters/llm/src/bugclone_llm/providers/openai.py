# SPDX-License-Identifier: Apache-2.0
"""OpenAI-compatible (``/v1/chat/completions`` + ``response_format: json_schema``) and OpenAI providers."""

from __future__ import annotations

import re
from typing import Any

from bugclone_domain.enums import ModelErrorClass
from bugclone_domain.models.llm import ModelCapabilities, SanitizedModelRequest
from bugclone_llm.errors import ModelError
from bugclone_llm.providers.base import BaseProvider, RawCompletion, image_attachments, split_system
from bugclone_llm.schema_tools import is_strict_compatible

_SCHEMA_NAME_RE = re.compile(r"[^A-Za-z0-9_-]")
DEFAULT_COMPAT_CONTEXT = 8192
DEFAULT_OPENAI_CONTEXT = 128_000


def chat_completions_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/v1"):
        return f"{base}/chat/completions"
    return f"{base}/v1/chat/completions"


class OpenAICompatibleProvider(BaseProvider):
    """Any server implementing the OpenAI Chat Completions API (vLLM, llama.cpp, LM Studio, gateways)."""

    kind = "openai_compatible"
    max_tokens_field = "max_tokens"
    default_context = DEFAULT_COMPAT_CONTEXT
    default_vision = False

    async def capabilities(self) -> ModelCapabilities:
        caps = await super().capabilities()
        vision = self.default_vision if self.config.supports_vision is None else self.config.supports_vision
        return caps.model_copy(
            update={
                "supports_vision": vision,
                "supports_tools": True,
                "context_limit": self.config.context_limit or self.default_context,
            }
        )

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        key = self._api_key()
        if key is not None:
            headers["Authorization"] = f"Bearer {key.get_secret_value()}"
        return headers

    def _messages(self, request: SanitizedModelRequest) -> list[dict[str, Any]]:
        system, turns = split_system(request)
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.extend({"role": role, "content": content} for role, content in turns)
        images = image_attachments(request)
        if images:
            last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
            parts: list[dict[str, Any]] = [{"type": "text", "text": messages[last_user]["content"]}]
            parts.extend(
                {"type": "image_url", "image_url": {"url": f"data:{a.media_type};base64,{a.bytes_b64}"}} for a in images
            )
            messages[last_user]["content"] = parts
        return messages

    async def _complete(
        self, request: SanitizedModelRequest, schema: dict[str, Any], caps: ModelCapabilities
    ) -> RawCompletion:
        name = _SCHEMA_NAME_RE.sub("_", f"bugclone_{request.purpose}")[:64]
        body: dict[str, Any] = {
            "model": self.config.model,
            "messages": self._messages(request),
            "temperature": request.temperature,
            self.max_tokens_field: request.max_output_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": name, "schema": schema, "strict": is_strict_compatible(schema)},
            },
        }
        url = chat_completions_url(self.config.effective_base_url() or "")
        reply = await self._post_json(url, self._headers(), body)
        data = reply.body
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ModelError(ModelErrorClass.INVALID_SCHEMA, "provider response has no choices", retryable=False)
        choice = choices[0]
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        content = message.get("content")
        return RawCompletion(
            text=content if isinstance(content, str) else None,
            input_tokens=int(usage.get("prompt_tokens") or 0),
            output_tokens=int(usage.get("completion_tokens") or 0),
            truncated=choice.get("finish_reason") == "length",
            refused=bool(message.get("refusal")) or choice.get("finish_reason") == "content_filter",
        )


class OpenAIProvider(OpenAICompatibleProvider):
    """OpenAI cloud API (always REMOTE). The model id comes from configuration only."""

    kind = "openai"
    max_tokens_field = "max_completion_tokens"
    default_context = DEFAULT_OPENAI_CONTEXT
    default_vision = True
