from decimal import Decimal
from typing import Literal
from uuid import UUID

from sqlmodel import Session, select

from src.models.product import Product
from src.models.retailer_pricing import RetailerPricing


PriceSource = Literal["retailer_pricing", "base_price"]


def get_effective_price(
    session: Session,
    retailer_id: UUID,
    product: Product,
) -> tuple[Decimal, PriceSource]:
    """
    Price a retailer pays for a product: their retailer-specific price if one
    exists, otherwise the product's base_price.

    The caller must already have checked that the retailer and product belong
    to the current distributor.
    """
    statement = select(RetailerPricing.price).where(
        RetailerPricing.distributor_id == product.distributor_id,
        RetailerPricing.retailer_id == retailer_id,
        RetailerPricing.product_id == product.id,
    )
    price = session.exec(statement).first()

    if price is not None:
        return price, "retailer_pricing"

    return product.base_price, "base_price"
