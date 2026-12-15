from decimal import Decimal
from uuid import UUID

from sqlalchemy import CheckConstraint, Numeric
from sqlmodel import Field

from src.models.base import BaseModel


class InventoryAdjustment(BaseModel, table=True):
    """
    Append-only stock ledger: one row per change to available_quantity.
    The sum of quantity_delta for an inventory row equals its available_quantity.
    """

    __tablename__ = "inventory_adjustments"

    __table_args__ = (
        CheckConstraint(
            "quantity_delta <> 0",
            name="ck_inventory_adjustment_delta_nonzero",
        ),
        CheckConstraint(
            "resulting_quantity >= 0",
            name="ck_inventory_adjustment_resulting_nonnegative",
        ),
    )

    distributor_id: UUID = Field(
        foreign_key="distributors.id",
        index=True,
    )

    inventory_id: UUID = Field(
        foreign_key="inventory.id",
        index=True,
    )

    quantity_delta: Decimal = Field(sa_type=Numeric(14, 3))

    # available_quantity right after this change, for auditing.
    resulting_quantity: Decimal = Field(sa_type=Numeric(14, 3))

    reason: str = Field(max_length=255)
