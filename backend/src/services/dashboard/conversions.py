"""
GET /dashboard/conversions: inquiry -> quotation -> order.

A quotation replaced by a revised one (EXPIRED, reason SUPERSEDED) is left
out everywhere: the retailer was asked once. Rates are cohort rates: of the
quotations created in the range, how many were accepted or converted so far.
Values are quoted totals; booked sales are on /dashboard/sales.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlmodel import Session

from src.models.quotation import (
    FollowUpStatus,
    InquiryStatus,
    QuotationFollowUp,
    QuotationStatus as Q,
    SalesInquiry,
    SalesQuotation,
)
from src.services.dashboard.common import DateRange, GroupBy, bucket, money, period_starts
from src.services.quotation_service import SUPERSEDED


def _pct(part: int, whole: int) -> Decimal | None:
    return (Decimal(part) * 100 / whole).quantize(Decimal("0.1")) if whole else None


def conversions(session: Session, distributor_id: UUID, r: DateRange, *, group_by: GroupBy, now: datetime) -> dict[str, Any]:
    counted = and_(
        SalesQuotation.distributor_id == distributor_id, SalesQuotation.created_at >= r.start_at,
        SalesQuotation.created_at < r.end_before,
        or_(SalesQuotation.status_reason.is_(None), SalesQuotation.status_reason != SUPERSEDED))
    by_status = {row.status: row for row in session.execute(
        select(SalesQuotation.status, func.count().label("n"), func.sum(SalesQuotation.total_amount).label("value"))
        .where(counted).group_by(SalesQuotation.status))}

    def count(*values: Q) -> int:
        return sum(by_status[s].n for s in values if s in by_status)

    def value(*values: Q) -> Decimal:
        return money(sum((by_status[s].value for s in values if s in by_status), Decimal(0)))

    total, converted = count(*Q), count(Q.CONVERTED)
    accepted_at_all = session.execute(select(func.count()).where(counted, SalesQuotation.accepted_at.is_not(None))).scalar_one()
    hours = session.execute(select(
        func.avg(func.extract("epoch", SalesQuotation.accepted_at - SalesQuotation.created_at) / 3600)
    ).where(counted)).scalar_one()

    inquiries = dict(session.execute(
        select(SalesInquiry.status, func.count()).where(
            SalesInquiry.distributor_id == distributor_id, SalesInquiry.created_at >= r.start_at,
            SalesInquiry.created_at < r.end_before).group_by(SalesInquiry.status)).all())

    followed = session.execute(
        select(func.count(), func.count().filter(SalesQuotation.accepted_at > QuotationFollowUp.sent_at))
        .select_from(QuotationFollowUp).join(SalesQuotation, SalesQuotation.id == QuotationFollowUp.quotation_id)
        .where(counted, QuotationFollowUp.status == FollowUpStatus.SENT)).one()

    period = bucket(SalesQuotation.created_at, group_by, r.tz).label("period")
    rows = {row.period: row for row in session.execute(
        select(period, func.count().label("n"),
               func.count().filter(SalesQuotation.status == Q.CONVERTED).label("converted"),
               func.coalesce(func.sum(SalesQuotation.total_amount), 0).label("quoted"),
               func.coalesce(func.sum(SalesQuotation.total_amount).filter(SalesQuotation.status == Q.CONVERTED), 0)
               .label("converted_value"))
        .where(counted).group_by(period))}

    # Current state, whatever the range.
    open_now = session.execute(
        select(func.count(), func.coalesce(func.sum(SalesQuotation.total_amount), 0)).where(
            SalesQuotation.distributor_id == distributor_id, SalesQuotation.status == Q.SENT,
            SalesQuotation.valid_until > now)).one()
    stuck = session.execute(select(func.count()).select_from(SalesQuotation).where(
        SalesQuotation.distributor_id == distributor_id, SalesQuotation.status.in_((Q.DRAFT, Q.ACCEPTED)),
        SalesQuotation.status_reason.is_not(None), SalesQuotation.valid_until > now)).scalar_one()
    pending_followups = session.execute(select(func.count()).select_from(QuotationFollowUp).where(
        QuotationFollowUp.distributor_id == distributor_id,
        QuotationFollowUp.status == FollowUpStatus.SCHEDULED)).scalar_one()

    return {
        "start_date": r.start, "end_date": r.end, "timezone": r.tz.key, "currency": "INR", "group_by": group_by,
        "inquiries": sum(inquiries.values()),
        "inquiries_by_status": {s.value: inquiries.get(s, 0) for s in InquiryStatus},
        "quotations": total,
        "quotations_by_status": {s.value: count(s) for s in Q},
        "quoted_value": value(*Q), "converted_value": value(Q.CONVERTED),
        "acceptance_rate_pct": _pct(accepted_at_all, total), "conversion_rate_pct": _pct(converted, total),
        "average_hours_to_accept": None if hours is None else Decimal(hours).quantize(Decimal("0.1")),
        "followups_sent": followed[0], "accepted_after_followup": followed[1],
        "awaiting_reply": {"count": open_now[0], "value": money(open_now[1])},
        "pending_followups": pending_followups, "needing_attention": stuck,
        "trend": [{"period_start": start, "quotations": rows[start].n if start in rows else 0,
                   "converted": rows[start].converted if start in rows else 0,
                   "quoted_value": money(rows[start].quoted if start in rows else 0),
                   "converted_value": money(rows[start].converted_value if start in rows else 0)}
                  for start in period_starts(r, group_by)],
        "generated_at": now,
    }
