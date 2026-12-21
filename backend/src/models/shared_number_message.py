from enum import Enum
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, Column, Index, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field

from src.models.base import BaseModel


class SharedMessageStatus(str, Enum):
    ROUTED = "ROUTED"                  # given to distributor_id
    WAITING = "WAITING"                # the retailer was asked which distributor; `event` is held until then
    ANSWER = "ANSWER"                  # the reply to that question
    REPLACED = "REPLACED"              # was waiting; the retailer wrote a new order or never answered
    UNKNOWN_SENDER = "UNKNOWN_SENDER"  # not a retailer of any distributor on this number
    IGNORED = "IGNORED"                # too old or not valid
    FAILED = "FAILED"                  # the question could not be sent


class SharedNumberMessage(BaseModel, table=True):
    """
    Every message read from a WhatsApp agent that several distributors share,
    and which of them it was given to. It belongs to no tenant until then, so
    no distributor's API shows this table.
    """

    __tablename__ = "shared_number_messages"

    __table_args__ = (
        UniqueConstraint("agent_uuid", "external_event_id", name="uq_shared_number_message_event"),
        CheckConstraint("status IN ('ROUTED', 'WAITING', 'ANSWER', 'REPLACED', 'UNKNOWN_SENDER', 'IGNORED', 'FAILED')",
                        name="ck_shared_number_message_status"),
        CheckConstraint("status <> 'ROUTED' OR distributor_id IS NOT NULL", name="ck_shared_number_message_routed"),
        Index("ix_shared_number_messages_sender", "agent_uuid", "phone", "updated_at"),
    )

    agent_uuid: UUID
    external_event_id: str = Field(max_length=255)
    phone: str = Field(max_length=20)
    status: str = Field(max_length=20)
    distributor_id: UUID | None = Field(default=None, foreign_key="distributors.id")
    # While WAITING: the distributors in the order they were listed, and the message.
    options: list[str] | None = Field(default=None, sa_column=Column(JSONB, nullable=True))
    event: dict[str, Any] | None = Field(default=None, sa_column=Column(JSONB(none_as_null=True), nullable=True))
    last_error: str | None = Field(default=None, max_length=500)
