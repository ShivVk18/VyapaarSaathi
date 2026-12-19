"""
Sales conversion: inquiry -> quotation -> (follow-up) -> order.

A SalesInquiry records that a retailer showed buying interest in one
message. A SalesQuotation is a priced snapshot sent to the retailer: names,
SKUs, units and prices are copied, so it stays readable and binding when the
product changes later. It reserves no stock. An accepted one is converted to
an Order through order_service, at the quoted prices.

    DRAFT ──delivered──> SENT ──retailer accepts──> ACCEPTED ──> CONVERTED
      │                   │                            │
      └───────────────────┴──> REJECTED / EXPIRED <────┘

A quotation replaced by a newer one (the retailer changed the items) is
EXPIRED with status_reason SUPERSEDED.
"""

from datetime import datetime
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


class InquiryStatus(str, Enum):
    RECEIVED = "RECEIVED"                        # stored; answered without a quotation so far
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"  # waiting for the retailer's answer
    QUOTED = "QUOTED"
    CONVERTED = "CONVERTED"                      # became an order
    CLOSED = "CLOSED"                            # declined or dropped


class QuotationStatus(str, Enum):
    DRAFT = "DRAFT"          # created; not (yet) accepted by the messaging provider
    SENT = "SENT"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    CONVERTED = "CONVERTED"


LIVE_QUOTATION = (QuotationStatus.DRAFT, QuotationStatus.SENT, QuotationStatus.ACCEPTED)


class FollowUpStatus(str, Enum):
    SCHEDULED = "SCHEDULED"
    QUEUED = "QUEUED"        # handed to the outbound pipeline
    SENT = "SENT"
    SKIPPED = "SKIPPED"      # no longer needed or not allowed (see skip_reason)
    FAILED = "FAILED"        # the provider could not send it


class SalesInquiry(BaseModel, table=True):
    """One expression of interest. The text stays in the (immutable) message."""

    __tablename__ = "sales_inquiries"

    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id", "distributor_id"], ["conversations.id", "conversations.distributor_id"],
            name="fk_sales_inquiry_conversation_tenant",
        ),
        UniqueConstraint("message_id", name="uq_sales_inquiry_message"),
        UniqueConstraint("draft_id", name="uq_sales_inquiry_draft"),
        Index("ix_sales_inquiries_distributor_created", "distributor_id", "created_at"),
        Index("ix_sales_inquiries_retailer_created", "distributor_id", "retailer_id", "created_at"),
    )

    distributor_id: UUID = Field(foreign_key="distributors.id")
    retailer_id: UUID = Field(foreign_key="retailers.id")
    conversation_id: UUID
    message_id: UUID = Field(foreign_key="messages.id")
    # The order draft that carries the clarification dialogue, if one was opened.
    draft_id: UUID | None = Field(default=None, foreign_key="order_drafts.id")

    intent: str = Field(max_length=30)
    status: InquiryStatus = Field(default=InquiryStatus.RECEIVED)
    quote_requested: bool = Field(default=False)
    # What was asked for: [{"product", "product_id", "quantity", "unit"}].
    items: list[dict[str, Any]] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    )


class SalesQuotation(BaseModel, table=True):
    __tablename__ = "sales_quotations"

    __table_args__ = (
        # Pins the quotation to its conversation's tenant (skipped while conversation_id is NULL).
        ForeignKeyConstraint(
            ["conversation_id", "distributor_id"], ["conversations.id", "conversations.distributor_id"],
            name="fk_sales_quotation_conversation_tenant",
        ),
        UniqueConstraint("distributor_id", "quotation_number", name="uq_sales_quotation_distributor_number"),
        # One order per quotation, and one quotation per order.
        UniqueConstraint("converted_order_id", name="uq_sales_quotation_order"),
        # A conversation draft has at most one quotation the retailer can accept.
        Index("uq_sales_quotation_live_per_draft", "draft_id", unique=True,
              postgresql_where=text("status IN ('DRAFT', 'SENT', 'ACCEPTED')")),
        Index("ix_sales_quotations_distributor_created", "distributor_id", "created_at"),
        Index("ix_sales_quotations_distributor_status", "distributor_id", "status", "valid_until"),
        Index("ix_sales_quotations_retailer", "distributor_id", "retailer_id", "created_at"),
        CheckConstraint("subtotal >= 0 AND discount_amount >= 0 AND discount_amount <= subtotal",
                        name="ck_sales_quotation_amounts"),
        CheckConstraint("total_amount = subtotal - discount_amount", name="ck_sales_quotation_total"),
        CheckConstraint("(status = 'CONVERTED') = (converted_order_id IS NOT NULL)",
                        name="ck_sales_quotation_converted_order"),
        CheckConstraint("status <> 'SENT' OR sent_at IS NOT NULL", name="ck_sales_quotation_sent_at"),
        CheckConstraint("status NOT IN ('ACCEPTED', 'CONVERTED') OR accepted_at IS NOT NULL",
                        name="ck_sales_quotation_accepted_at"),
        CheckConstraint("status <> 'REJECTED' OR rejected_at IS NOT NULL", name="ck_sales_quotation_rejected_at"),
        CheckConstraint("currency = 'INR'", name="ck_sales_quotation_currency"),
    )

    distributor_id: UUID = Field(foreign_key="distributors.id")
    retailer_id: UUID = Field(foreign_key="retailers.id")
    conversation_id: UUID | None = Field(default=None)
    inquiry_id: UUID | None = Field(default=None, foreign_key="sales_inquiries.id")
    # The draft (and its exact version) this snapshot was taken from.
    draft_id: UUID | None = Field(default=None, foreign_key="order_drafts.id")
    draft_version: int | None = Field(default=None)
    created_by_user_id: UUID | None = Field(default=None, foreign_key="users.id")

    quotation_number: str = Field(max_length=30)
    status: QuotationStatus = Field(default=QuotationStatus.DRAFT)
    # Why it has this status: SUPERSEDED, VALIDITY_ENDED, DELIVERY_FAILED, INSUFFICIENT_STOCK...
    status_reason: str | None = Field(default=None, max_length=200)

    subtotal: Decimal = Field(sa_type=Numeric(12, 2))
    discount_amount: Decimal = Field(default=Decimal("0.00"), sa_type=Numeric(12, 2))
    total_amount: Decimal = Field(sa_type=Numeric(12, 2))
    currency: str = Field(default="INR", max_length=3)
    notes: str | None = Field(default=None, max_length=500)

    valid_until: datetime = Field(sa_type=DateTime(timezone=True))
    sent_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    accepted_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    rejected_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))

    outbound_delivery_id: UUID | None = Field(default=None, foreign_key="outbound_deliveries.id")
    converted_order_id: UUID | None = Field(default=None, foreign_key="orders.id")


