from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Column, DateTime, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from src.models.base import utc_now


class DomainEvent(SQLModel, table=True):
    """
    A business fact that has already happened (past tense: "order.confirmed").
    Never a command. Append-only: a database trigger rejects UPDATE and DELETE.

    Each event is written together with an OutboxEvent sharing the same id,
    in the transaction that made the change.
    """

    __tablename__ = "domain_events"

    __table_args__ = (
        Index("ix_domain_events_distributor_occurred", "distributor_id", "occurred_at"),
        Index("ix_domain_events_aggregate", "distributor_id", "aggregate_type", "aggregate_id"),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    distributor_id: UUID = Field(foreign_key="distributors.id")

    event_type: str = Field(max_length=100, index=True)
    aggregate_type: str = Field(max_length=50)
    aggregate_id: str = Field(max_length=255)

    payload: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))

    # Shared by everything caused by one request or one upstream event.
    correlation_id: str = Field(max_length=100, index=True)
    # The event that caused this one, when raised by an event handler.
    causation_id: UUID | None = Field(default=None)

    occurred_at: datetime = Field(
        default_factory=utc_now,
        sa_type=DateTime(timezone=True),
        nullable=False,
    )
