# SPDX-License-Identifier: Apache-2.0
"""Anthropic Messages API provider. Structured output is obtained via forced tool use: a single tool
whose ``input_schema`` is the requested schema and ``tool_choice`` pinned to that tool. The model
id always comes from configuration (``BUGCLONE_LLM_MODEL``); nothing is hardcoded."""

from __future__ import annotations

from typing import Any

from bugclone_domain.enums import ModelErrorClass
from bugclone_domain.models.llm import ModelCapabilities, SanitizedModelRequest
from bugclone_llm.errors import ModelError
from bugclone_llm.providers.base import BaseProvider, RawCompletion, image_attachments, split_system

ANTHROPIC_VERSION = "2023-06-01"
TOOL_NAME = "emit_structured_result"
DEFAULT_ANTHROPIC_CONTEXT = 200_000


class AnthropicProvider(BaseProvider):
    kind = "anthropic"

    async def capabilities(self) -> ModelCapabilities:
        caps = await super().capabilities()
        return caps.model_copy(
            update={
                "supports_vision": True if self.config.supports_vision is None else self.config.supports_vision,
                "supports_tools": True,
                "context_limit": self.config.context_limit or DEFAULT_ANTHROPIC_CONTEXT,
            }
        )

    def _headers(self) -> dict[str, str]:
        key = self._api_key()
        if key is None:
            raise ModelError(ModelErrorClass.UNAVAILABLE, "anthropic provider requires api_key_ref", retryable=False)
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "anthropic-version": ANTHROPIC_VERSION,
            "x-api-key": key.get_secret_value(),
        }

    def _messages(self, request: SanitizedModelRequest) -> tuple[str, list[dict[str, Any]]]:
        system, turns = split_system(request)
        messages: list[dict[str, Any]] = [{"role": role, "content": content} for role, content in turns]
        images = image_attachments(request)
        if images:
            last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
            blocks: list[dict[str, Any]] = [
                {"type": "image", "source": {"type": "base64", "media_type": a.media_type, "data": a.bytes_b64}}
                for a in images
            ]
            blocks.append({"type": "text", "text": messages[last_user]["content"]})
            messages[last_user]["content"] = blocks
        return system, messages

    async def _complete(
        self, request: SanitizedModelRequest, schema: dict[str, Any], caps: ModelCapabilities
    ) -> RawCompletion:
        system, messages = self._messages(request)
        body: dict[str, Any] = {
            "model": self.config.model,
            "max_tokens": request.max_output_tokens,
            "temperature": min(request.temperature, 1.0),
            "messages": messages,
            "tools": [
                {
                    "name": TOOL_NAME,
                    "description": "Return the complete result as structured JSON that satisfies the input schema.",
                    "input_schema": schema,
                }
            ],
            "tool_choice": {"type": "tool", "name": TOOL_NAME},
        }
        if system:
            body["system"] = system
        base = (self.config.effective_base_url() or "").rstrip("/")
        reply = await self._post_json(f"{base}/v1/messages", self._headers(), body)
        data = reply.body
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        stop_reason = data.get("stop_reason")
        tool_input: dict[str, Any] | None = None
        for block in data.get("content") or []:
            if (
                isinstance(block, dict)
                and block.get("type") == "tool_use"
                and block.get("name") == TOOL_NAME
                and isinstance(block.get("input"), dict)
            ):
                tool_input = block["input"]
                break
        if tool_input is None:
            if stop_reason == "refusal":
                return RawCompletion(refused=True, input_tokens=input_tokens, output_tokens=output_tokens)
            if stop_reason == "max_tokens":
                return RawCompletion(truncated=True, input_tokens=input_tokens, output_tokens=output_tokens)
            raise ModelError(
                ModelErrorClass.INVALID_SCHEMA, "anthropic response contains no structured tool result", retryable=False
            )
        return RawCompletion(
            data=tool_input,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            truncated=stop_reason == "max_tokens",
        )

    def _error_fields(self, body: Any) -> tuple[str | None, str | None]:
        if isinstance(body, dict) and isinstance(body.get("error"), dict):
            etype = body["error"].get("type")
            return (str(etype)[:60] if etype else None, None)
        return None, None
