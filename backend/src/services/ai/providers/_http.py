"""Shared HTTP handling: maps transport and status failures to LLM errors."""

from typing import Any

import httpx

from src.services.ai.base import (
    LLMConfigurationError,
    LLMRequestError,
    LLMUnavailableError,
)


RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})


def post_json(
    client: httpx.Client, url: str, *, body: dict[str, Any], headers: dict[str, str], timeout: float
) -> dict[str, Any]:
    try:
        response = client.post(url, json=body, headers=headers, timeout=timeout)
    except httpx.TimeoutException:
        raise LLMUnavailableError("LLM request timed out") from None
    except httpx.TransportError as exc:
        raise LLMUnavailableError(f"LLM connection failed ({type(exc).__name__})") from None

    if response.status_code in RETRYABLE_STATUS:
        raise LLMUnavailableError(f"LLM provider returned HTTP {response.status_code}")
    if response.status_code in (401, 403):
        raise LLMConfigurationError(f"LLM provider rejected credentials (HTTP {response.status_code})")
    if response.status_code >= 400:
        # The body may echo the request; only the status is reported.
        raise LLMRequestError(f"LLM provider rejected the request (HTTP {response.status_code})")
    try:
        return response.json()
    except ValueError:
        raise LLMRequestError("LLM provider returned a non-JSON response") from None
