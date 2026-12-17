"""
Ollama provider (local or self-hosted models) via POST /api/chat.

Structured output: "format" takes a JSON schema (json_schema mode) or
"json" (json_object mode). Small models follow schemas imperfectly, which
is why every answer is still validated and grounded by the caller.
"""

from typing import Any

import httpx

from src.services.ai.base import ChatMessage, Completion, LLMConfigurationError, LLMRequestError, StructuredMode
from src.services.ai.providers._http import post_json


DEFAULT_BASE_URL = "http://localhost:11434"


class OllamaProvider:
    name = "ollama"

    def __init__(self, *, model: str, base_url: str | None = None, client: httpx.Client | None = None) -> None:
        if not model:
            raise LLMConfigurationError("AI_LLM_MODEL is required for the ollama provider")
        self.model = model
        self._url = (base_url or DEFAULT_BASE_URL).rstrip("/") + "/api/chat"
        self._client = client or httpx.Client()

    def supported_modes(self) -> tuple[StructuredMode, ...]:
        return ("json_schema", "json_object", "prompt")

    def complete(self, messages: list[ChatMessage], *, mode: StructuredMode, schema: dict[str, Any],
                 schema_name: str, timeout: float, temperature: float) -> Completion:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "stream": False,
            "options": {"temperature": temperature},
        }
        if mode == "json_schema":
            body["format"] = schema
        elif mode == "json_object":
            body["format"] = "json"
        data = post_json(self._client, self._url, body=body, headers={}, timeout=timeout)
        try:
            content = data["message"]["content"]
        except (KeyError, TypeError):
            raise LLMRequestError("Unexpected response shape from Ollama") from None
        if not isinstance(content, str):
            raise LLMRequestError("Ollama returned no text content")
        return Completion(
            text=content,
            model_version=(data.get("model") if isinstance(data.get("model"), str) else None),
            input_tokens=_int(data.get("prompt_eval_count")),
            output_tokens=_int(data.get("eval_count")),
        )


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and value >= 0 else None
