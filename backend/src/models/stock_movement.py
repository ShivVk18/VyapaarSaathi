from decimal import Decimal
from enum import Enum
from uuid import UUID

from sqlalchemy import CheckConstraint, Numeric
from sqlmodel import Field

from src.models.base import BaseModel


class MovementType(str, Enum):
    STOCK_IN = "STOCK_IN"        # available += quantity (goods received)
    STOCK_OUT = "STOCK_OUT"      # reserved  -= quantity (goods dispatched)
    RESERVED = "RESERVED"        # available -= quantity, reserved += quantity
    RELEASED = "RELEASED"        # reserved  -= quantity, available += quantity
    ADJUSTMENT = "ADJUSTMENT"    # available += quantity (signed; corrections)


class StockMovement(BaseModel, table=True):
    """
    Append-only stock ledger. Rows are never updated or deleted; a database
    trigger (see migration) rejects UPDATE and DELETE.
    """

    __tablename__ = "stock_movements"

    __table_args__ = (
        CheckConstraint(
            "(movement_type = 'ADJUSTMENT' AND quantity <> 0)"
            " OR (movement_type <> 'ADJUSTMENT' AND quantity > 0)",
            name="ck_stock_movement_quantity_sign",
        ),
    )

    distributor_id: UUID = Field(
        foreign_key="distributors.id",
        index=True,
    )

    product_id: UUID = Field(
        foreign_key="products.id",
        index=True,
    )

    order_id: UUID | None = Field(
        default=None,
        foreign_key="orders.id",
        index=True,
    )

    movement_type: MovementType = Field(index=True)

    # Positive for every type except ADJUSTMENT, which is signed.
    quantity: Decimal = Field(sa_type=Numeric(14, 3))

    reason: str = Field(max_length=255)
