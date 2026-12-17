"""
OpenAI-compatible Chat Completions provider.

Works with OpenAI and with servers implementing the same API (set
AI_LLM_BASE_URL). Structured output uses response_format json_schema when
available; set AI_LLM_STRUCTURED_OUTPUT=json_object or prompt for servers
or models that do not support it.
"""

from typing import Any

import httpx

from src.services.ai.base import ChatMessage, Completion, LLMConfigurationError, LLMRequestError, StructuredMode
from src.services.ai.providers._http import post_json


DEFAULT_BASE_URL = "https://api.openai.com/v1"


class OpenAICompatibleProvider:
    name = "openai"

    def __init__(self, *, model: str, api_key: str | None, base_url: str | None = None,
                 client: httpx.Client | None = None) -> None:
        if not model:
            raise LLMConfigurationError("AI_LLM_MODEL is required for the openai provider")
        self.model = model
        self._api_key = api_key  # never logged or included in errors
        self._url = (base_url or DEFAULT_BASE_URL).rstrip("/") + "/chat/completions"
        self._client = client or httpx.Client()

    def __repr__(self) -> str:  # keep the key out of reprs and tracebacks
        return f"OpenAICompatibleProvider(model={self.model!r})"

    def supported_modes(self) -> tuple[StructuredMode, ...]:
        return ("json_schema", "json_object", "prompt")

    def complete(self, messages: list[ChatMessage], *, mode: StructuredMode, schema: dict[str, Any],
                 schema_name: str, timeout: float, temperature: float) -> Completion:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "temperature": temperature,
        }
        if mode == "json_schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "schema": schema, "strict": False},
            }
        elif mode == "json_object":
            body["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        data = post_json(self._client, self._url, body=body, headers=headers, timeout=timeout)
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise LLMRequestError("Unexpected response shape from provider") from None
        if not isinstance(content, str):
            raise LLMRequestError("Provider returned no text content")
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return Completion(
            text=content,
            model_version=data.get("model") if isinstance(data.get("model"), str) else None,
            input_tokens=_int(usage.get("prompt_tokens")),
            output_tokens=_int(usage.get("completion_tokens")),
        )


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and value >= 0 else None
