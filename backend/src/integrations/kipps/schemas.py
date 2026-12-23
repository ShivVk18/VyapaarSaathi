"""
Kipps.AI request/response models, copied from the official OpenAPI document
(https://backend.kipps.ai/api/schema/, "Kipps AI API 1.0.0 (v1)", read
2026-12-17, contacts added 2026-12-18). Only the WhatsApp and CMS (contacts)
operations this backend uses are modelled.

Response models allow extra fields (the provider may add some); request
models forbid them so we never send anything the spec does not define.
"""

from datetime import datetime
from typing import Any, Literal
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
    POST /integrations/whatsapp-agent/send-template/ (the external/ path takes the same body)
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


# --- incoming messages ------------------------------------------------------------
# GET /integrations/whatsapp-conversation-by-number/ is documented, but its
# response is an untyped object. These models follow a live response read on
# 2026-12-19 and name only the fields the poller uses. Extra fields are dropped,
# not kept: the response also carries the agent's whole configuration.


class ConversationMessage(BaseModel):
    id: int
    role: str  # "user" is the customer
    content: str | None = None
    created_at: datetime  # sent without an offset; the values are UTC
    images: list[Any] | None = None
    s3_media_url: str | None = None


class AgentConversation(BaseModel):
    phone_number: str  # with country code, without "+"
    whatsapp_agent_uuid: UUID
    # Checked one by one, so a malformed message does not hide the others.
    messages: list[Any]


class ConversationPage(BaseModel):
    next: Any = None
    results: list[Any]


# --- CMS: contacts, tags, custom fields (/api/v1/contacts/...) ------------------


class Tag(_Response):
    """GET /api/v1/contacts/tags/ (array item)."""

    id: UUID
    name: str


class CustomField(_Response):
    """GET /api/v1/contacts/custom-fields/ (array item)."""

    id: UUID
    name: str
    type: str


class Contact(_Response):
    """GET /api/v1/contacts/contacts/{id}/ and list items (schema Contact)."""

    id: UUID
    # "The primary unique identifier for a contact within an organization."
    phone_number: str
    first_name: str | None = None
    last_name: str | None = None
    tags: list[Tag] = Field(default_factory=list)
    # No schema in the spec for reads.
    custom_fields: Any = None


class PaginatedContacts(_Response):
    """GET /api/v1/contacts/contacts/?search= (schema PaginatedContactList)."""

    count: int
    results: list[Contact]


class ContactWriteRequest(_Request):
    """
    POST /api/v1/contacts/contacts/ (ContactCreateUpdateRequest, phone_number
    required) and PATCH .../{id}/ (PatchedContactCreateUpdateRequest).
    `tags` are tag names; `custom_fields` are "key-value pairs".
    """

    first_name: str | None = Field(default=None, max_length=255)
    phone_number: str | None = Field(default=None, min_length=1, max_length=50)
    tags: list[str] | None = None
    custom_fields: dict[str, str] | None = None
    source: Literal["WHATSAPP"] | None = None
