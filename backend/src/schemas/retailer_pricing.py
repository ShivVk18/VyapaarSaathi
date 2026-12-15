from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import ConfigDict
from sqlmodel import Field, SQLModel

from src.services.pricing_service import PriceSource


class RetailerPricingCreate(SQLModel):
    model_config = ConfigDict(extra="forbid")

    retailer_id: UUID
    product_id: UUID
    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)


class RetailerPricingUpdate(SQLModel):
    """
    Only the price can change. To price a different retailer or product,
    create a new record.
    """

    model_config = ConfigDict(extra="forbid")

    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)


class RetailerPricingRead(SQLModel):
    id: UUID
    distributor_id: UUID
    retailer_id: UUID
    product_id: UUID
    price: Decimal
    created_at: datetime
    updated_at: datetime


class EffectivePriceRead(SQLModel):
    retailer_id: UUID
    product_id: UUID
    price: Decimal
    source: PriceSource
