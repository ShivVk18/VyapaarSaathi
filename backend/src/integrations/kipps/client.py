"""
HTTP client for the documented Kipps.AI developer API.

Authentication (https://docs.kipps.ai/developer-api):
    Authorization: Api-Key <key>

Operations used (OpenAPI: https://backend.kipps.ai/api/schema/):
    GET  /test/                                          credential check (developer-api page)
    GET  /integrations/external/whatsapp/agents/
    GET  /integrations/external/whatsapp/templates/?agent_uuid=
    GET  /integrations/external/whatsapp/template-fields/?template_id=&agent_uuid=
    POST /integrations/whatsapp-agent/send-template/      template send (see send_template)
    GET  /integrations/whatsapp-conversation-by-number/?agent=    incoming messages (kipps_poller)
    GET  /api/v1/contacts/contacts/?search=              find a contact by phone
    GET  /api/v1/contacts/contacts/{id}/
    POST /api/v1/contacts/contacts/                      create
    PATCH /api/v1/contacts/contacts/{id}/                partial update
    GET, POST /api/v1/contacts/custom-fields/            set-up only (src.cli kipps-setup)
    GET, POST /api/v1/contacts/tags/                     set-up only

The key is never logged or put into an error message. Errors never carry
the response body (it may echo recipient data); only the HTTP status and,
for a send, WhatsApp's numeric error code (e.g. 131037).
"""

import re
from typing import Any

import httpx
from pydantic import TypeAdapter, ValidationError

from src.core.config import settings
from src.integrations.kipps.schemas import (
    Contact,
    ContactWriteRequest,
    ConversationPage,
    CustomField,
    ExternalWhatsAppAgent,
    ExternalWhatsAppSendTemplateRequest,
    ExternalWhatsAppTemplate,
    ExternalWhatsAppTemplateField,
    PaginatedContacts,
    Tag,
)
from src.integrations.messaging import ProviderError

_AGENTS = TypeAdapter(list[ExternalWhatsAppAgent])
_TEMPLATES = TypeAdapter(list[ExternalWhatsAppTemplate])
_FIELDS = TypeAdapter(list[ExternalWhatsAppTemplateField])
_CONVERSATIONS = TypeAdapter(ConversationPage)
_CONTACT = TypeAdapter(Contact)
_CONTACTS = TypeAdapter(PaginatedContacts)
_TAGS = TypeAdapter(list[Tag])
_CUSTOM_FIELDS = TypeAdapter(list[CustomField])

CONTACTS = "/api/v1/contacts/contacts/"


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


# WhatsApp (Meta) errors that Kipps.AI passes on, e.g. "(#131037) WhatsApp provided number needs ...".
_WHATSAPP_CODE = re.compile(r"\(#(\d{3,7})\)")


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

    def _request(self, method: str, path: str, *, whatsapp_code: bool = False, **kwargs: Any) -> Any:
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.TimeoutException:
            raise ProviderError("KIPPS_TIMEOUT", "Kipps.AI did not respond in time", retryable=True) from None
        except httpx.TransportError as exc:
            raise ProviderError("KIPPS_UNREACHABLE", f"Kipps.AI unreachable: {type(exc).__name__}",
                                retryable=True) from None
        if response.status_code >= 400:
            error = classify_status(response.status_code)
            found = _WHATSAPP_CODE.search(response.text) if whatsapp_code else None
            if found:  # only the number: the body may echo the recipient
                error = ProviderError(error.code, f"{error.message} (WhatsApp error {found.group(1)})",
                                      retryable=error.retryable, status_code=error.status_code)
            raise error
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
        """
        POST /integrations/whatsapp-agent/send-template/. The documented
        /integrations/external/whatsapp/send-template/ takes the same body but
        answers every API-key request with 500 "User is not authenticated."
        (checked live 2026-12-22, two keys); this one sends.
        """
        body = request.model_dump(mode="json", exclude_none=True)
        data = self._request("POST", "/integrations/whatsapp-agent/send-template/", json=body, whatsapp_code=True)
        if not isinstance(data, dict):
            raise ProviderError("KIPPS_BAD_RESPONSE", "Kipps.AI response is not an object", retryable=False)
        return data

    def list_conversations(self, agent_uuid: str, *, page: int = 1, page_size: int = 100) -> ConversationPage:
        params = {"agent": agent_uuid, "page": page, "page_size": page_size}
        return self._parse(_CONVERSATIONS, self._request(
            "GET", "/integrations/whatsapp-conversation-by-number/", params=params))

    # --- CMS ---------------------------------------------------------------------

    def search_contacts(self, search: str) -> list[Contact]:
        data = self._request("GET", CONTACTS, params={"search": search, "page": 1, "page_size": 50})
        return self._parse(_CONTACTS, data).results

    def get_contact(self, contact_id: str) -> Contact:
        return self._parse(_CONTACT, self._request("GET", f"{CONTACTS}{contact_id}/"))

    def create_contact(self, request: ContactWriteRequest) -> None:
        """The documented 201 body (ContactCreateUpdate) has no id: look the contact up afterwards."""
        self._request("POST", CONTACTS, json=request.model_dump(mode="json", exclude_none=True))

    def update_contact(self, contact_id: str, request: ContactWriteRequest) -> None:
        self._request("PATCH", f"{CONTACTS}{contact_id}/", json=request.model_dump(mode="json", exclude_none=True))

    def list_custom_fields(self) -> list[CustomField]:
        return self._parse(_CUSTOM_FIELDS, self._request("GET", "/api/v1/contacts/custom-fields/"))

    def create_custom_field(self, name: str, field_type: str = "text") -> None:
        self._request("POST", "/api/v1/contacts/custom-fields/", json={"name": name, "type": field_type})

    def list_tags(self) -> list[Tag]:
        return self._parse(_TAGS, self._request("GET", "/api/v1/contacts/tags/"))

    def create_tag(self, name: str) -> None:
        self._request("POST", "/api/v1/contacts/tags/", json={"name": name})
