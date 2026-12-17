"""GET /dashboard/orders: status mix, volume trend, top products, clarifications and bottlenecks."""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import String, and_, cast, func, select
from sqlmodel import Session

from src.models.audit_log import AuditLog
from src.models.order import Order, OrderStatus as S
from src.models.product import Product
from src.models.retailer import Retailer
from src.services.dashboard import queries
from src.services.dashboard.common import (
    BOOKED,
    CLOSED_UNSOLD,
    OPEN,
    PLACED,
    DateRange,
    GroupBy,
    average,
    bucket,
    money,
    period_starts,
    quantity,
)


def _hours(value) -> Decimal | None:
    return None if value is None else Decimal(value).quantize(Decimal("0.1"))


def top_products(session: Session, distributor_id: UUID, r: DateRange, *, order_by: str, top: int) -> list[dict]:
    d = queries.demand(distributor_id, r.start_at, r.end_before).subquery()
    rows = session.execute(
        select(d.c.product_id, Product.name, Product.sku, Product.unit, d.c.quantity, d.c.revenue, d.c.order_count)
        .join(Product, Product.id == d.c.product_id)
        .order_by(getattr(d.c, order_by).desc(), Product.name)
        .limit(top)
    ).all()
    return [{"product_id": row.product_id, "name": row.name, "sku": row.sku, "unit": row.unit,
             "quantity": quantity(row.quantity), "revenue": money(row.revenue), "order_count": row.order_count}
            for row in rows]


def _lead_times(session: Session, distributor_id: UUID, r: DateRange) -> dict[str, Any]:
    """
    Average hours between lifecycle steps for orders placed in the range,
    from the audit log (the order row keeps no per-status timestamps).
    """
    def step(action: str, status: str | None = None):
        conditions = [AuditLog.distributor_id == distributor_id, AuditLog.entity_type == "order",
                      AuditLog.action == action]
        if status:
            conditions.append(AuditLog.new_values["status"].astext == status)
        return (select(AuditLog.entity_id.label("order_id"), func.min(AuditLog.created_at).label("at"))
                .where(*conditions).group_by(AuditLog.entity_id).subquery())

    confirmed = step("order.confirmed")
    dispatched = step("order.status_changed", S.DISPATCHED.value)
    delivered = step("order.status_changed", S.DELIVERED.value)
    order_key = cast(Order.id, String)

    def avg_hours(later, earlier):
        return func.avg(func.extract("epoch", later - earlier) / 3600)

    row = session.execute(
        select(
            avg_hours(confirmed.c.at, Order.created_at), func.count(confirmed.c.at),
            avg_hours(dispatched.c.at, confirmed.c.at), func.count(dispatched.c.at),
            avg_hours(delivered.c.at, dispatched.c.at), func.count(delivered.c.at),
        )
        .select_from(Order)
        .outerjoin(confirmed, confirmed.c.order_id == order_key)
        .outerjoin(dispatched, dispatched.c.order_id == order_key)
        .outerjoin(delivered, delivered.c.order_id == order_key)
        .where(Order.distributor_id == distributor_id, Order.created_at >= r.start_at,
               Order.created_at < r.end_before)
    ).one()
    return {
        "placed_to_confirmed_hours": _hours(row[0]), "confirmed_orders": row[1],
        "confirmed_to_dispatched_hours": _hours(row[2]), "dispatched_orders": row[3],
        "dispatched_to_delivered_hours": _hours(row[4]), "delivered_orders": row[5],
    }


