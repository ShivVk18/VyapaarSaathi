from datetime import datetime
from enum import Enum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from src.models.base import utc_now
from src.models.conversation import ConversationChannel


class MessageDirection(str, Enum):
    INBOUND = "INBOUND"
    OUTBOUND = "OUTBOUND"


class MessageSenderType(str, Enum):
    RETAILER = "RETAILER"
    AI_AGENT = "AI_AGENT"
    STAFF = "STAFF"
    SYSTEM = "SYSTEM"


class MessageType(str, Enum):
    TEXT = "TEXT"
    IMAGE = "IMAGE"
    AUDIO = "AUDIO"
    DOCUMENT = "DOCUMENT"
    UNKNOWN = "UNKNOWN"


class MessageProcessingStatus(str, Enum):
    RECEIVED = "RECEIVED"
    PROCESSING = "PROCESSING"
    PROCESSED = "PROCESSED"
    FAILED = "FAILED"


# Columns that may change after insert. Everything else is immutable: a
# database trigger (see the conversations migration) rejects other updates
# and every DELETE.
MUTABLE_MESSAGE_COLUMNS = ("processing_status", "processed_at", "processing_error")


class Message(SQLModel, table=True):
    __tablename__ = "messages"

    __table_args__ = (
        # Pins the message to its conversation's tenant.
        ForeignKeyConstraint(
            ["conversation_id", "distributor_id"],
            ["conversations.id", "conversations.distributor_id"],
            name="fk_message_conversation_tenant",
        ),
        # A provider message id is accepted once per tenant and channel.
        # NULLs are distinct, so messages without one are unaffected.
        UniqueConstraint(
            "distributor_id",
            "channel",
            "external_message_id",
            name="uq_message_distributor_channel_external_id",
        ),
        Index("ix_messages_conversation_created", "conversation_id", "created_at", "id"),
        CheckConstraint(
            "(direction = 'INBOUND' AND sender_type = 'RETAILER') OR "
            "(direction = 'OUTBOUND' AND sender_type IN ('AI_AGENT', 'STAFF', 'SYSTEM'))",
            name="ck_message_direction_sender",
        ),
        CheckConstraint(
            "(sender_type = 'STAFF') = (sender_user_id IS NOT NULL)",
            name="ck_message_staff_sender_user",
        ),
        CheckConstraint(
            "message_type <> 'TEXT' OR content IS NOT NULL",
            name="ck_message_text_has_content",
        ),
        CheckConstraint(
            "(processing_status IN ('PROCESSED', 'FAILED')) = (processed_at IS NOT NULL)",
            name="ck_message_processed_at",
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)

    # Denormalised from the conversation for tenant scoping and uniqueness.
    distributor_id: UUID = Field(foreign_key="distributors.id", index=True)
    conversation_id: UUID
    channel: ConversationChannel

    external_message_id: str | None = Field(default=None, max_length=255)

    direction: MessageDirection
    sender_type: MessageSenderType
    # Set only for STAFF messages: the user who sent it.
    sender_user_id: UUID | None = Field(default=None, foreign_key="users.id")

    message_type: MessageType = Field(default=MessageType.TEXT)

    # Original content exactly as received; never rewritten.
    content: str | None = Field(default=None)
    media_url: str | None = Field(default=None, max_length=2048)

    processing_status: MessageProcessingStatus = Field(
        default=MessageProcessingStatus.RECEIVED, index=True
    )
    processing_error: str | None = Field(default=None, max_length=500)

    # Allow-listed, non-sensitive metadata (see schemas.message.MessageMetadata).
    # The attribute is not called `metadata`: SQLAlchemy reserves that name.
    message_metadata: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(
            "metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb")
        ),
    )

    created_at: datetime = Field(
        default_factory=utc_now,
        sa_type=DateTime(timezone=True),
        nullable=False,
    )
    processed_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
