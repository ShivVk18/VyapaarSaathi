"""
HTTP client for the documented Kipps.AI developer API.

Authentication (https://docs.kipps.ai/developer-api):
    Authorization: Api-Key <key>

Operations used (OpenAPI: https://backend.kipps.ai/api/schema/):
    GET  /test/                                          credential check (developer-api page)
    GET  /integrations/external/whatsapp/agents/
    GET  /integrations/external/whatsapp/templates/?agent_uuid=
    GET  /integrations/external/whatsapp/template-fields/?template_id=&agent_uuid=
    POST /integrations/external/whatsapp/send-template/

The key is never logged or put into an error message. Errors never carry
the response body (it may echo recipient data); only the HTTP status.
"""

from typing import Any

import httpx
from pydantic import TypeAdapter, ValidationError

from src.core.config import settings
from src.integrations.kipps.schemas import (
    ExternalWhatsAppAgent,
    ExternalWhatsAppSendTemplateRequest,
    ExternalWhatsAppTemplate,
    ExternalWhatsAppTemplateField,
)
from src.integrations.messaging import ProviderError

_AGENTS = TypeAdapter(list[ExternalWhatsAppAgent])
_TEMPLATES = TypeAdapter(list[ExternalWhatsAppTemplate])
_FIELDS = TypeAdapter(list[ExternalWhatsAppTemplateField])


def classify_status(status_code: int) -> ProviderError:
    """Map an HTTP error status to a ProviderError (retryable or not)."""
    if status_code == 429:
        return ProviderError("KIPPS_RATE_LIMITED", "Kipps.AI rate limit", retryable=True, status_code=429)
    if status_code >= 500:
        return ProviderError("KIPPS_SERVER_ERROR", f"Kipps.AI returned {status_code}", retryable=True,
                             status_code=status_code)
    if status_code in (401, 403):
        return ProviderError("KIPPS_AUTH_FAILED", "Kipps.AI rejected the API key", retryable=False,
                             status_code=status_code)
    return ProviderError("KIPPS_REQUEST_REJECTED", f"Kipps.AI returned {status_code}", retryable=False,
                         status_code=status_code)


class KippsClient:
    def __init__(self, *, api_key: str, base_url: str | None = None, timeout: float | None = None,
                 transport: httpx.BaseTransport | None = None) -> None:
        if not api_key:
            raise ValueError("Kipps.AI API key is required")
        self._client = httpx.Client(
            base_url=(base_url or settings.KIPPS_API_BASE_URL).rstrip("/"),
            timeout=timeout or settings.KIPPS_TIMEOUT_SECONDS,
            headers={"Authorization": f"Api-Key {api_key}", "Accept": "application/json"},
            transport=transport,
        )

    @classmethod
    def from_settings(cls) -> "KippsClient":
        if settings.KIPPS_API_KEY is None:
            raise ValueError("KIPPS_API_KEY is not configured")
        return cls(api_key=settings.KIPPS_API_KEY.get_secret_value())

    def close(self) -> None:
        self._client.close()

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.TimeoutException:
            raise ProviderError("KIPPS_TIMEOUT", "Kipps.AI did not respond in time", retryable=True) from None
        except httpx.TransportError as exc:
            raise ProviderError("KIPPS_UNREACHABLE", f"Kipps.AI unreachable: {type(exc).__name__}",
                                retryable=True) from None
        if response.status_code >= 400:
            raise classify_status(response.status_code)
        try:
            return response.json()
        except ValueError:
            raise ProviderError("KIPPS_BAD_RESPONSE", "Kipps.AI response is not JSON", retryable=False,
                                status_code=response.status_code) from None

    def _parse(self, adapter: TypeAdapter, data: Any):
        try:
            return adapter.validate_python(data)
        except ValidationError:
            raise ProviderError("KIPPS_BAD_RESPONSE", "Kipps.AI response does not match its schema",
                                retryable=False) from None

    # --- documented operations -------------------------------------------------

    def test_credentials(self) -> bool:
        """GET /test/ -> {"message": "Credentials are valid."} for a valid key."""
        self._request("GET", "/test/")
        return True

    def list_whatsapp_agents(self) -> list[ExternalWhatsAppAgent]:
        return self._parse(_AGENTS, self._request("GET", "/integrations/external/whatsapp/agents/"))

    def list_templates(self, agent_uuid: str | None = None) -> list[ExternalWhatsAppTemplate]:
        params = {"agent_uuid": agent_uuid} if agent_uuid else None
        return self._parse(_TEMPLATES, self._request("GET", "/integrations/external/whatsapp/templates/",
                                                     params=params))

    def template_fields(self, template_id: str, agent_uuid: str | None = None) -> list[ExternalWhatsAppTemplateField]:
        params = {"template_id": template_id, **({"agent_uuid": agent_uuid} if agent_uuid else {})}
        return self._parse(_FIELDS, self._request("GET", "/integrations/external/whatsapp/template-fields/",
                                                  params=params))

    def send_template(self, request: ExternalWhatsAppSendTemplateRequest) -> dict[str, Any]:
        body = request.model_dump(mode="json", exclude_none=True)
        data = self._request("POST", "/integrations/external/whatsapp/send-template/", json=body)
        if not isinstance(data, dict):
            raise ProviderError("KIPPS_BAD_RESPONSE", "Kipps.AI response is not an object", retryable=False)
        return data
