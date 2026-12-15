from typing import TYPE_CHECKING

from decimal import Decimal
from uuid import UUID

from sqlalchemy import CheckConstraint, Numeric, UniqueConstraint
from sqlmodel import Field, Relationship

from src.models.base import BaseModel

if TYPE_CHECKING:
    from src.models.product import Product


class Inventory(BaseModel, table=True):
    __tablename__ = "inventory"

    __table_args__ = (
        UniqueConstraint(
            "distributor_id",
            "product_id",
            name="uq_inventory_distributor_product",
        ),
        CheckConstraint(
            "available_quantity >= 0",
            name="ck_inventory_available_nonnegative",
        ),
        CheckConstraint(
            "reserved_quantity >= 0",
            name="ck_inventory_reserved_nonnegative",
        ),
    )

    distributor_id: UUID = Field(
        foreign_key="distributors.id",
        index=True,
    )

    product_id: UUID = Field(
        foreign_key="products.id",
        unique=True,
    )

    available_quantity: Decimal = Field(
        default=Decimal("0"),
        sa_type=Numeric(14, 3),
        ge=0,
    )

    reserved_quantity: Decimal = Field(
        default=Decimal("0"),
        sa_type=Numeric(14, 3),
        ge=0,
    )

    product: "Product" = Relationship(back_populates="inventory")