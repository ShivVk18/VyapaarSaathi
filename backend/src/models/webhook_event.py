from datetime import datetime
from enum import Enum
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, Column, DateTime, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field

from src.models.base import BaseModel


class WebhookEventStatus(str, Enum):
    PENDING = "PENDING"      # accepted, not yet processed
    PROCESSED = "PROCESSED"  # applied (or recognised as a duplicate message)
    IGNORED = "IGNORED"      # valid event of a type we do not act on
    FAILED = "FAILED"        # processing failed; retried until attempts run out


class WebhookEvent(BaseModel, table=True):
    """
    Inbox of accepted webhook deliveries. A row is written before the
    request is acknowledged; processing happens afterwards. The unique key
    makes repeated deliveries of the same provider event a no-op.
    """

    __tablename__ = "webhook_events"

    __table_args__ = (
        UniqueConstraint(
            "distributor_id",
            "provider",
            "external_event_id",
            name="uq_webhook_event_provider_external_id",
        ),
        CheckConstraint("attempts >= 0", name="ck_webhook_event_attempts_nonnegative"),
    )

    distributor_id: UUID = Field(foreign_key="distributors.id", index=True)
    provider: str = Field(max_length=50)
    external_event_id: str = Field(max_length=255)
    event_type: str = Field(max_length=100)

    status: WebhookEventStatus = Field(default=WebhookEventStatus.PENDING, index=True)
    attempts: int = Field(default=0)
    last_error: str | None = Field(default=None, max_length=500)

    # The parsed request body as received (headers, including signatures,
    # are not stored).
    payload: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))
    # The provider-neutral form the processor works from.
    normalized: dict[str, Any] | None = Field(default=None, sa_column=Column(JSONB))

    message_id: UUID | None = Field(default=None, foreign_key="messages.id")

    processed_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
