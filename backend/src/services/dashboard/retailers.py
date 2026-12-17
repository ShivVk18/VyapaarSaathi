"""
GET /dashboard/retailers: staff-facing retailer analytics for one
distributor. Phone numbers and addresses are not included; credit figures
only for users allowed to read credit.
"""

from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import func, nulls_first, or_, select
from sqlmodel import Session

from src.models.order import Order
from src.models.retailer import Retailer
from src.services.dashboard import queries
from src.services.dashboard.common import BOOKED, PLACED, DateRange, average, money


SortBy = Literal["sales", "orders", "name", "last_order", "outstanding"]


def _activity(distributor_id: UUID, r: DateRange):
    """Per retailer: booked orders and value in range, plus lifetime last order and order count."""
    in_range = (Order.created_at >= r.start_at) & (Order.created_at < r.end_before)
    return (
        select(
            Order.retailer_id.label("retailer_id"),
            func.count().filter(Order.status.in_(BOOKED), in_range).label("orders"),
            func.coalesce(func.sum(Order.total_amount).filter(Order.status.in_(BOOKED), in_range), 0).label("sales"),
            func.max(Order.created_at).filter(Order.status.in_(PLACED)).label("last_order_at"),
            func.count().filter(Order.status.in_(BOOKED)).label("lifetime_orders"),
        )
        .where(Order.distributor_id == distributor_id)
        .group_by(Order.retailer_id)
        .subquery()
    )


def retailers(session: Session, distributor_id: UUID, r: DateRange, *, now: datetime, include_credit: bool,
              top: int, inactive_days: int, skip: int, limit: int, sort_by: SortBy) -> dict[str, Any]:
    a = _activity(distributor_id, r)
    b = queries.retailer_balances(distributor_id).subquery()
    orders_n = func.coalesce(a.c.orders, 0)
    sales_v = func.coalesce(a.c.sales, 0)
    balance = func.coalesce(b.c.balance, 0)
    base = (
        select(Retailer.id, Retailer.name, Retailer.is_active, Retailer.credit_limit,
               orders_n.label("orders"), sales_v.label("sales"), a.c.last_order_at,
               func.coalesce(a.c.lifetime_orders, 0).label("lifetime_orders"), balance.label("balance"))
        .select_from(Retailer)
        .outerjoin(a, a.c.retailer_id == Retailer.id)
        .outerjoin(b, b.c.retailer_id == Retailer.id)
        .where(Retailer.distributor_id == distributor_id)
    )

    def row_out(row) -> dict[str, Any]:
        out = {"retailer_id": row.id, "name": row.name, "is_active": row.is_active, "orders": row.orders,
               "sales": money(row.sales), "average_order_value": average(row.sales, row.orders),
               "last_order_at": row.last_order_at, "lifetime_orders": row.lifetime_orders,
               "outstanding_balance": None, "credit_limit": None}
        if include_credit:
            out["outstanding_balance"], out["credit_limit"] = money(row.balance), money(row.credit_limit)
        return out

    top_by_value = session.execute(base.where(sales_v > 0).order_by(sales_v.desc(), Retailer.name).limit(top)).all()
    top_by_count = session.execute(base.where(orders_n > 0).order_by(orders_n.desc(), sales_v.desc(), Retailer.name)
                                   .limit(top)).all()

    cutoff = now - timedelta(days=inactive_days)
    lapsed = base.where(Retailer.is_active.is_(True),
                        or_(a.c.last_order_at.is_(None), a.c.last_order_at < cutoff))
    lapsed_count = session.execute(select(func.count()).select_from(lapsed.subquery())).scalar_one()
    lapsed_rows = session.execute(lapsed.order_by(nulls_first(a.c.last_order_at.asc()), Retailer.name)
                                  .limit(top)).all()

    if sort_by == "outstanding" and not include_credit:
        sort_by = "sales"
    order_by = {
        "sales": (sales_v.desc(), Retailer.name), "orders": (orders_n.desc(), Retailer.name),
        "name": (Retailer.name,), "last_order": (a.c.last_order_at.desc().nulls_last(), Retailer.name),
        "outstanding": (balance.desc(), Retailer.name),
    }[sort_by]
    total = session.execute(select(func.count()).where(Retailer.distributor_id == distributor_id)).scalar_one()
    page = session.execute(base.order_by(*order_by, Retailer.id).offset(skip).limit(limit)).all()
    active = session.execute(select(func.count()).where(Retailer.distributor_id == distributor_id,
                                                        Retailer.is_active.is_(True))).scalar_one()
    return {
        "start_date": r.start, "end_date": r.end, "timezone": r.tz.key, "currency": "INR",
        "active_retailers": active,
        "top_by_sales": [row_out(x) for x in top_by_value],
        "top_by_order_count": [row_out(x) for x in top_by_count],
        "inactive": {"days": inactive_days, "count": lapsed_count, "retailers": [row_out(x) for x in lapsed_rows]},
        "retailers": {"total": total, "skip": skip, "limit": limit, "sort_by": sort_by,
                      "items": [row_out(x) for x in page]},
        "generated_at": now,
    }
