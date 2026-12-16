from datetime import datetime
from enum import Enum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from src.models.base import utc_now


class OutboxStatus(str, Enum):
    PENDING = "PENDING"        # waiting for available_at
    PROCESSING = "PROCESSING"  # claimed by a worker (lease: locked_at/locked_by)
    PUBLISHED = "PUBLISHED"    # every registered handler succeeded
    FAILED = "FAILED"          # attempts exhausted; kept for inspection / manual retry


class OutboxEvent(SQLModel, table=True):
    """
    Delivery queue for domain events. Written in the same transaction as the
    business change; drained by src.workers.outbox_worker.

    The id IS the domain event's id (foreign key), so an event can be queued
    once and handlers can use it as a stable idempotency key.
    """

    __tablename__ = "outbox_events"

    __table_args__ = (
        # The worker's claim query: due PENDING rows, oldest first.
        Index(
            "ix_outbox_events_due",
            "available_at",
            postgresql_where=text("status = 'PENDING'"),
        ),
        Index(
            "ix_outbox_events_processing_locked",
            "locked_at",
            postgresql_where=text("status = 'PROCESSING'"),
        ),
        Index("ix_outbox_events_distributor_created", "distributor_id", "created_at"),
        CheckConstraint("attempts >= 0", name="ck_outbox_attempts_nonnegative"),
        CheckConstraint(
            "(status = 'PROCESSING') = (locked_at IS NOT NULL AND locked_by IS NOT NULL)",
            name="ck_outbox_lock_matches_status",
        ),
        CheckConstraint(
            "(status = 'PUBLISHED') = (published_at IS NOT NULL)",
            name="ck_outbox_published_at",
        ),
    )

    # Deferred: checked at commit, so the ORM may insert the outbox row and
    # its domain event in either order within the transaction.
    id: UUID = Field(
        sa_column=Column(
            ForeignKey("domain_events.id", deferrable=True, initially="DEFERRED"),
            primary_key=True,
        ),
    )
    distributor_id: UUID = Field(foreign_key="distributors.id")

    event_type: str = Field(max_length=100, index=True)
    payload: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))

    status: OutboxStatus = Field(default=OutboxStatus.PENDING, index=True)
    attempts: int = Field(default=0)
    available_at: datetime = Field(
        default_factory=utc_now,
        sa_type=DateTime(timezone=True),
        nullable=False,
    )

    locked_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    # Claim token of the worker holding the lease.
    locked_by: str | None = Field(default=None, max_length=100)

    last_error: str | None = Field(default=None, max_length=1000)

    created_at: datetime = Field(
        default_factory=utc_now,
        sa_type=DateTime(timezone=True),
        nullable=False,
    )
    published_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))


class OutboxHandlerReceipt(SQLModel, table=True):
    """
    One row per (event, handler) that completed. Written in the handler's own
    transaction, so a handler's database effects and its receipt commit
    together: a redelivered event skips handlers that already ran.
    """

    __tablename__ = "outbox_handler_receipts"

    __table_args__ = (
        UniqueConstraint("event_id", "handler_name", name="uq_outbox_receipt_event_handler"),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    event_id: UUID = Field(foreign_key="outbox_events.id")
    distributor_id: UUID = Field(foreign_key="distributors.id", index=True)
    handler_name: str = Field(max_length=100)
    result: dict[str, Any] | None = Field(default=None, sa_column=Column(JSONB))
    processed_at: datetime = Field(
        default_factory=utc_now,
        sa_type=DateTime(timezone=True),
        nullable=False,
    )
