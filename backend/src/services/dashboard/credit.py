"""
GET /dashboard/credit: exposure from the credit ledger (the only source of
balances; order statuses are never used for money owed).

Overdue amounts need due dates, which the ledger does not have. When the
distributor has set payment terms (notification settings), each charge is
due `payment_terms_days` after it was posted and payments settle the oldest
charges first (FIFO). Under FIFO the unpaid balance is made of the most
recent charges, so overdue = max(0, balance - CREDIT charges posted within
the terms window). Without payment terms no overdue figure is given.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlmodel import Session

from src.models.credit_ledger import CreditLedger, TransactionType as TT
from src.models.retailer import Retailer
from src.services import notification_service
from src.services.credit_service import signed_amount
from src.services.dashboard import queries
from src.services.dashboard.common import DateRange, GroupBy, bucket, money, period_starts


def _utilization(balance: Decimal, limit: Decimal) -> Decimal | None:
    if limit <= 0:
        return None
    return (Decimal(balance) * 100 / Decimal(limit)).quantize(Decimal("0.1"))


def _row(row) -> dict[str, Any]:
    return {"retailer_id": row.retailer_id, "name": row.name, "is_active": row.is_active,
            "balance": money(row.balance), "credit_limit": money(row.credit_limit),
            "utilization_pct": _utilization(row.balance, row.credit_limit), "last_payment_at": row.last_payment_at}


def credit(session: Session, distributor_id: UUID, r: DateRange, *, group_by: GroupBy, now: datetime, top: int,
           approaching_pct: int, skip: int, limit: int) -> dict[str, Any]:
    b = queries.retailer_balances(distributor_id).subquery()
    exposure = (
        select(b.c.retailer_id, Retailer.name, Retailer.is_active, Retailer.credit_limit, b.c.balance,
               b.c.last_payment_at)
        .join(Retailer, and_(Retailer.id == b.c.retailer_id, Retailer.distributor_id == distributor_id))
    )
    e = exposure.subquery()
    totals = session.execute(select(
        func.coalesce(func.sum(func.greatest(e.c.balance, 0)), 0),
        func.coalesce(-func.sum(func.least(e.c.balance, 0)), 0),
        func.coalesce(func.sum(e.c.balance), 0),
        func.count().filter(e.c.balance > 0),
    )).one()

    over = and_(b.c.balance > 0, b.c.balance > Retailer.credit_limit)
    near = and_(Retailer.credit_limit > 0, b.c.balance <= Retailer.credit_limit,
                b.c.balance * 100 >= Retailer.credit_limit * approaching_pct)

    def listed(condition, order):
        count = session.execute(select(func.count()).select_from(exposure.where(condition).subquery())).scalar_one()
        rows = session.execute(exposure.where(condition).order_by(*order).limit(top)).all()
        return {"count": count, "retailers": [_row(x) for x in rows]}

    excess = b.c.balance - Retailer.credit_limit
    exceeding = listed(over, (excess.desc(), Retailer.name))
    approaching = listed(near, ((b.c.balance / Retailer.credit_limit).desc(), Retailer.name))

    page_q = exposure.where(b.c.balance != 0)
    page_total = session.execute(select(func.count()).select_from(page_q.subquery())).scalar_one()
    page = session.execute(page_q.order_by(b.c.balance.desc(), Retailer.name, b.c.retailer_id)
                           .offset(skip).limit(limit)).all()

    return {
        "as_of": now, "start_date": r.start, "end_date": r.end, "timezone": r.tz.key, "currency": "INR",
        "group_by": group_by,
        "total_outstanding": money(totals[0]),
        "total_advances": money(totals[1]),
        "net_balance": money(totals[2]),
        "retailers_with_balance": totals[3],
        "exceeding_limit": exceeding,
        "approaching_limit": {"threshold_pct": approaching_pct, **approaching},
        "overdue": _overdue(session, distributor_id, b, now=now, top=top),
        "exposure": {"total": page_total, "skip": skip, "limit": limit, "items": [_row(x) for x in page]},
        "trend": _trend(session, distributor_id, r, group_by),
        "generated_at": now,
    }


def _overdue(session: Session, distributor_id: UUID, balances, *, now: datetime, top: int) -> dict[str, Any]:
    terms = notification_service.get_settings(session, distributor_id).payment_terms_days
    if terms is None:
        return {"available": False, "reason": "No payment terms are set, so the ledger has no due dates "
                                              "(PUT /api/v1/notification-settings payment_terms_days).",
                "payment_terms_days": None, "total": None, "count": None, "retailers": []}
    recent = (
        select(CreditLedger.retailer_id, func.sum(CreditLedger.amount).label("recent"))
        .where(CreditLedger.distributor_id == distributor_id, CreditLedger.transaction_type == TT.CREDIT,
               CreditLedger.created_at >= now - timedelta(days=terms))
        .group_by(CreditLedger.retailer_id).subquery()
    )
    overdue = func.greatest(balances.c.balance - func.coalesce(recent.c.recent, 0), 0)
    q = (select(balances.c.retailer_id, Retailer.name, balances.c.balance, overdue.label("overdue"))
         .join(Retailer, Retailer.id == balances.c.retailer_id)
         .outerjoin(recent, recent.c.retailer_id == balances.c.retailer_id)
         .where(overdue > 0))
    sq = q.subquery()
    total, count = session.execute(select(func.coalesce(func.sum(sq.c.overdue), 0), func.count())).one()
    rows = session.execute(q.order_by(overdue.desc(), Retailer.name).limit(top)).all()
    return {"available": True, "reason": None, "payment_terms_days": terms, "total": money(total), "count": count,
            "retailers": [{"retailer_id": x.retailer_id, "name": x.name, "balance": money(x.balance),
                           "overdue": money(x.overdue)} for x in rows]}


def _trend(session: Session, distributor_id: UUID, r: DateRange, group_by: GroupBy) -> list[dict[str, Any]]:
    """Net ledger balance (all retailers) at the end of each period, with that period's movements."""
    opening = session.execute(select(func.coalesce(func.sum(signed_amount()), 0)).where(
        CreditLedger.distributor_id == distributor_id, CreditLedger.created_at < r.start_at)).scalar_one()
    period = bucket(CreditLedger.created_at, group_by, r.tz).label("period")
    t = CreditLedger.transaction_type
    rows = {row.period: row for row in session.execute(
        select(period,
               func.coalesce(func.sum(CreditLedger.amount).filter(t == TT.CREDIT), 0).label("credit"),
               func.coalesce(func.sum(CreditLedger.amount).filter(t == TT.PAYMENT), 0).label("payments"),
               func.coalesce(func.sum(CreditLedger.amount).filter(t == TT.ADJUSTMENT), 0).label("adjustments"))
        .where(CreditLedger.distributor_id == distributor_id, CreditLedger.created_at >= r.start_at,
               CreditLedger.created_at < r.end_before)
        .group_by(period))}
    balance, out = Decimal(opening), []
    for start in period_starts(r, group_by):
        row = rows.get(start)
        credit_, payments, adjustments = (row.credit, row.payments, row.adjustments) if row else (0, 0, 0)
        balance += credit_ - payments + adjustments
        out.append({"period_start": start, "credit": money(credit_), "payments": money(payments),
                    "adjustments": money(adjustments), "closing_balance": money(balance)})
    return out
