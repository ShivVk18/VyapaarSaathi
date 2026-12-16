from datetime import datetime
from uuid import UUID

from pydantic import ConfigDict
from sqlmodel import Field, SQLModel

from src.models.conversation import (
    ConversationChannel,
    ConversationEventType,
    ConversationStatus,
)


class ConversationCreate(SQLModel):
    """Status starts ACTIVE; tenant and timestamps are set by the server."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    retailer_id: UUID
    channel: ConversationChannel = ConversationChannel.WHATSAPP
    external_conversation_id: str | None = Field(default=None, min_length=1, max_length=255)


class ConversationUpdate(SQLModel):
    """
    Only the provider reference can be edited here. Status and assignment
    change through /assign, /handoff, /resume-ai and /close.
    """

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    external_conversation_id: str | None = Field(default=None, min_length=1, max_length=255)


class ConversationAssign(SQLModel):
    """user_id null unassigns. Not allowed while the conversation is in HANDOFF."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    user_id: UUID | None
    reason: str | None = Field(default=None, max_length=500)


class ConversationHandoff(SQLModel):
    """Hand the conversation from the AI agent to a staff member."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    reason: str = Field(min_length=1, max_length=500)
    # Defaults to the current user.
    user_id: UUID | None = None


class ConversationStatusReason(SQLModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


class ConversationRead(SQLModel):
    id: UUID
    distributor_id: UUID
    retailer_id: UUID
    external_conversation_id: str | None
    channel: ConversationChannel
    status: ConversationStatus
    assigned_user_id: UUID | None
    last_message_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ConversationEventRead(SQLModel):
    id: UUID
    conversation_id: UUID
    event_type: ConversationEventType
    actor_user_id: UUID | None
    from_status: ConversationStatus | None
    to_status: ConversationStatus
    from_assigned_user_id: UUID | None
    to_assigned_user_id: UUID | None
    reason: str | None
    created_at: datetime
