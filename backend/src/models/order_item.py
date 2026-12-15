from typing import TYPE_CHECKING

from decimal import Decimal
from uuid import UUID

from sqlalchemy import CheckConstraint, Numeric, UniqueConstraint
from sqlmodel import Field, Relationship

from src.models.base import BaseModel

if TYPE_CHECKING:
    from src.models.order import Order


class OrderItem(BaseModel, table=True):
    __tablename__ = "order_items"

    __table_args__ = (
        # One line per product; change the quantity instead of adding a second line.
        UniqueConstraint(
            "order_id",
            "product_id",
            name="uq_order_item_order_product",
        ),
        CheckConstraint("quantity > 0", name="ck_order_item_quantity_positive"),
        CheckConstraint("unit_price >= 0", name="ck_order_item_unit_price_nonnegative"),
        # The subtotal can never drift from quantity x unit_price.
        CheckConstraint(
            "subtotal = round(quantity * unit_price, 2)",
            name="ck_order_item_subtotal_matches",
        ),
    )

    order_id: UUID = Field(
        foreign_key="orders.id",
        index=True,
    )

    product_id: UUID = Field(
        foreign_key="products.id",
        index=True,
    )

    quantity: Decimal = Field(sa_type=Numeric(14, 3))

    # Snapshots taken when the item is added; later price or name changes
    # on the product do not alter existing orders.
    unit_price: Decimal = Field(sa_type=Numeric(12, 2))
    product_name_snapshot: str = Field(max_length=200)

    subtotal: Decimal = Field(sa_type=Numeric(14, 2))

    order: "Order" = Relationship(back_populates="items")
