"""
GET /dashboard/inventory: stock position and demand.

Products have no cost price, so there is no cost valuation. Stock is
valued at base_price (the list selling price) and labelled as such.
"""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlmodel import Session

from src.models.order import Order
from src.models.product import Product
from src.services.dashboard import queries
from src.services.dashboard.common import PLACED, DateRange, money, quantity
from src.services.dashboard.orders import top_products


def _level(row) -> dict[str, Any]:
    return {"product_id": row.product_id, "name": row.name, "sku": row.sku, "unit": row.unit,
            "available_quantity": quantity(row.available), "reserved_quantity": quantity(row.reserved),
            "low_stock_threshold": quantity(row.threshold), "threshold_is_default": row.threshold_is_default,
            "tracked": row.tracked}


def inventory(session: Session, distributor_id: UUID, r: DateRange, *, now: datetime, top: int,
              slow_moving_days: int) -> dict[str, Any]:
    levels = queries.stock_levels(distributor_id).subquery()
    totals = session.execute(select(
        func.count(),
        func.count().filter(levels.c.available <= 0),
        func.count().filter(levels.c.available > 0, levels.c.available <= levels.c.threshold),
        func.coalesce(func.sum(levels.c.available * levels.c.base_price), 0),
        func.coalesce(func.sum(levels.c.reserved * levels.c.base_price), 0),
    ).select_from(levels)).one()

    out_rows = session.execute(select(levels).where(levels.c.available <= 0)
                               .order_by(levels.c.name).limit(top)).all()
    low_rows = session.execute(select(levels).where(levels.c.available > 0, levels.c.available <= levels.c.threshold)
                               .order_by((levels.c.available / func.nullif(levels.c.threshold, 0)).asc().nulls_last(),
                                         levels.c.name).limit(top)).all()

    events = queries.stock_out_events(distributor_id, r.start_at, r.end_before).subquery()
    stock_outs = session.execute(
        select(events.c.product_id, Product.name, Product.sku, events.c.stock_outs, events.c.last_stock_out_at)
        .join(Product, Product.id == events.c.product_id)
        .order_by(events.c.stock_outs.desc(), events.c.last_stock_out_at.desc()).limit(top)
    ).all()

    # Slow movers: stock on hand but no booked demand in the window. Only
    # meaningful once the distributor has at least that much order history.
    window_start = now - timedelta(days=slow_moving_days)
    first_order = session.execute(select(func.min(Order.created_at)).where(
        Order.distributor_id == distributor_id, Order.status.in_(PLACED))).scalar_one()
    sufficient = first_order is not None and first_order <= window_start
    slow: list[dict] = []
    slow_count = 0
    if sufficient:
        recent = queries.demand(distributor_id, window_start, now).subquery()
        on_hand = levels.c.available + levels.c.reserved
        slow_q = (select(levels, (on_hand * levels.c.base_price).label("value"))
                  .outerjoin(recent, recent.c.product_id == levels.c.product_id)
                  .where(on_hand > 0, recent.c.product_id.is_(None)))
        slow_count = session.execute(select(func.count()).select_from(slow_q.subquery())).scalar_one()
        slow = [{**_level(row), "stock_value_at_base_price": money(row.value)}
                for row in session.execute(slow_q.order_by((on_hand * levels.c.base_price).desc(), levels.c.name)
                                           .limit(top)).all()]

    return {
        "start_date": r.start, "end_date": r.end, "timezone": r.tz.key, "currency": "INR",
        "active_products": totals[0],
        "out_of_stock": {"count": totals[1], "products": [_level(x) for x in out_rows]},
        "low_stock": {"count": totals[2], "products": [_level(x) for x in low_rows]},
        "stock_value_at_base_price": {
            "available": money(totals[3]), "reserved": money(totals[4]), "total": money(totals[3] + totals[4]),
            "note": "Valued at each product's base selling price, not cost.",
        },
        "cost_valuation": {"available": False, "reason": "Products have no cost price, so stock cannot be valued "
                                                         "at cost."},
        "highest_demand": top_products(session, distributor_id, r, order_by="quantity", top=top),
        "stock_outs": [{"product_id": x.product_id, "name": x.name, "sku": x.sku, "stock_outs": x.stock_outs,
                        "last_stock_out_at": x.last_stock_out_at} for x in stock_outs],
        "slow_moving": {"days": slow_moving_days, "sufficient_history": sufficient, "count": slow_count,
                        "products": slow},
        "generated_at": now,
    }
