"""
Shared definitions for dashboard analytics: which order statuses count for
which metric, date ranges in the distributor's timezone, money rounding.

Metric definitions (the one place they are decided)
---------------------------------------------------
Booked order / booked sales
    Orders in CONFIRMED, PROCESSING, DISPATCHED or DELIVERED: stock is
    reserved and the receivable is posted. Value = orders.total_amount
    (= the sum of its item subtotals). Dated by when the order was placed
    (orders.created_at), in the distributor's timezone. RECEIVED,
    NEEDS_CLARIFICATION and PENDING_APPROVAL orders are not sales yet;
    CANCELLED and REJECTED orders never are.
Delivered sales
    Orders in DELIVERED, dated by delivery. DELIVERED is terminal and
    set_status() stamps updated_at, so updated_at is the delivery time.
Placed orders (volume)
    Every order except CANCELLED and REJECTED (an AI draft whose
    confirmation failed leaves a CANCELLED order behind; it is not volume).
Outstanding credit
    From credit_ledger only: SUM(signed_amount()) per retailer
    (credit_service). "Outstanding" sums positive balances; a negative
    balance is an advance and is reported separately.

Dates: start_date and end_date are calendar dates in the distributor's
timezone (notification settings; default Asia/Kolkata), both inclusive.
Weeks start on Monday (PostgreSQL date_trunc).
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from sqlalchemy import Date, cast, func, text
from sqlmodel import Session

from src.core.config import settings
from src.models.order import OrderStatus as S
from src.services import notification_service
from src.services.exceptions import InvalidInputError


BOOKED = (S.CONFIRMED, S.PROCESSING, S.DISPATCHED, S.DELIVERED)
PENDING_CONFIRMATION = (S.RECEIVED, S.NEEDS_CLARIFICATION)
AWAITING_APPROVAL = (S.PENDING_APPROVAL,)
IN_PROGRESS = (S.CONFIRMED, S.PROCESSING, S.DISPATCHED)
CLOSED_UNSOLD = (S.CANCELLED, S.REJECTED)
PLACED = tuple(s for s in S if s not in CLOSED_UNSOLD)
OPEN = (S.RECEIVED, S.NEEDS_CLARIFICATION, S.PENDING_APPROVAL, S.CONFIRMED, S.PROCESSING, S.DISPATCHED)

GroupBy = Literal["day", "week", "month"]
MAX_RANGE_DAYS = 731
MAX_DAILY_RANGE_DAYS = 366
DEFAULT_RANGE_DAYS = 30

MONEY = Decimal("0.01")
ZERO = Decimal("0.00")


def money(value) -> Decimal:
    return Decimal(value or 0).quantize(MONEY, rounding=ROUND_HALF_UP)


def quantity(value) -> Decimal:
    return Decimal(value or 0).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


def average(total: Decimal, count: int) -> Decimal:
    return money(Decimal(total) / count) if count else ZERO


def pct_change(current: Decimal | int, previous: Decimal | int) -> Decimal | None:
    """Percent change, one decimal place; None when there is no previous value to compare."""
    if not previous:
        return None
    return (Decimal(current - previous) * 100 / Decimal(previous)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


# --- time ----------------------------------------------------------------------------

def tenant_zone(session: Session, distributor_id) -> ZoneInfo:
    return ZoneInfo(notification_service.get_settings(session, distributor_id).timezone)


def local_midnight(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=tz)


@dataclass(frozen=True)
class DateRange:
    start: date        # inclusive, local
    end: date          # inclusive, local
    tz: ZoneInfo

    @property
    def start_at(self) -> datetime:
        return local_midnight(self.start, self.tz)

    @property
    def end_before(self) -> datetime:
        """Exclusive upper bound: local midnight after `end`."""
        return local_midnight(self.end + timedelta(days=1), self.tz)

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def previous(self) -> "DateRange":
        """The period of equal length immediately before this one."""
        return DateRange(self.start - timedelta(days=self.days), self.start - timedelta(days=1), self.tz)


def resolve_range(start_date: date | None, end_date: date | None, tz: ZoneInfo, *, now: datetime,
                  group_by: GroupBy | None = None) -> DateRange:
    today = now.astimezone(tz).date()
    end = end_date or today
    start = start_date or end - timedelta(days=DEFAULT_RANGE_DAYS - 1)
    if start > end:
        raise InvalidInputError("INVALID_DATE_RANGE", "start_date must be on or before end_date",
                                start_date=start.isoformat(), end_date=end.isoformat())
    span = (end - start).days + 1
    if span > MAX_RANGE_DAYS:
        raise InvalidInputError("DATE_RANGE_TOO_LONG", f"At most {MAX_RANGE_DAYS} days per request")
    if group_by == "day" and span > MAX_DAILY_RANGE_DAYS:
        raise InvalidInputError("DATE_RANGE_TOO_LONG",
                                f"group_by=day allows at most {MAX_DAILY_RANGE_DAYS} days; use week or month")
    return DateRange(start, end, tz)


def bucket(column, unit: GroupBy, tz: ZoneInfo):
    """SQL: the local calendar period (as its first date) that a timestamp falls in."""
    return cast(func.date_trunc(unit, func.timezone(tz.key, column)), Date)


def period_starts(r: DateRange, unit: GroupBy) -> list[date]:
    """Every period start the series must contain (for zero-filling), matching date_trunc."""
    if unit == "day":
        first = r.start
    elif unit == "week":
        first = r.start - timedelta(days=r.start.weekday())
    else:
        first = r.start.replace(day=1)
    out, current = [], first
    while current <= r.end:
        out.append(current)
        if unit == "day":
            current += timedelta(days=1)
        elif unit == "week":
            current += timedelta(days=7)
        else:
            current = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
    return out


def limit_statement_time(session: Session) -> None:
    """Bound every analytics statement in this transaction (reads only; no row locks are taken)."""
    session.execute(text(f"SET LOCAL statement_timeout = {int(settings.DASHBOARD_STATEMENT_TIMEOUT_MS)}"))


def statuses(values) -> list[str]:
    return [s.value for s in values]
