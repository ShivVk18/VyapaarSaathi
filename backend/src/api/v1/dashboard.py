"""
Dashboard analytics, read-only, for the caller's distributor only (taken
from the access token; no route accepts a distributor id).

  dashboard:read (OWNER, STAFF)     overview, sales, orders, retailers, inventory, insights,
                                    conversions
  + credit:read (OWNER)             credit; credit figures inside the other responses

Dates are calendar dates in the distributor's timezone, both inclusive;
default: the last 30 days. Metric definitions: src/services/dashboard/common.py.
"""

from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session

from src.core.database import get_session
from src.core.permissions import P, has_permission
from src.core.security import require_permissions
from src.models.base import utc_now
from src.models.user import User
from src.schemas import dashboard as schemas
from src.services.dashboard import conversions, credit, insights, inventory, orders, overview, retailers, sales
from src.services.dashboard.common import limit_statement_time, resolve_range, tenant_zone
from src.services.exceptions import InvalidInputError


router = APIRouter(prefix="/dashboard", tags=["Dashboard"])

GroupByParam = Literal["day", "week", "month"]
reader = require_permissions(P.DASHBOARD_READ)


def _context(session: Session, user: User, start_date: date | None, end_date: date | None,
             group_by: str | None = None):
    limit_statement_time(session)
    now = utc_now()
    tz = tenant_zone(session, user.distributor_id)
    return now, resolve_range(start_date, end_date, tz, now=now, group_by=group_by)


START = Query(default=None, description="First day (distributor timezone), inclusive. Default: end_date - 29 days.")
END = Query(default=None, description="Last day (distributor timezone), inclusive. Default: today.")
TOP = Query(default=10, ge=1, le=50, description="Size of top-N lists")


@router.get("/overview", response_model=schemas.Overview)
def get_overview(
    stale_hours: int = Query(default=24, ge=1, le=720,
                             description="RECEIVED orders unchanged for longer need attention"),
    user: User = Depends(reader),
    session: Session = Depends(get_session),
):
    limit_statement_time(session)
    return overview.overview(session, user.distributor_id, now=utc_now(), stale_hours=stale_hours,
                             include_credit=has_permission(user, P.CREDIT_READ))


@router.get("/sales", response_model=schemas.Sales)
def get_sales(
    start_date: date | None = START,
    end_date: date | None = END,
    group_by: GroupByParam = Query(default="day"),
    basis: Literal["booked", "delivered"] = Query(
        default="booked", description="booked: confirmed-or-later orders by order date; delivered: by delivery date"),
    retailer_id: UUID | None = Query(default=None),
    product_id: UUID | None = Query(default=None),
    category_id: UUID | None = Query(default=None),
    user: User = Depends(reader),
    session: Session = Depends(get_session),
):
    now, r = _context(session, user, start_date, end_date, group_by)
    return sales.sales(session, user.distributor_id, r, group_by=group_by, basis=basis, now=now,
                       f=sales.SalesFilter(retailer_id, product_id, category_id))


@router.get("/orders", response_model=schemas.Orders)
def get_orders(
    start_date: date | None = START,
    end_date: date | None = END,
    group_by: GroupByParam = Query(default="day"),
    top: int = TOP,
    stale_hours: int = Query(default=24, ge=1, le=720),
    user: User = Depends(reader),
    session: Session = Depends(get_session),
):
    now, r = _context(session, user, start_date, end_date, group_by)
    return orders.orders(session, user.distributor_id, r, group_by=group_by, now=now, top=top,
                         stale_hours=stale_hours)


@router.get("/retailers", response_model=schemas.Retailers)
def get_retailers(
    start_date: date | None = START,
    end_date: date | None = END,
    top: int = TOP,
    inactive_days: int = Query(default=30, ge=1, le=365, description="no order for this many days"),
    sort_by: Literal["sales", "orders", "name", "last_order", "outstanding"] = Query(default="sales"),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(reader),
    session: Session = Depends(get_session),
):
    now, r = _context(session, user, start_date, end_date)
    return retailers.retailers(session, user.distributor_id, r, now=now, top=top, inactive_days=inactive_days,
                               skip=skip, limit=limit, sort_by=sort_by,
                               include_credit=has_permission(user, P.CREDIT_READ))


@router.get("/inventory", response_model=schemas.InventoryAnalytics)
def get_inventory(
    start_date: date | None = START,
    end_date: date | None = END,
    top: int = TOP,
    slow_moving_days: int = Query(default=30, ge=7, le=365),
    user: User = Depends(reader),
    session: Session = Depends(get_session),
):
    now, r = _context(session, user, start_date, end_date)
    return inventory.inventory(session, user.distributor_id, r, now=now, top=top,
                               slow_moving_days=slow_moving_days)


@router.get("/credit", response_model=schemas.Credit)
def get_credit(
    start_date: date | None = START,
    end_date: date | None = END,
    group_by: GroupByParam = Query(default="week"),
    top: int = TOP,
    approaching_pct: int = Query(default=80, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(require_permissions(P.DASHBOARD_READ, P.CREDIT_READ)),
    session: Session = Depends(get_session),
):
    now, r = _context(session, user, start_date, end_date, group_by)
    return credit.credit(session, user.distributor_id, r, group_by=group_by, now=now, top=top,
                         approaching_pct=approaching_pct, skip=skip, limit=limit)


@router.get("/conversions", response_model=schemas.Conversions)
def get_conversions(
    start_date: date | None = START,
    end_date: date | None = END,
    group_by: GroupByParam = Query(default="day"),
    user: User = Depends(reader),
    session: Session = Depends(get_session),
):
    """Inquiry -> quotation -> order: counts, rates, follow-up results and what is waiting now."""
    now, r = _context(session, user, start_date, end_date, group_by)
    return conversions.conversions(session, user.distributor_id, r, group_by=group_by, now=now)


@router.get("/insights", response_model=schemas.Insights)
def get_insights(
    type_filter: list[str] | None = Query(default=None, alias="type"),
    window_days: int = Query(default=30, ge=7, le=180),
    approval_hours: int = Query(default=24, ge=1, le=720),
    clarification_hours: int = Query(default=24, ge=1, le=720),
    credit_pct: int = Query(default=80, ge=1, le=100),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(reader),
    session: Session = Depends(get_session),
):
    unknown = sorted(set(type_filter or ()) - set(insights.INSIGHT_TYPES))
    if unknown:
        raise InvalidInputError("UNKNOWN_INSIGHT_TYPE", f"Unknown insight type(s): {', '.join(unknown)}",
                                allowed=list(insights.INSIGHT_TYPES))
    limit_statement_time(session)
    rules = insights.Rules(window_days=window_days, approval_hours=approval_hours,
                           clarification_hours=clarification_hours, credit_pct=credit_pct)
    return insights.insights(session, user.distributor_id, now=utc_now(), rules=rules, types=type_filter,
                             include_credit=has_permission(user, P.CREDIT_READ), skip=skip, limit=limit)
