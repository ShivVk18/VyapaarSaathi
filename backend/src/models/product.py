from typing import TYPE_CHECKING, Optional

from decimal import Decimal
from uuid import UUID

from sqlalchemy import Numeric
from sqlmodel import Field, Relationship, UniqueConstraint

from src.models.base import BaseModel

if TYPE_CHECKING:
    from src.models.category import Category
    from src.models.distributor import Distributor
    from src.models.inventory import Inventory
    from src.models.retailer_pricing import RetailerPricing


class Product(BaseModel, table=True):
    __tablename__ = "products"

    __table_args__ = (
        UniqueConstraint(
            "distributor_id",
            "sku",
            name="uq_product_distributor_sku",
        ),
    )

    distributor_id: UUID = Field(
        foreign_key="distributors.id",
        index=True,
    )

    category_id: UUID = Field(
        foreign_key="categories.id",
        index=True,
    )

    name: str = Field(max_length=200, index=True)
    sku: str = Field(max_length=100)
    brand: str | None = Field(default=None, max_length=100)

    unit: str = Field(max_length=30)

    base_price: Decimal = Field(
        sa_type=Numeric(12, 2),
        ge=0,
    )

    is_active: bool = Field(default=True)

    distributor: "Distributor" = Relationship(back_populates="products")

    category: "Category" = Relationship(back_populates="products")

    inventory: Optional["Inventory"] = Relationship(
        back_populates="product"
    )

    retailer_pricing: list["RetailerPricing"] = Relationship(
        back_populates="product"
    )