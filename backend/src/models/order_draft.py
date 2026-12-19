"""
Order drafts built from retailer messages.

A draft is not an order: it reserves no stock, posts no ledger entry and
has no order number. Its lines record what the retailer asked for and
what it resolved to; prices on it are previews recalculated from the
database on every change. Confirming a draft creates the real Order
through order_service (with the draft id in the idempotency key).

Every change increments `version` and appends an immutable revision.
"""

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Numeric,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from src.models.base import BaseModel, utc_now


class DraftStatus(str, Enum):
    ACTIVE = "ACTIVE"                      # being built; editable
    CONFIRMED = "CONFIRMED"                # order created and confirmed
    PENDING_APPROVAL = "PENDING_APPROVAL"  # order created, waiting for an approver
    CANCELLED = "CANCELLED"


class DecisionOutcome(str, Enum):
    READY_FOR_CONFIRMATION = "READY_FOR_CONFIRMATION"
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
    OUT_OF_STOCK = "OUT_OF_STOCK"
    ALTERNATIVE_AVAILABLE = "ALTERNATIVE_AVAILABLE"
    CREDIT_LIMIT_EXCEEDED = "CREDIT_LIMIT_EXCEEDED"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    REJECTED = "REJECTED"
    HUMAN_HANDOFF = "HUMAN_HANDOFF"


class DraftChangeSource(str, Enum):
    MESSAGE = "MESSAGE"   # applied from a retailer message by the engine
    USER = "USER"         # edited or clarified by a dashboard user
    SYSTEM = "SYSTEM"     # re-validation, confirmation


def _jsonb(default_sql: str) -> Column:
    return Column(JSONB, nullable=False, server_default=text(default_sql))


class OrderDraft(BaseModel, table=True):
    __tablename__ = "order_drafts"
    # distributor_id is covered by ix_order_drafts_retailer_created.

    __table_args__ = (
        # Pins the draft to its conversation's tenant.
        ForeignKeyConstraint(
            ["conversation_id", "distributor_id"],
            ["conversations.id", "conversations.distributor_id"],
            name="fk_order_draft_conversation_tenant",
        ),
        # One draft under construction per conversation: a second message
        # modifies it instead of starting a duplicate.
        Index(
            "uq_order_draft_active_per_conversation",
            "distributor_id", "conversation_id",
            unique=True,
            postgresql_where=text("status = 'ACTIVE'"),
        ),
        Index("ix_order_drafts_retailer_created", "distributor_id", "retailer_id", "created_at"),
        UniqueConstraint("order_id", name="uq_order_draft_order"),
        CheckConstraint("version >= 1", name="ck_order_draft_version_positive"),
        CheckConstraint(
            "(status IN ('CONFIRMED', 'PENDING_APPROVAL')) = (order_id IS NOT NULL)",
            name="ck_order_draft_order_when_placed",
        ),
    )

    distributor_id: UUID = Field(foreign_key="distributors.id")
    retailer_id: UUID = Field(foreign_key="retailers.id")
    conversation_id: UUID
    # The message that started the draft. Messages are immutable, so the
    # original text stays available for audit.
    source_message_id: UUID | None = Field(default=None, foreign_key="messages.id")

    status: DraftStatus = Field(default=DraftStatus.ACTIVE, index=True)
    decision: DecisionOutcome | None = Field(default=None)
    version: int = Field(default=1)
    # The retailer asked for a price: once complete, a SalesQuotation is issued
    # from this draft, and a "yes" accepts that quotation.
    quote_requested: bool = Field(default=False, sa_column_kwargs={"server_default": "false"})

    # See services.order_draft_service.DraftLine for the shape.
    lines: list[dict[str, Any]] = Field(default_factory=list, sa_column=_jsonb("'[]'::jsonb"))
    clarifications: list[dict[str, Any]] = Field(default_factory=list, sa_column=_jsonb("'[]'::jsonb"))
    warnings: list[dict[str, Any]] = Field(default_factory=list, sa_column=_jsonb("'[]'::jsonb"))
    # Issue keys the retailer explicitly accepted ("haan, dobara bhejo").
    acknowledged_issues: list[str] = Field(default_factory=list, sa_column=_jsonb("'[]'::jsonb"))
    # Preview only, from database prices; NULL while any line is unpriced.
    total_amount: Decimal | None = Field(default=None, sa_type=Numeric(14, 2))
    pricing_reference: dict[str, Any] | None = Field(default=None, sa_column=Column(JSONB, nullable=True))
    delivery_date: date | None = Field(default=None)
    notes: str | None = Field(default=None, max_length=500)

    # The retailer said yes to this exact version (a later edit clears it).
    retailer_confirmed_version: int | None = Field(default=None)
    retailer_confirmed_message_id: UUID | None = Field(default=None, foreign_key="messages.id")

    order_id: UUID | None = Field(default=None, foreign_key="orders.id")


class OrderDraftRevision(SQLModel, table=True):
    """Append-only history of a draft. UPDATE and DELETE are rejected by a trigger."""

    __tablename__ = "order_draft_revisions"

    __table_args__ = (
        UniqueConstraint("draft_id", "version", name="uq_order_draft_revision_version"),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    distributor_id: UUID = Field(foreign_key="distributors.id", index=True)
    draft_id: UUID = Field(foreign_key="order_drafts.id", index=True)
    version: int

    change_source: DraftChangeSource
    message_id: UUID | None = Field(default=None, foreign_key="messages.id")
    actor_user_id: UUID | None = Field(default=None, foreign_key="users.id")
    # What changed, e.g. [{"op": "SET", "line_id": ..., "from": "5", "to": "10"}].
    changes: list[dict[str, Any]] = Field(default_factory=list, sa_column=_jsonb("'[]'::jsonb"))

    lines: list[dict[str, Any]] = Field(default_factory=list, sa_column=_jsonb("'[]'::jsonb"))
    decision: DecisionOutcome | None = Field(default=None)
    total_amount: Decimal | None = Field(default=None, sa_type=Numeric(14, 2))

    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True), nullable=False)
