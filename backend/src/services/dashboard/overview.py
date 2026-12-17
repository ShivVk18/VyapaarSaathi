"""GET /dashboard/overview: today's figures and current workload, in a handful of aggregate queries."""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlmodel import Session

from src.models.conversation import Conversation, ConversationStatus
from src.models.order import Order, OrderStatus as S
from src.models.retailer import Retailer
from src.services.dashboard import queries
from src.services.dashboard.common import (
    AWAITING_APPROVAL,
    BOOKED,
    IN_PROGRESS,
    PENDING_CONFIRMATION,
    PLACED,
    local_midnight,
    money,
    tenant_zone,
)


def overview(session: Session, distributor_id: UUID, *, now: datetime, include_credit: bool,
             stale_hours: int = 24) -> dict[str, Any]:
    tz = tenant_zone(session, distributor_id)
    today = now.astimezone(tz).date()
    day_start = local_midnight(today, tz)
    week_start = local_midnight(today - timedelta(days=today.weekday()), tz)
    month_start = local_midnight(today.replace(day=1), tz)
    tomorrow = local_midnight(today + timedelta(days=1), tz)
    stale_before = now - timedelta(hours=stale_hours)
    mine = Order.distributor_id == distributor_id

    def count_where(*conditions):
        return func.count().filter(and_(*conditions))

    def sales_since(start):
        return func.coalesce(func.sum(Order.total_amount).filter(
            Order.status.in_(BOOKED), Order.created_at >= start, Order.created_at < tomorrow), 0)

    # One pass over the tenant's orders: snapshot counts and period sales.
    o = session.execute(select(
        count_where(Order.status.in_(PLACED), Order.created_at >= day_start, Order.created_at < tomorrow),
        count_where(Order.status.in_(PENDING_CONFIRMATION)),
        count_where(Order.status.in_(AWAITING_APPROVAL)),
        count_where(Order.status.in_(IN_PROGRESS)),
        count_where(Order.status == S.DELIVERED, Order.updated_at >= day_start, Order.updated_at < tomorrow),
        count_where(or_(Order.status.in_([S.NEEDS_CLARIFICATION, S.PENDING_APPROVAL]),
                        and_(Order.status == S.RECEIVED, Order.updated_at < stale_before))),
        sales_since(day_start), sales_since(week_start), sales_since(month_start),
    ).where(mine)).one()

    levels = queries.stock_levels(distributor_id).subquery()
    stock = session.execute(select(
        func.count(),
        func.count().filter(levels.c.available <= 0),
        func.count().filter(levels.c.available > 0, levels.c.available <= levels.c.threshold),
    ).select_from(levels)).one()

    active_retailers = session.execute(select(func.count()).where(
        Retailer.distributor_id == distributor_id, Retailer.is_active.is_(True))).scalar_one()
    conversations = session.execute(select(func.count()).where(
        Conversation.distributor_id == distributor_id,
        Conversation.status == ConversationStatus.NEEDS_HUMAN)).scalar_one()

    outstanding = None
    if include_credit:
        balances = queries.retailer_balances(distributor_id).subquery()
        outstanding = money(session.execute(
            select(func.coalesce(func.sum(func.greatest(balances.c.balance, 0)), 0))).scalar_one())

    return {
        "as_of": now, "timezone": tz.key, "currency": "INR", "business_date": today,
        "orders_today": o[0],
        "orders_pending_confirmation": o[1],
        "orders_awaiting_approval": o[2],
        "orders_in_progress": o[3],
        "orders_delivered_today": o[4],
        "orders_requiring_attention": o[5],
        "conversations_requiring_attention": conversations,
        "sales_today": money(o[6]),
        "sales_this_week": money(o[7]),
        "sales_this_month": money(o[8]),
        "outstanding_credit": outstanding,
        "active_retailers": active_retailers,
        "active_products": stock[0],
        "out_of_stock_products": stock[1],
        "low_stock_products": stock[2],
        "stale_order_hours": stale_hours,
    }
