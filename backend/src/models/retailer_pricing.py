from typing import TYPE_CHECKING

from decimal import Decimal
from uuid import UUID

from sqlalchemy import Numeric, UniqueConstraint
from sqlmodel import Field, Relationship

from src.models.base import BaseModel

if TYPE_CHECKING:
    from src.models.product import Product
    from src.models.retailer import Retailer


class RetailerPricing(BaseModel, table=True):
    __tablename__ = "retailer_pricing"

    __table_args__ = (
        UniqueConstraint(
            "distributor_id",
            "retailer_id",
            "product_id",
            name="uq_retailer_product_price",
        ),
    )

    distributor_id: UUID = Field(
        foreign_key="distributors.id",
        index=True,
    )

    retailer_id: UUID = Field(
        foreign_key="retailers.id",
        index=True,
    )

    product_id: UUID = Field(
        foreign_key="products.id",
        index=True,
    )

    price: Decimal = Field(
        sa_type=Numeric(12, 2),
        ge=0,
    )

    retailer: "Retailer" = Relationship(back_populates="pricing")

    product: "Product" = Relationship(
        back_populates="retailer_pricing"
    )