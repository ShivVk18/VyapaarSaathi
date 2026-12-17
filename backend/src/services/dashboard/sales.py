"""GET /dashboard/sales: booked or delivered sales over a date range, grouped by period."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlmodel import Session

from src.models.category import Category
from src.models.order import Order, OrderStatus as S
from src.models.order_item import OrderItem
from src.models.product import Product
from src.models.retailer import Retailer
from src.services.dashboard.common import (
    BOOKED,
    DateRange,
    GroupBy,
    average,
    bucket,
    money,
    pct_change,
    period_starts,
)
from src.services.exceptions import NotFoundError


Basis = Literal["booked", "delivered"]

DEFINITIONS = {
    "booked": "Order value of CONFIRMED, PROCESSING, DISPATCHED and DELIVERED orders, by the date the order was "
              "placed (distributor timezone). Pending, cancelled and rejected orders are excluded.",
    "delivered": "Order value of DELIVERED orders, by the date they were delivered (distributor timezone).",
}


@dataclass(frozen=True)
class SalesFilter:
    retailer_id: UUID | None = None
    product_id: UUID | None = None
    category_id: UUID | None = None

    @property
    def item_level(self) -> bool:
        return self.product_id is not None or self.category_id is not None


def validate_filter(session: Session, distributor_id: UUID, f: SalesFilter) -> None:
    """Filter ids must belong to the caller's distributor (404 otherwise, as everywhere else)."""
    for model, value, code in ((Retailer, f.retailer_id, "RETAILER_NOT_FOUND"),
                               (Product, f.product_id, "PRODUCT_NOT_FOUND"),
                               (Category, f.category_id, "CATEGORY_NOT_FOUND")):
        if value is not None and session.execute(select(model.id).where(
                model.id == value, model.distributor_id == distributor_id)).first() is None:
            raise NotFoundError(code, f"{model.__name__} not found")


def _aggregate(distributor_id: UUID, r: DateRange, basis: Basis, f: SalesFilter, group_by: GroupBy | None):
    date_col = Order.updated_at if basis == "delivered" else Order.created_at
    wanted = [S.DELIVERED] if basis == "delivered" else list(BOOKED)
    if f.item_level:
        # Only the filtered products' lines count; an order counts once.
        value, count = func.sum(OrderItem.subtotal), func.count(func.distinct(Order.id))
    else:
        value, count = func.sum(Order.total_amount), func.count(Order.id)
    columns = [func.coalesce(value, 0), count]
    if group_by:
        period = bucket(date_col, group_by, r.tz).label("period")
        columns.insert(0, period)
    statement = select(*columns).select_from(Order)
    if f.item_level:
        statement = statement.join(OrderItem, OrderItem.order_id == Order.id)
        if f.category_id is not None:
            statement = statement.join(Product, and_(Product.id == OrderItem.product_id,
                                                     Product.category_id == f.category_id))
        if f.product_id is not None:
            statement = statement.where(OrderItem.product_id == f.product_id)
    statement = statement.where(Order.distributor_id == distributor_id, Order.status.in_(wanted),
                                date_col >= r.start_at, date_col < r.end_before)
    if f.retailer_id is not None:
        statement = statement.where(Order.retailer_id == f.retailer_id)
    if group_by:
        statement = statement.group_by(period).order_by(period)
    return statement


def sales(session: Session, distributor_id: UUID, r: DateRange, *, group_by: GroupBy, basis: Basis,
          f: SalesFilter, now: datetime) -> dict[str, Any]:
    validate_filter(session, distributor_id, f)
    total, count = session.execute(_aggregate(distributor_id, r, basis, f, None)).one()
    rows = {row[0]: (row[1], row[2]) for row in session.execute(_aggregate(distributor_id, r, basis, f, group_by))}
    series = []
    for start in period_starts(r, group_by):
        value, n = rows.get(start, (0, 0))
        series.append({"period_start": start, "sales": money(value), "order_count": n,
                       "average_order_value": average(value, n)})

    previous = r.previous()
    prev_total, prev_count = session.execute(_aggregate(distributor_id, previous, basis, f, None)).one()
    return {
        "start_date": r.start, "end_date": r.end, "timezone": r.tz.key, "currency": "INR",
        "group_by": group_by, "basis": basis, "definition": DEFINITIONS[basis],
        "filters": {"retailer_id": f.retailer_id, "product_id": f.product_id, "category_id": f.category_id},
        "total_sales": money(total), "order_count": count, "average_order_value": average(total, count),
        "series": series,
        "previous_period": {
            "start_date": previous.start, "end_date": previous.end,
            "total_sales": money(prev_total), "order_count": prev_count,
            "average_order_value": average(prev_total, prev_count),
            "sales_change_pct": pct_change(money(total), money(prev_total)),
            "order_count_change_pct": pct_change(count, prev_count),
        },
        "generated_at": now,
    }
