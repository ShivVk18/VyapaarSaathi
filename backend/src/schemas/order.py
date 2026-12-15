from datetime import datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import ConfigDict
from pydantic import Field as PydanticField
from sqlmodel import Field, SQLModel

from src.models.order import OrderStatus


# Matches order_items.quantity: Numeric(14, 3), strictly positive.
Quantity = Annotated[Decimal, PydanticField(gt=0, max_digits=14, decimal_places=3)]


# --- items ------------------------------------------------------------------

class OrderItemCreate(SQLModel):
    """Price, name and subtotal are always set by the server."""

    model_config = ConfigDict(extra="forbid")

    product_id: UUID
    quantity: Quantity


class OrderItemUpdate(SQLModel):
    """Only the quantity can change. To switch product, remove and re-add."""

    model_config = ConfigDict(extra="forbid")

    quantity: Quantity


class OrderItemRead(SQLModel):
    id: UUID
    order_id: UUID
    product_id: UUID
    quantity: Decimal
    unit_price: Decimal
    subtotal: Decimal
    product_name_snapshot: str


# --- orders -----------------------------------------------------------------

class OrderCreate(SQLModel):
    """No totals, prices or status: the server computes and controls those."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    retailer_id: UUID
    notes: str | None = None
    items: list[OrderItemCreate] = Field(default_factory=list, max_length=200)


class OrderUpdate(SQLModel):
    """Only notes; status changes go through the dedicated endpoints."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    notes: str | None


class OrderStatusChange(SQLModel):
    model_config = ConfigDict(extra="forbid")

    status: OrderStatus


class OrderCancel(SQLModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    reason: str | None = Field(default=None, max_length=200)


class OrderRead(SQLModel):
    id: UUID
    distributor_id: UUID
    retailer_id: UUID
    order_number: str
    status: OrderStatus
    total_amount: Decimal
    notes: str | None
    created_at: datetime
    updated_at: datetime


class OrderDetailRead(OrderRead):
    items: list[OrderItemRead]
