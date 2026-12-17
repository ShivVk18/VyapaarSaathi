"""Builds the configured LLM client from settings. None means rules only."""

from functools import lru_cache

from src.core.config import settings
from src.services.ai.base import CircuitBreaker, StructuredLLM


@lru_cache(maxsize=1)
def get_llm() -> StructuredLLM | None:
    provider_name = settings.AI_LLM_PROVIDER
    if provider_name == "none":
        return None
    if provider_name == "openai":
        from src.services.ai.providers.openai_provider import OpenAICompatibleProvider

        api_key = settings.AI_LLM_API_KEY.get_secret_value() if settings.AI_LLM_API_KEY else None
        provider = OpenAICompatibleProvider(
            model=settings.AI_LLM_MODEL or "", api_key=api_key, base_url=settings.AI_LLM_BASE_URL
        )
    else:
        from src.services.ai.providers.ollama_provider import OllamaProvider

        provider = OllamaProvider(model=settings.AI_LLM_MODEL or "", base_url=settings.AI_LLM_BASE_URL)
    return StructuredLLM(
        provider,
        mode=settings.AI_LLM_STRUCTURED_OUTPUT,
        timeout=settings.AI_LLM_TIMEOUT_SECONDS,
        max_retries=settings.AI_LLM_MAX_RETRIES,
        temperature=settings.AI_LLM_TEMPERATURE,
        repair_attempts=settings.AI_LLM_REPAIR_ATTEMPTS,
        breaker=CircuitBreaker(settings.AI_LLM_CIRCUIT_FAILURE_THRESHOLD, settings.AI_LLM_CIRCUIT_RESET_SECONDS),
    )
