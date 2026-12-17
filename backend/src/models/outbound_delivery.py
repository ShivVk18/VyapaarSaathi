from datetime import datetime
from enum import Enum
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, UniqueConstraint
from sqlmodel import Field

from src.models.base import BaseModel


class DeliveryStatus(str, Enum):
    PENDING = "PENDING"            # queued; the outbox worker will send it
    SENT = "SENT"                  # accepted by the provider; never sent again
    FAILED = "FAILED"              # non-retryable error, or retries exhausted
    UNSUPPORTED = "UNSUPPORTED"    # the provider documents no way to send it; staff must
    NOT_SENT = "NOT_SENT"          # no provider configured
    SKIPPED = "SKIPPED"            # a person took the conversation over before it was sent


class ReplyKind(str, Enum):
    TEXT = "TEXT"
    ORDER_SUMMARY = "ORDER_SUMMARY"
    CLARIFICATION = "CLARIFICATION"
    STOCK = "STOCK"
    PRICING = "PRICING"
    ORDER_CONFIRMATION = "ORDER_CONFIRMATION"
    HANDOFF_NOTICE = "HANDOFF_NOTICE"
    FALLBACK = "FALLBACK"
    STAFF_REPLY = "STAFF_REPLY"
    NOTIFICATION = "NOTIFICATION"  # proactive: confirmations, status updates, reminders


class OutboundDelivery(BaseModel, table=True):
    """
    Delivery state of one outgoing message. Messages are immutable, so the
    provider's message id and status live here. `idempotency_key` (unique per
    tenant) makes queueing the same reply twice a no-op: an AI reply uses
    "ai-reply:<inbound message id>".
    """

    __tablename__ = "outbound_deliveries"

    __table_args__ = (
        ForeignKeyConstraint(
            ["message_id"], ["messages.id"], name="fk_outbound_delivery_message",
        ),
        UniqueConstraint("message_id", name="uq_outbound_delivery_message"),
        UniqueConstraint("distributor_id", "idempotency_key", name="uq_outbound_delivery_idempotency"),
        Index("ix_outbound_deliveries_status_created", "status", "created_at"),
        CheckConstraint("attempts >= 0", name="ck_outbound_delivery_attempts_nonnegative"),
        CheckConstraint("(status = 'SENT') = (sent_at IS NOT NULL)", name="ck_outbound_delivery_sent_at"),
    )

    distributor_id: UUID = Field(foreign_key="distributors.id", index=True)
    conversation_id: UUID = Field(foreign_key="conversations.id", index=True)
    message_id: UUID
    idempotency_key: str = Field(max_length=200)

    kind: ReplyKind
    provider: str = Field(max_length=50)
    status: DeliveryStatus = Field(default=DeliveryStatus.PENDING)
    attempts: int = Field(default=0)

    external_message_id: str | None = Field(default=None, max_length=255)
    provider_status: str | None = Field(default=None, max_length=100)
    # Error code and short message; never the provider's response body.
    last_error: str | None = Field(default=None, max_length=500)

    sent_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
