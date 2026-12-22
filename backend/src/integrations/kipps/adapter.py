"""
Kipps.AI as a MessagingProvider.

What the documentation supports (checked 2026-12-17):
  - template sends:      yes, POST /integrations/whatsapp-agent/send-template/
                         (the documented external/ path refuses API keys)
  - free-form text:      no API. Kipps sends session text only as its own
                         agent's reply or from a person in its Inbox.
  - delivery receipts:   no API for individual messages.
  - idempotency key:     none documented; the send response is untyped and
                         has no documented message id.

So send_text raises UnsupportedByProvider: AI replies are stored, marked
UNSUPPORTED and visible to staff, instead of being sent through an
undocumented call. Quotations and follow-ups carry an approved template and
are sent with it.

Template variables: the spec gives `parameters` no schema. Kipps.AI turns
each key of `parameters` into a WhatsApp template component of that type, so
the values go as {"body": [v1, v2, ...]} (confirmed live 2026-12-22: Meta
accepted the request and answered about the number, not the format). GET
.../template-fields/ names the fields ("body_1", "header_1"...), which says
how many values a template takes and which component each belongs to.
"""

from typing import Any
from uuid import UUID

from src.core.config import settings
from src.integrations.kipps.client import KippsClient
from src.integrations.kipps.schemas import ExternalWhatsAppSendTemplateRequest
from src.integrations.messaging import ProviderError, SendResult, UnsupportedByProvider


class KippsMessagingProvider:
    name = "kipps"
    supports_text = False
    supports_delivery_status = False
    connected = True

    def __init__(self, client: KippsClient | None = None, *, agent_uuid: str | None = None) -> None:
        self._client = client
        self._fields: dict[str, list[str]] = {}
        self._agent_fields: dict[str, dict[str, list[str]]] = {}
        self._agent_uuid = agent_uuid if agent_uuid is not None else settings.KIPPS_WHATSAPP_AGENT_UUID

    @property
    def client(self) -> KippsClient:
        if self._client is None:
            self._client = KippsClient.from_settings()
        return self._client

    def for_agent(self, agent_uuid: UUID | None) -> "KippsMessagingProvider":
        """The same connection, sending as one distributor's agent. None: nothing can be sent."""
        bound = KippsMessagingProvider(self.client, agent_uuid=str(agent_uuid) if agent_uuid else "")
        bound.connected = agent_uuid is not None
        bound._fields = self._agent_fields.setdefault(bound._agent_uuid, {})
        return bound

    def _component_parameters(self, template_name: str, values: list[str]) -> dict[str, list[str]]:
        """Positional values -> {"body": [...]} (or "header" too), in the template's field order."""
        names = self._fields.get(template_name)
        if names is None:
            fields = self.client.template_fields(template_name, self._agent_uuid or None)
            names = self._fields[template_name] = [f.name for f in fields]
        if len(names) != len(values):
            self._fields.pop(template_name, None)  # the template may be corrected and re-synced
            raise ProviderError("KIPPS_TEMPLATE_MISMATCH",
                                f"template has {len(names)} fields, {len(values)} values given", retryable=False)
        components: dict[str, list[str]] = {}
        for name, value in zip(names, values, strict=True):
            components.setdefault(name.rsplit("_", 1)[0].lower() if "_" in name else "body", []).append(value)
        return components

    def send_text(self, *, to_phone: str, text: str, idempotency_key: str) -> SendResult:
        raise UnsupportedByProvider(
            "Kipps.AI documents no API for free-form WhatsApp messages (template sends only)")

    def send_template(self, *, to_phone: str, template_name: str, parameters: Any,
                      idempotency_key: str) -> SendResult:
        if not self.connected:
            raise UnsupportedByProvider("this distributor has no connected WhatsApp number")
        request = ExternalWhatsAppSendTemplateRequest(
            template_name=template_name,
            to=to_phone,
            agent_uuid=UUID(self._agent_uuid) if self._agent_uuid else None,
            parameters=self._component_parameters(template_name, parameters) if isinstance(parameters, list) else parameters,
        )
        self.client.send_template(request)
        # The documented response is an untyped object: nothing is read from it.
        return SendResult()
