from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import ConfigDict, field_validator
from sqlmodel import Field, SQLModel


class ProductCreate(SQLModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    category_id: UUID
    name: str = Field(min_length=1, max_length=200)
    sku: str = Field(min_length=1, max_length=100)
    brand: str | None = Field(default=None, max_length=100)
    unit: str = Field(min_length=1, max_length=30)
    base_price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)


class ProductUpdate(SQLModel):
    """Only these fields can be changed; anything else is rejected (422)."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    category_id: UUID | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    sku: str | None = Field(default=None, min_length=1, max_length=100)
    brand: str | None = Field(default=None, max_length=100)
    unit: str | None = Field(default=None, min_length=1, max_length=30)
    base_price: Decimal | None = Field(
        default=None,
        ge=0,
        max_digits=12,
        decimal_places=2,
    )

    @field_validator("category_id", "name", "sku", "unit", "base_price")
    @classmethod
    def reject_explicit_null(cls, value):
        # Omit a field to leave it unchanged; these columns cannot be null.
        if value is None:
            raise ValueError("cannot be null")
        return value


class ProductRead(SQLModel):
    id: UUID
    distributor_id: UUID
    category_id: UUID
    name: str
    sku: str
    brand: str | None
    unit: str
    base_price: Decimal
    is_active: bool
    created_at: datetime
    updated_at: datetime
