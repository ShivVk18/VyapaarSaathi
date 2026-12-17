from typing import TYPE_CHECKING

from decimal import Decimal
from enum import Enum
from uuid import UUID

from sqlalchemy import CheckConstraint, Numeric, UniqueConstraint, Index
from sqlmodel import Field, Relationship

from src.models.base import BaseModel

if TYPE_CHECKING:
    from src.models.order_item import OrderItem


class OrderStatus(str, Enum):
    RECEIVED = "RECEIVED"
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    CONFIRMED = "CONFIRMED"
    REJECTED = "REJECTED"
    PROCESSING = "PROCESSING"
    DISPATCHED = "DISPATCHED"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


class Order(BaseModel, table=True):
    __tablename__ = "orders"

    __table_args__ = (
        UniqueConstraint(
            "distributor_id",
            "order_number",
            name="uq_order_distributor_number",
        ),
        # NULL keys are distinct in PostgreSQL, so orders without a key are unaffected.
        UniqueConstraint(
            "distributor_id",
            "idempotency_key",
            name="uq_order_distributor_idempotency_key",
        ),
        CheckConstraint("total_amount >= 0", name="ck_order_total_nonnegative"),
        # Date-range analytics per tenant (dashboard sales, order trends).
        Index("ix_orders_distributor_created", "distributor_id", "created_at"),
    )

    distributor_id: UUID = Field(
        foreign_key="distributors.id",
        index=True,
    )

    retailer_id: UUID = Field(
        foreign_key="retailers.id",
        index=True,
    )

    order_number: str = Field(max_length=30)

    status: OrderStatus = Field(default=OrderStatus.RECEIVED, index=True)

    # Always recalculated by the backend from the order's items.
    total_amount: Decimal = Field(
        default=Decimal("0.00"),
        sa_type=Numeric(14, 2),
    )

    notes: str | None = Field(default=None)

    # Set when the client sends an Idempotency-Key header on creation.
    idempotency_key: str | None = Field(default=None, max_length=255)
    idempotency_request_hash: str | None = Field(default=None, max_length=64)

    items: list["OrderItem"] = Relationship(back_populates="order")
