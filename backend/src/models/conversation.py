from datetime import datetime
from enum import Enum
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    text,
)
from sqlmodel import Field, SQLModel

from src.models.base import BaseModel, utc_now


class ConversationChannel(str, Enum):
    WHATSAPP = "WHATSAPP"


class ConversationStatus(str, Enum):
    # The AI agent may reply only while a conversation is ACTIVE.
    ACTIVE = "ACTIVE"
    CLOSED = "CLOSED"
    # A human staff member is in control; the AI agent must not reply.
    HANDOFF = "HANDOFF"
    # The AI agent escalated (it could not or must not handle the
    # conversation) and stopped; waiting for staff to take over or resume.
    NEEDS_HUMAN = "NEEDS_HUMAN"


class Conversation(BaseModel, table=True):
    __tablename__ = "conversations"

    __table_args__ = (
        # Target of the composite foreign keys from messages and
        # conversation_events, which pins children to the same tenant.
        UniqueConstraint("id", "distributor_id", name="uq_conversation_id_distributor"),
        # At most one open (non-CLOSED) conversation per retailer and channel.
        # Closed conversations are kept, so a retailer accumulates history.
        Index(
            "uq_conversation_open_per_retailer",
            "distributor_id",
            "retailer_id",
            "channel",
            unique=True,
            postgresql_where=text("status <> 'CLOSED'"),
        ),
        # A provider conversation id identifies one open conversation. It may
        # be reused by the provider after we close ours.
        Index(
            "uq_conversation_open_external_id",
            "distributor_id",
            "channel",
            "external_conversation_id",
            unique=True,
            postgresql_where=text(
                "status <> 'CLOSED' AND external_conversation_id IS NOT NULL"
            ),
        ),
        Index(
            "ix_conversations_distributor_last_message",
            "distributor_id",
            text("last_message_at DESC NULLS LAST"),
        ),
        CheckConstraint(
            "status <> 'HANDOFF' OR assigned_user_id IS NOT NULL",
            name="ck_conversation_handoff_has_assignee",
        ),
    )

    distributor_id: UUID = Field(foreign_key="distributors.id", index=True)
    retailer_id: UUID = Field(foreign_key="retailers.id", index=True)

    external_conversation_id: str | None = Field(default=None, max_length=255)

    channel: ConversationChannel = Field(default=ConversationChannel.WHATSAPP)
    status: ConversationStatus = Field(default=ConversationStatus.ACTIVE, index=True)

    assigned_user_id: UUID | None = Field(
        default=None, foreign_key="users.id", index=True
    )

    last_message_at: datetime | None = Field(
        default=None,
        sa_type=DateTime(timezone=True),
    )


class ConversationEventType(str, Enum):
    CREATED = "CREATED"
    ASSIGNED = "ASSIGNED"
    UNASSIGNED = "UNASSIGNED"
    HANDOFF = "HANDOFF"
    AI_RESUMED = "AI_RESUMED"
    CLOSED = "CLOSED"
    AI_ESCALATED = "AI_ESCALATED"


class ConversationEvent(SQLModel, table=True):
    """
    Append-only audit trail of a conversation's status and assignment
    changes. UPDATE and DELETE are rejected by a database trigger.
    """

    __tablename__ = "conversation_events"

    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id", "distributor_id"],
            ["conversations.id", "conversations.distributor_id"],
            name="fk_conversation_event_conversation_tenant",
        ),
        Index("ix_conversation_events_conversation_created", "conversation_id", "created_at"),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    distributor_id: UUID = Field(foreign_key="distributors.id", index=True)
    conversation_id: UUID

    event_type: ConversationEventType

    # NULL when the change was made by the system (e.g. webhook processing).
    actor_user_id: UUID | None = Field(default=None, foreign_key="users.id")

    from_status: ConversationStatus | None = Field(default=None)
    to_status: ConversationStatus
    from_assigned_user_id: UUID | None = Field(default=None, foreign_key="users.id")
    to_assigned_user_id: UUID | None = Field(default=None, foreign_key="users.id")

    reason: str | None = Field(default=None, max_length=500)

    created_at: datetime = Field(
        default_factory=utc_now,
        sa_type=DateTime(timezone=True),
        nullable=False,
    )
