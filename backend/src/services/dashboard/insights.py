"""
GET /dashboard/insights: deterministic, rule-based insights computed from
database records. No model is involved. Each insight states its rule and
the numbers behind it, and its created_at is the time of the underlying
fact (the stock-out, the approval request, the last order...), so the same
data always yields the same insights.

Rules (thresholds are request parameters with these defaults)
  FREQUENT_STOCK_OUT     product hit zero free stock >= 2 times in the last 30 days
                         (critical if it is out of stock now)
  DECLINING_RETAILER     booked orders in the last 30 days <= half of the 30 days
                         before, which had >= 3 (critical if none recently)
  STALE_APPROVAL         approval PENDING for more than 24 hours (critical past 3x)
  HIGH_CREDIT_EXPOSURE   ledger balance >= 80% of the credit limit (critical above
                         100%); only for users who may read credit
  HIGH_DEMAND            product's booked quantity in the last 7 days >= 2x its
                         weekly average over the 28 days before, on >= 3 orders
  CONVERSATION_NEEDS_PERSON  conversation in NEEDS_HUMAN
  ORDER_NEEDS_CLARIFICATION  order in NEEDS_CLARIFICATION for more than 24 hours
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlmodel import Session

from src.models.approval import Approval, ApprovalStatus
from src.models.conversation import Conversation, ConversationStatus
from src.models.order import Order, OrderStatus as S
from src.models.product import Product
from src.models.retailer import Retailer
from src.services.dashboard import queries
from src.services.dashboard.common import BOOKED, money, quantity


SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}
INSIGHT_TYPES = ("FREQUENT_STOCK_OUT", "DECLINING_RETAILER", "STALE_APPROVAL", "HIGH_CREDIT_EXPOSURE",
                 "HIGH_DEMAND", "CONVERSATION_NEEDS_PERSON", "ORDER_NEEDS_CLARIFICATION")


@dataclass(frozen=True)
class Rules:
    window_days: int = 30
    stock_out_min: int = 2
    approval_hours: int = 24
    clarification_hours: int = 24
    credit_pct: int = 80
    demand_ratio: Decimal = Decimal("2")
    demand_min_orders: int = 3
    decline_min_orders: int = 3


def _insight(type_: str, severity: str, title: str, description: str, entity_type: str | None,
             entity_id: UUID | None, created_at: datetime, rule: str, **metrics: Any) -> dict[str, Any]:
    return {"id": f"{type_}:{entity_id}", "type": type_, "severity": severity, "title": title,
            "description": description, "related_entity_type": entity_type, "related_entity_id": entity_id,
            "created_at": created_at, "rule": rule, "metrics": metrics}


def _stock_outs(session, d, now, rules: Rules) -> list[dict]:
    events = queries.stock_out_events(d, now - timedelta(days=rules.window_days), now).subquery()
    levels = queries.stock_levels(d).subquery()
    rows = session.execute(
        select(events.c.product_id, levels.c.name, levels.c.available, events.c.stock_outs,
               events.c.last_stock_out_at)
        .join(levels, levels.c.product_id == events.c.product_id)
        .where(events.c.stock_outs >= rules.stock_out_min)).all()
    return [_insight(
        "FREQUENT_STOCK_OUT", "critical" if x.available <= 0 else "warning",
        f"{x.name} keeps running out",
        f"{x.name} ran out of free stock {x.stock_outs} times in the last {rules.window_days} days"
        + (" and is out of stock now." if x.available <= 0 else "."),
        "product", x.product_id, x.last_stock_out_at,
        f"stock-outs in {rules.window_days} days >= {rules.stock_out_min}",
        stock_outs=x.stock_outs, available_quantity=quantity(x.available)) for x in rows]


def _declining(session, d, now, rules: Rules) -> list[dict]:
    recent_start = now - timedelta(days=rules.window_days)
    prior_start = recent_start - timedelta(days=rules.window_days)
    recent = func.count().filter(Order.created_at >= recent_start)
    prior = func.count().filter(Order.created_at < recent_start)
    rows = session.execute(
        select(Order.retailer_id, Retailer.name, recent.label("recent"), prior.label("prior"),
               func.max(Order.created_at).label("last_order_at"))
        .join(Retailer, Retailer.id == Order.retailer_id)
        .where(Order.distributor_id == d, Order.status.in_(BOOKED), Order.created_at >= prior_start,
               Order.created_at < now, Retailer.is_active.is_(True))
        .group_by(Order.retailer_id, Retailer.name)
        .having(and_(prior >= rules.decline_min_orders, recent * 2 <= prior))).all()
    return [_insight(
        "DECLINING_RETAILER", "critical" if x.recent == 0 else "warning",
        f"{x.name} is ordering less",
        f"{x.name} placed {x.recent} order(s) in the last {rules.window_days} days, down from {x.prior} in the "
        f"{rules.window_days} days before.",
        "retailer", x.retailer_id, x.last_order_at,
        f"recent orders <= half of previous {rules.window_days}-day window (previous >= {rules.decline_min_orders})",
        recent_orders=x.recent, previous_orders=x.prior) for x in rows]


def _stale_approvals(session, d, now, rules: Rules) -> list[dict]:
    rows = session.execute(
        select(Approval.id, Approval.created_at, Order.order_number, Order.total_amount, Retailer.name)
        .join(Order, Order.id == Approval.order_id)
        .join(Retailer, Retailer.id == Order.retailer_id)
        .where(Approval.distributor_id == d, Approval.status == ApprovalStatus.PENDING,
               Approval.created_at < now - timedelta(hours=rules.approval_hours))).all()
    out = []
    for x in rows:
        hours = Decimal((now - x.created_at).total_seconds() / 3600).quantize(Decimal("0.1"))
        out.append(_insight(
            "STALE_APPROVAL", "critical" if hours > rules.approval_hours * 3 else "warning",
            f"Order {x.order_number} is waiting for approval",
            f"Order {x.order_number} from {x.name} ({money(x.total_amount)}) has been pending approval for "
            f"{hours} hours.", "approval", x.id, x.created_at,
            f"approval pending > {rules.approval_hours} hours", pending_hours=hours))
    return out


def _credit_exposure(session, d, rules: Rules) -> list[dict]:
    b = queries.retailer_balances(d).subquery()
    rows = session.execute(
        select(b.c.retailer_id, Retailer.name, Retailer.credit_limit, b.c.balance, b.c.last_entry_at)
        .join(Retailer, and_(Retailer.id == b.c.retailer_id, Retailer.distributor_id == d))
        .where(b.c.balance > 0, Retailer.credit_limit > 0,
               b.c.balance * 100 >= Retailer.credit_limit * rules.credit_pct)).all()
    out = []
    for x in rows:
        pct = (Decimal(x.balance) * 100 / x.credit_limit).quantize(Decimal("0.1"))
        out.append(_insight(
            "HIGH_CREDIT_EXPOSURE", "critical" if x.balance > x.credit_limit else "warning",
            f"{x.name} is {'over' if x.balance > x.credit_limit else 'near'} their credit limit",
            f"{x.name} owes {money(x.balance)} against a limit of {money(x.credit_limit)} ({pct}%).",
            "retailer", x.retailer_id, x.last_entry_at, f"balance >= {rules.credit_pct}% of credit limit",
            balance=money(x.balance), credit_limit=money(x.credit_limit), utilization_pct=pct))
    return out


def _high_demand(session, d, now, rules: Rules) -> list[dict]:
    recent = queries.demand(d, now - timedelta(days=7), now).subquery()
    base = queries.demand(d, now - timedelta(days=35), now - timedelta(days=7)).subquery()
    weekly = func.coalesce(base.c.quantity, 0) / 4
    rows = session.execute(
        select(recent.c.product_id, Product.name, Product.unit, recent.c.quantity, recent.c.order_count,
               recent.c.last_ordered_at, weekly.label("weekly"))
        .join(Product, Product.id == recent.c.product_id)
        .outerjoin(base, base.c.product_id == recent.c.product_id)
        .where(recent.c.order_count >= rules.demand_min_orders, recent.c.quantity >= weekly * rules.demand_ratio)
    ).all()
    return [_insight(
        "HIGH_DEMAND", "info", f"Demand for {x.name} is up",
        f"{quantity(x.quantity)} {x.unit} of {x.name} ordered in the last 7 days on {x.order_count} orders, "
        f"against a weekly average of {quantity(x.weekly)} over the 4 weeks before.",
        "product", x.product_id, x.last_ordered_at,
        f"7-day quantity >= {rules.demand_ratio}x previous 4-week weekly average, on >= {rules.demand_min_orders} "
        f"orders", quantity_7d=quantity(x.quantity), weekly_average=quantity(x.weekly),
        order_count=x.order_count) for x in rows]


def _attention(session, d, now, rules: Rules) -> list[dict]:
    conversations = session.execute(
        select(Conversation.id, Conversation.updated_at, Retailer.name)
        .join(Retailer, Retailer.id == Conversation.retailer_id)
        .where(Conversation.distributor_id == d, Conversation.status == ConversationStatus.NEEDS_HUMAN)).all()
    orders = session.execute(
        select(Order.id, Order.order_number, Order.updated_at, Retailer.name)
        .join(Retailer, Retailer.id == Order.retailer_id)
        .where(Order.distributor_id == d, Order.status == S.NEEDS_CLARIFICATION,
               Order.updated_at < now - timedelta(hours=rules.clarification_hours))).all()
    return [
        *[_insight("CONVERSATION_NEEDS_PERSON", "warning", f"{x.name} is waiting for a person",
                   f"The WhatsApp conversation with {x.name} was handed to staff and nobody has taken it.",
                   "conversation", x.id, x.updated_at, "conversation status NEEDS_HUMAN") for x in conversations],
        *[_insight("ORDER_NEEDS_CLARIFICATION", "warning", f"Order {x.order_number} needs clarification",
                   f"Order {x.order_number} from {x.name} has been waiting for clarification for more than "
                   f"{rules.clarification_hours} hours.", "order", x.id, x.updated_at,
                   f"order NEEDS_CLARIFICATION > {rules.clarification_hours} hours") for x in orders],
    ]


def insights(session: Session, distributor_id: UUID, *, now: datetime, include_credit: bool, rules: Rules,
             types: list[str] | None, skip: int, limit: int) -> dict[str, Any]:
    wanted = set(types or INSIGHT_TYPES)
    found: list[dict] = []
    builders = {
        "FREQUENT_STOCK_OUT": lambda: _stock_outs(session, distributor_id, now, rules),
        "DECLINING_RETAILER": lambda: _declining(session, distributor_id, now, rules),
        "STALE_APPROVAL": lambda: _stale_approvals(session, distributor_id, now, rules),
        "HIGH_CREDIT_EXPOSURE": lambda: _credit_exposure(session, distributor_id, rules) if include_credit else [],
        "HIGH_DEMAND": lambda: _high_demand(session, distributor_id, now, rules),
    }
    for name, build in builders.items():
        if name in wanted:
            found += build()
    if wanted & {"CONVERSATION_NEEDS_PERSON", "ORDER_NEEDS_CLARIFICATION"}:
        found += [i for i in _attention(session, distributor_id, now, rules) if i["type"] in wanted]
    found.sort(key=lambda i: (SEVERITY_ORDER[i["severity"]], -i["created_at"].timestamp(), i["id"]))
    counts = {s: sum(1 for i in found if i["severity"] == s) for s in SEVERITY_ORDER}
    return {"generated_at": now, "total": len(found), "by_severity": counts, "skip": skip, "limit": limit,
            "credit_insights_included": include_credit, "items": found[skip:skip + limit]}
