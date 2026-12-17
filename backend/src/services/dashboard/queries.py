"""
Reusable SQL building blocks for the dashboard, each scoped to one
distributor. They return SQLAlchemy selectables (no rows are loaded here),
so endpoints compose them into a few aggregate queries.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, case, func, literal, select
from sqlalchemy.sql import Select

from src.core.config import settings
from src.models.credit_ledger import CreditLedger, TransactionType
from src.models.inventory import Inventory
from src.models.order import Order
from src.models.order_item import OrderItem
from src.models.product import Product
from src.models.stock_movement import MovementType, StockMovement
from src.services.credit_service import signed_amount
from src.services.dashboard.common import BOOKED


def stock_levels(distributor_id: UUID) -> Select:
    """
    Every active product with its stock. A product without an inventory row
    has no stock: order confirmation treats it the same way.
    Columns: product_id, name, sku, unit, base_price, available, reserved,
    threshold, threshold_is_default, tracked.
    """
    default = literal(settings.LOW_STOCK_DEFAULT_THRESHOLD)
    return (
        select(
            Product.id.label("product_id"), Product.name, Product.sku, Product.unit, Product.base_price,
            func.coalesce(Inventory.available_quantity, 0).label("available"),
            func.coalesce(Inventory.reserved_quantity, 0).label("reserved"),
            func.coalesce(Inventory.low_stock_threshold, default).label("threshold"),
            (Inventory.low_stock_threshold.is_(None)).label("threshold_is_default"),
            Inventory.id.is_not(None).label("tracked"),
        )
        .select_from(Product)
        .outerjoin(Inventory, and_(Inventory.product_id == Product.id, Inventory.distributor_id == distributor_id))
        .where(Product.distributor_id == distributor_id, Product.is_active.is_(True))
    )


def demand(distributor_id: UUID, start_at: datetime, end_before: datetime) -> Select:
    """
    Booked demand per product for orders placed in [start_at, end_before).
    Columns: product_id, quantity, revenue, order_count, last_ordered_at.
    """
    return (
        select(
            OrderItem.product_id.label("product_id"),
            func.sum(OrderItem.quantity).label("quantity"),
            func.sum(OrderItem.subtotal).label("revenue"),
            func.count(func.distinct(Order.id)).label("order_count"),
            func.max(Order.created_at).label("last_ordered_at"),
        )
        .select_from(OrderItem)
        .join(Order, Order.id == OrderItem.order_id)
        .where(Order.distributor_id == distributor_id, Order.status.in_(BOOKED),
               Order.created_at >= start_at, Order.created_at < end_before)
        .group_by(OrderItem.product_id)
    )


def retailer_balances(distributor_id: UUID, *, before: datetime | None = None) -> Select:
    """Ledger balance per retailer (credit_ledger is the only source). Columns: retailer_id, balance, last_payment_at, last_entry_at."""
    statement = (
        select(
            CreditLedger.retailer_id.label("retailer_id"),
            func.sum(signed_amount()).label("balance"),
            func.max(case((CreditLedger.transaction_type == TransactionType.PAYMENT, CreditLedger.created_at)))
            .label("last_payment_at"),
            func.max(CreditLedger.created_at).label("last_entry_at"),
        )
        .where(CreditLedger.distributor_id == distributor_id)
        .group_by(CreditLedger.retailer_id)
    )
    if before is not None:
        statement = statement.where(CreditLedger.created_at < before)
    return statement


def stock_out_events(distributor_id: UUID, start_at: datetime, end_before: datetime) -> Select:
    """
    Stock-outs rebuilt from the stock ledger: every change to available
    stock is a StockMovement (opening stock included), so the running sum of
    their effects is the available quantity after each movement. A stock-out
    is a movement that took available stock from above zero to zero.
    Columns: product_id, stock_outs, last_stock_out_at.
    """
    effect = case(
        (StockMovement.movement_type.in_([MovementType.STOCK_IN, MovementType.ADJUSTMENT, MovementType.RELEASED]),
         StockMovement.quantity),
        (StockMovement.movement_type == MovementType.RESERVED, -StockMovement.quantity),
        else_=0,
    )
    running = (
        select(
            StockMovement.product_id,
            StockMovement.created_at,
            effect.label("effect"),
            func.sum(effect).over(partition_by=StockMovement.product_id,
                                  order_by=(StockMovement.created_at, StockMovement.id)).label("available_after"),
        )
        .where(StockMovement.distributor_id == distributor_id, StockMovement.created_at < end_before)
        .subquery()
    )
    return (
        select(running.c.product_id, func.count().label("stock_outs"),
               func.max(running.c.created_at).label("last_stock_out_at"))
        .where(running.c.available_after == 0, running.c.effect < 0, running.c.created_at >= start_at)
        .group_by(running.c.product_id)
    )
