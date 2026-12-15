from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import ConfigDict, field_validator
from sqlmodel import Field, SQLModel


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
    """Relative change: positive to add stock, negative to remove it."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    quantity_delta: Decimal = Field(**QUANTITY)
    reason: str = Field(min_length=1, max_length=255)

    @field_validator("quantity_delta")
    @classmethod
    def reject_zero(cls, value: Decimal) -> Decimal:
        if value == 0:
            raise ValueError("must be non-zero")
        return value


class InventoryRead(SQLModel):
    id: UUID
    distributor_id: UUID
    product_id: UUID
    available_quantity: Decimal
    reserved_quantity: Decimal
    created_at: datetime
    updated_at: datetime
