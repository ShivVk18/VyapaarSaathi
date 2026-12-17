from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, field_validator, model_validator
from sqlmodel import Field, SQLModel

from src.models.stock_movement import MovementType


# Matches inventory quantity columns: Numeric(14, 3).
QUANTITY = dict(max_digits=14, decimal_places=3)


class InventoryCreate(SQLModel):
    """reserved_quantity always starts at 0 and is not client-settable."""

    model_config = ConfigDict(extra="forbid")

    product_id: UUID
    available_quantity: Decimal = Field(default=Decimal("0"), ge=0, **QUANTITY)


class InventoryUpdate(SQLModel):
    """
    Set an absolute stock count (e.g. after a physical stock-take). The
    difference is recorded in the adjustment ledger, so a reason is required.
    reserved_quantity cannot be changed here.
    """

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    available_quantity: Decimal = Field(ge=0, **QUANTITY)
    reason: str = Field(min_length=1, max_length=255)


class InventoryAdjust(SQLModel):
    """
    Relative change: positive to add stock, negative to remove it.
    STOCK_IN records goods received (positive only); ADJUSTMENT is a signed
    correction (damage, count errors).
    """

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    quantity_delta: Decimal = Field(**QUANTITY)
    reason: str = Field(min_length=1, max_length=255)
    movement_type: Literal[MovementType.STOCK_IN, MovementType.ADJUSTMENT] = (
        MovementType.ADJUSTMENT
    )

    @field_validator("quantity_delta")
    @classmethod
    def reject_zero(cls, value: Decimal) -> Decimal:
        if value == 0:
            raise ValueError("must be non-zero")
        return value

    @model_validator(mode="after")
    def stock_in_is_positive(self) -> "InventoryAdjust":
        if self.movement_type == MovementType.STOCK_IN and self.quantity_delta < 0:
            raise ValueError("STOCK_IN quantity_delta must be positive")
        return self


class InventoryThresholdUpdate(SQLModel):
    """Low-stock threshold for dashboards; null = the configured default."""

    model_config = ConfigDict(extra="forbid")

    low_stock_threshold: Decimal | None = Field(ge=0, **QUANTITY)


class InventoryRead(SQLModel):
    id: UUID
    distributor_id: UUID
    product_id: UUID
    available_quantity: Decimal
    reserved_quantity: Decimal
    low_stock_threshold: Decimal | None = None
    created_at: datetime
    updated_at: datetime
