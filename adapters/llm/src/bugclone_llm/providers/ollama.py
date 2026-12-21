# SPDX-License-Identifier: Apache-2.0
"""Ollama provider: ``POST /api/chat`` with a JSON-schema ``format`` (structured outputs)."""

from __future__ import annotations

from typing import Any

from bugclone_domain.enums import ModelErrorClass, ProviderLocality
from bugclone_domain.models.llm import ModelCapabilities, SanitizedModelRequest
from bugclone_llm.errors import ModelError
from bugclone_llm.providers.base import BaseProvider, RawCompletion, image_attachments, split_system

DEFAULT_OLLAMA_CONTEXT = 8192


class OllamaProvider(BaseProvider):
    kind = "ollama"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._caps: ModelCapabilities | None = None

    def _base(self) -> str:
        return (self.config.effective_base_url() or "").rstrip("/")

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        key = self._api_key()
        if key is not None:
            headers["Authorization"] = f"Bearer {key.get_secret_value()}"
        return headers

    async def capabilities(self) -> ModelCapabilities:
        if self._caps is not None:
            return self._caps
        base = await super().capabilities()
        vision = self.config.supports_vision
        context = self.config.context_limit
        # Model metadata is queried only for local servers (no metadata egress before approval).
        if base.locality == ProviderLocality.LOCAL and (vision is None or context is None):
            info = await self._show()
            if info is not None:
                caps_list = info.get("capabilities")
                if vision is None and isinstance(caps_list, list):
                    vision = "vision" in caps_list
                model_info = info.get("model_info")
                if context is None and isinstance(model_info, dict):
                    for key, value in model_info.items():
                        if str(key).endswith(".context_length") and isinstance(value, int) and value > 0:
                            context = value
                            break
        self._caps = base.model_copy(
            update={
                "supports_vision": bool(vision),
                "context_limit": context or DEFAULT_OLLAMA_CONTEXT,
            }
        )
        return self._caps

    async def _show(self) -> dict[str, Any] | None:
        try:
            reply = await self._post_json(f"{self._base()}/api/show", self._headers(), {"model": self.config.model})
        except ModelError:
            return None
        return reply.body

    async def _complete(
        self, request: SanitizedModelRequest, schema: dict[str, Any], caps: ModelCapabilities
    ) -> RawCompletion:
        system, turns = split_system(request)
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.extend({"role": role, "content": content} for role, content in turns)
        images = [a.bytes_b64 for a in image_attachments(request)]
        if images:
            last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
            messages[last_user]["images"] = images
        body = {
            "model": self.config.model,
            "messages": messages,
            "stream": False,
            "format": schema,
            "options": {"temperature": request.temperature, "num_predict": request.max_output_tokens},
        }
        reply = await self._post_json(f"{self._base()}/api/chat", self._headers(), body)
        data = reply.body
        message = data.get("message")
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            raise ModelError(ModelErrorClass.INVALID_SCHEMA, "ollama response has no message content", retryable=False)
        return RawCompletion(
            text=message["content"],
            input_tokens=int(data.get("prompt_eval_count") or 0),
            output_tokens=int(data.get("eval_count") or 0),
            truncated=data.get("done_reason") == "length",
        )

    def _error_fields(self, body: Any) -> tuple[str | None, str | None]:
        # Ollama returns {"error": "<free text>"}; classify by status only, never echo the text.
        if isinstance(body, dict) and isinstance(body.get("error"), str):
            return "ollama_error", None
        return super()._error_fields(body)
