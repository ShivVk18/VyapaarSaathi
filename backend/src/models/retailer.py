from typing import TYPE_CHECKING

from decimal import Decimal
from uuid import UUID

from sqlalchemy import Numeric
from sqlmodel import (
    Field,
    Relationship,
    UniqueConstraint,
)

from src.models.base import BaseModel

if TYPE_CHECKING:
    from src.models.distributor import Distributor
    from src.models.retailer_pricing import RetailerPricing


class Retailer(BaseModel, table=True):
    __tablename__ = "retailers"

    __table_args__ = (
        UniqueConstraint(
            "distributor_id",
            "phone",
            name="uq_retailer_distributor_phone",
        ),
    )

    distributor_id: UUID = Field(
        foreign_key="distributors.id",
        index=True,
    )

    name: str = Field(max_length=150, index=True)
    phone: str = Field(max_length=20)
    address: str | None = Field(default=None)

    credit_limit: Decimal = Field(
        default=Decimal("0.00"),
        sa_type=Numeric(12, 2),
        ge=0,
    )

    is_active: bool = Field(default=True)

    distributor: "Distributor" = Relationship(back_populates="retailers")

    pricing: list["RetailerPricing"] = Relationship(
        back_populates="retailer"
    )