class SalesQuotationItem(SQLModel, table=True):
    __tablename__ = "sales_quotation_items"

    __table_args__ = (
        UniqueConstraint("quotation_id", "product_id", name="uq_sales_quotation_item_product"),
        CheckConstraint("quantity > 0", name="ck_sales_quotation_item_quantity_positive"),
        CheckConstraint("unit_price >= 0 AND discount_amount >= 0", name="ck_sales_quotation_item_amounts"),
        CheckConstraint("line_total = round(quantity * unit_price, 2) - discount_amount AND line_total >= 0",
                        name="ck_sales_quotation_item_line_total"),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    quotation_id: UUID = Field(foreign_key="sales_quotations.id")
    product_id: UUID = Field(foreign_key="products.id", index=True)
    position: int = Field(default=0)

    product_name_snapshot: str = Field(max_length=200)
    sku_snapshot: str = Field(max_length=100)
    quantity: Decimal = Field(sa_type=Numeric(14, 3))
    unit_snapshot: str = Field(max_length=30)
    unit_price: Decimal = Field(sa_type=Numeric(12, 2))
    # "retailer_pricing" or "base_price" at the time of quoting.
    price_source: str = Field(max_length=30)
    discount_amount: Decimal = Field(default=Decimal("0.00"), sa_type=Numeric(12, 2))
    line_total: Decimal = Field(sa_type=Numeric(12, 2))

    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True), nullable=False)


class QuotationFollowUp(BaseModel, table=True):
    """One scheduled reminder for a pending quotation, kept as history."""

    __tablename__ = "quotation_followups"

    __table_args__ = (
        UniqueConstraint("quotation_id", "sequence", name="uq_quotation_followup_sequence"),
        Index("ix_quotation_followups_distributor_status_due", "distributor_id", "status", "due_at"),
        CheckConstraint("(status = 'SKIPPED') = (skip_reason IS NOT NULL)", name="ck_quotation_followup_skip_reason"),
    )

    distributor_id: UUID = Field(foreign_key="distributors.id")
    quotation_id: UUID = Field(foreign_key="sales_quotations.id")
    sequence: int = Field(default=1)
    status: FollowUpStatus = Field(default=FollowUpStatus.SCHEDULED)
    due_at: datetime = Field(sa_type=DateTime(timezone=True))
    skip_reason: str | None = Field(default=None, max_length=100)
    job_id: UUID | None = Field(default=None, foreign_key="background_jobs.id")
    outbound_delivery_id: UUID | None = Field(default=None, foreign_key="outbound_deliveries.id")
    sent_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))


class CrmContact(BaseModel, table=True):
    """The retailer's contact in the external CMS (Kipps.AI), once saved there."""

    __tablename__ = "crm_contacts"

    __table_args__ = (
        UniqueConstraint("distributor_id", "retailer_id", "provider", name="uq_crm_contact_retailer_provider"),
    )

    distributor_id: UUID = Field(foreign_key="distributors.id")
    retailer_id: UUID = Field(foreign_key="retailers.id", index=True)
    provider: str = Field(max_length=50)
    external_contact_id: str | None = Field(default=None, max_length=255)
    # The tags this backend manages on the contact, as last written.
    tags: list[str] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    )
    last_synced_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