def orders(session: Session, distributor_id: UUID, r: DateRange, *, group_by: GroupBy, now: datetime,
           top: int, stale_hours: int) -> dict[str, Any]:
    in_range = and_(Order.distributor_id == distributor_id, Order.created_at >= r.start_at,
                    Order.created_at < r.end_before)

    by_status = dict(session.execute(
        select(Order.status, func.count()).where(in_range).group_by(Order.status)).all())

    period = bucket(Order.created_at, group_by, r.tz).label("period")
    trend_rows = {row.period: row for row in session.execute(
        select(period,
               func.count().filter(Order.status.in_(PLACED)).label("placed"),
               func.count().filter(Order.status.in_(BOOKED)).label("booked"),
               func.coalesce(func.sum(Order.total_amount).filter(Order.status.in_(BOOKED)), 0).label("value"))
        .where(in_range).group_by(period))}
    trend = []
    for start in period_starts(r, group_by):
        row = trend_rows.get(start)
        trend.append({"period_start": start, "placed_orders": row.placed if row else 0,
                      "booked_orders": row.booked if row else 0,
                      "booked_value": money(row.value if row else 0)})

    booked_count = sum(by_status.get(s, 0) for s in BOOKED)
    booked_value = sum((t["booked_value"] for t in trend), Decimal("0"))

    # Current snapshot of open orders: how long each has been in its status
    # (since its last change; RECEIVED orders also change when items are edited).
    age_hours = func.extract("epoch", now - Order.updated_at) / 3600
    stale = now - timedelta(hours=stale_hours)
    bottlenecks = {row.status: row for row in session.execute(
        select(Order.status, func.count().label("n"), func.avg(age_hours).label("avg_h"),
               func.max(age_hours).label("max_h"), func.count().filter(Order.updated_at < stale).label("stale"))
        .where(Order.distributor_id == distributor_id, Order.status.in_(OPEN)).group_by(Order.status))}

    waiting = session.execute(
        select(Order.id, Order.order_number, Order.retailer_id, Retailer.name, Order.total_amount,
               Order.updated_at)
        .join(Retailer, Retailer.id == Order.retailer_id)
        .where(Order.distributor_id == distributor_id, Order.status == S.NEEDS_CLARIFICATION)
        .order_by(Order.updated_at).limit(top)
    ).all()

    return {
        "start_date": r.start, "end_date": r.end, "timezone": r.tz.key, "currency": "INR", "group_by": group_by,
        "orders_by_status": {s.value: by_status.get(s, 0) for s in S},
        "placed_orders": sum(by_status.get(s, 0) for s in PLACED),
        "booked_orders": booked_count,
        "average_order_value": average(booked_value, booked_count),
        "trend": trend,
        "top_products_by_quantity": top_products(session, distributor_id, r, order_by="quantity", top=top),
        "top_products_by_revenue": top_products(session, distributor_id, r, order_by="revenue", top=top),
        "needing_clarification": {
            "count": bottlenecks[S.NEEDS_CLARIFICATION].n if S.NEEDS_CLARIFICATION in bottlenecks else 0,
            "oldest": [{"order_id": w.id, "order_number": w.order_number, "retailer_id": w.retailer_id,
                        "retailer_name": w.name, "total_amount": money(w.total_amount),
                        "waiting_hours": _hours((now - w.updated_at).total_seconds() / 3600)} for w in waiting],
        },
        "rejected_orders": by_status.get(S.REJECTED, 0),
        "cancelled_orders": by_status.get(S.CANCELLED, 0),
        "rejection_and_cancellation_rate_pct": (
            (Decimal(sum(by_status.get(s, 0) for s in CLOSED_UNSOLD)) * 100 / sum(by_status.values()))
            .quantize(Decimal("0.1")) if by_status else None),
        "bottlenecks": [
            {"status": s.value, "open_orders": bottlenecks[s].n if s in bottlenecks else 0,
             "average_hours_in_status": _hours(bottlenecks[s].avg_h) if s in bottlenecks else None,
             "max_hours_in_status": _hours(bottlenecks[s].max_h) if s in bottlenecks else None,
             "over_threshold": bottlenecks[s].stale if s in bottlenecks else 0}
            for s in OPEN
        ],
        "stale_order_hours": stale_hours,
        "lead_times": _lead_times(session, distributor_id, r),
        "generated_at": now,
    }
