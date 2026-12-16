"""
Message schemas. These use pydantic's BaseModel rather than SQLModel
because they expose a field called `metadata`, a name SQLModel reserves.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

from src.models.conversation import ConversationChannel
from src.models.message import (
    MessageDirection,
    MessageProcessingStatus,
    MessageSenderType,
    MessageType,
)


class MessageMetadata(BaseModel):
    """
    The only metadata kept with a message. Unknown keys are rejected so that
    arbitrary provider data (and anything sensitive in it) is not stored
    with the message. Full webhook payloads live in webhook_events.
    """

    model_config = ConfigDict(extra="forbid")

    mime_type: str | None = Field(default=None, max_length=100)
    # Voice notes / audio.
    duration_seconds: float | None = Field(default=None, ge=0, le=86400)
    file_size_bytes: int | None = Field(default=None, ge=0)
    file_name: str | None = Field(default=None, max_length=255)
    # When the provider says the message was sent, which may differ from
    # when we received it.
    provider_timestamp: datetime | None = None


# Outbound sender types a client may set; RETAILER is the only inbound one.
OUTBOUND_SENDERS = frozenset({
    MessageSenderType.AI_AGENT, MessageSenderType.STAFF, MessageSenderType.SYSTEM,
})


class MessageContent(BaseModel):
    """Fields shared by API-created and webhook-normalised messages."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    message_type: MessageType = MessageType.TEXT
    content: str | None = Field(default=None, max_length=4096)
    media_url: HttpUrl | None = Field(default=None)
    external_message_id: str | None = Field(default=None, min_length=1, max_length=255)
    metadata: MessageMetadata = Field(default_factory=MessageMetadata)

    @model_validator(mode="after")
    def text_needs_content(self):
        if self.message_type == MessageType.TEXT and not self.content:
            raise ValueError("TEXT messages require content")
        if self.media_url is not None and len(str(self.media_url)) > 2048:
            raise ValueError("media_url is too long")
        return self


class MessageCreate(MessageContent):
    """
    sender_user_id, distributor_id and processing fields are set by the
    server. STAFF messages are attributed to the current user.
    """

    direction: MessageDirection
    sender_type: MessageSenderType

    @model_validator(mode="after")
    def direction_matches_sender(self):
        inbound = self.direction == MessageDirection.INBOUND
        if inbound and self.sender_type != MessageSenderType.RETAILER:
            raise ValueError("INBOUND messages must have sender_type RETAILER")
        if not inbound and self.sender_type not in OUTBOUND_SENDERS:
            raise ValueError("OUTBOUND messages must be sent by AI_AGENT, STAFF or SYSTEM")
        return self


class MessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    distributor_id: UUID
    conversation_id: UUID
    channel: ConversationChannel
    external_message_id: str | None
    direction: MessageDirection
    sender_type: MessageSenderType
    sender_user_id: UUID | None
    message_type: MessageType
    content: str | None
    media_url: str | None
    processing_status: MessageProcessingStatus
    processing_error: str | None
    metadata: dict[str, Any] = Field(validation_alias="message_metadata")
    created_at: datetime
    processed_at: datetime | None
