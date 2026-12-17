"""
Kipps.AI request/response models, copied from the official OpenAPI document
(https://backend.kipps.ai/api/schema/, "Kipps AI API 1.0.0 (v1)", read
2026-12-17). Only the WhatsApp operations this backend uses are modelled.

Response models allow extra fields (the provider may add some); request
models forbid them so we never send anything the spec does not define.
"""

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class _Response(BaseModel):
    model_config = ConfigDict(extra="allow")


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExternalWhatsAppAgent(_Response):
    """GET /integrations/external/whatsapp/agents/ (array item)."""

    id: UUID
    name: str
    template_count: int


class ExternalWhatsAppTemplate(_Response):
    """GET /integrations/external/whatsapp/templates/ (array item)."""

    id: str
    name: str
    language: str | None
    category: str | None


class ExternalWhatsAppTemplateField(_Response):
    """GET /integrations/external/whatsapp/template-fields/ (array item)."""

    name: str
    label: str
    type: str
    required: bool


class ExternalWhatsAppSendTemplateRequest(_Request):
    """
    POST /integrations/external/whatsapp/send-template/
    (schema ExternalWhatsAppSendTemplateRequestRequest).

    `parameters` and `template_components` have no schema in the spec; they
    are passed through exactly as the caller supplies them. The response is
    an untyped JSON object, so no message id or status is read from it.
    """

    template_name: str = Field(min_length=1)
    # "Recipient phone number or list of phone numbers."
    to: str | list[str]
    agent_uuid: UUID | None = None
    parameters: Any = None
    conversation_id: UUID | None = None
    template_components: Any = None
