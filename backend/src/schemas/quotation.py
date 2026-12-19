from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import ConfigDict, model_validator
from sqlmodel import Field, SQLModel

from src.models.order import OrderStatus
from src.models.outbound_delivery import DeliveryStatus
from src.models.quotation import FollowUpStatus, InquiryStatus, QuotationStatus
from src.schemas.order import Quantity


ValidityHours = Field(default=None, ge=1, le=24 * 90, description="Default: the distributor's setting")


class QuotationItemCreate(SQLModel):
    """Prices, names and totals are always set by the server."""

    model_config = ConfigDict(extra="forbid")

    product_id: UUID
    quantity: Quantity


class QuotationCreate(SQLModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    retailer_id: UUID
    items: list[QuotationItemCreate] = Field(min_length=1, max_length=100)
    notes: str | None = Field(default=None, max_length=500, description="Internal; copied to the order")
    validity_hours: int | None = ValidityHours


class QuotationUpdate(SQLModel):
    """Omit a field to keep it. `items` replaces all items, at current prices."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    items: list[QuotationItemCreate] | None = Field(default=None, min_length=1, max_length=100)
    notes: str | None = Field(default=None, max_length=500)
    validity_hours: int | None = ValidityHours

    @model_validator(mode="after")
    def _something(self) -> "QuotationUpdate":
        if not self.model_fields_set:
            raise ValueError("at least one field is required")
        return self


class QuotationSend(SQLModel):
    model_config = ConfigDict(extra="forbid")

    mark_as_sent: bool = Field(default=False, description="Send nothing: staff gave it to the retailer themselves")


class QuotationReject(SQLModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    reason: str | None = Field(default=None, max_length=200)


class QuotationConvert(SQLModel):
    model_config = ConfigDict(extra="forbid")

    retailer_confirmed_out_of_band: bool = Field(
        default=False, description="Required for a SENT quotation: the retailer agreed outside the chat")


class QuotationItemRead(SQLModel):
    id: UUID
    product_id: UUID
    product_name_snapshot: str
    sku_snapshot: str
    quantity: Decimal
    unit_snapshot: str
    unit_price: Decimal
    price_source: str
    discount_amount: Decimal
    line_total: Decimal


class QuotationRead(SQLModel):
    id: UUID
    quotation_number: str
    retailer_id: UUID
    conversation_id: UUID | None
    inquiry_id: UUID | None
    draft_id: UUID | None
    status: QuotationStatus
    status_reason: str | None
    subtotal: Decimal
    discount_amount: Decimal
    total_amount: Decimal
    currency: str
    notes: str | None
    valid_until: datetime
    sent_at: datetime | None
    accepted_at: datetime | None
    rejected_at: datetime | None
    converted_order_id: UUID | None
    created_at: datetime
    updated_at: datetime


class QuotationListItem(QuotationRead):
    retailer_name: str


class FollowUpRead(SQLModel):
    id: UUID
    quotation_id: UUID
    sequence: int
    status: FollowUpStatus
    due_at: datetime
    sent_at: datetime | None
    skip_reason: str | None
    created_at: datetime


class FollowUpListItem(FollowUpRead):
    quotation_number: str
    quotation_status: QuotationStatus
    retailer_id: UUID
    retailer_name: str
    total_amount: Decimal


class QuotationDetail(QuotationListItem):
    items: list[QuotationItemRead]
    follow_ups: list[FollowUpRead]
    # Latest WhatsApp delivery; null until sent through the messaging provider.
    delivery_status: DeliveryStatus | None
    delivery_error_code: str | None
    order_number: str | None
    order_status: OrderStatus | None


class ConversionRead(SQLModel):
    quotation: QuotationRead
    order_id: UUID
    order_number: str
    order_status: OrderStatus
    created: bool
    requires_approval: bool


class SalesInquiryRead(SQLModel):
    id: UUID
    retailer_id: UUID
    retailer_name: str
    conversation_id: UUID
    draft_id: UUID | None
    intent: str
    status: InquiryStatus
    quote_requested: bool
    items: list[dict[str, Any]]
    created_at: datetime
    updated_at: datetime
