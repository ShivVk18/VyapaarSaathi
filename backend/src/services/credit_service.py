"""
Retailer credit ledger.

Accounting policy (development default; confirm with the business):
- Outstanding balance = sum(CREDIT) - sum(PAYMENT) + sum(ADJUSTMENT).
  Positive means the retailer owes the distributor.
- Confirming an order posts a CREDIT for its total (the retailer now owes it).
- Cancelling a confirmed order posts a negative ADJUSTMENT that reverses it.
- Ledger rows are never edited or deleted; corrections are new rows.
- An order may be confirmed only if balance + order total <= credit_limit.
  A credit_limit of 0 therefore means "no credit": such orders need approval.
"""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import case, func
from sqlmodel import Session, select

from src.models.credit_ledger import CreditLedger, TransactionType
from src.models.order import Order
from src.models.retailer import Retailer
from src.services.exceptions import InvalidInputError, NotFoundError


def lock_retailer(session: Session, distributor_id: UUID, retailer_id: UUID) -> Retailer:
    """
    Lock the retailer row (SELECT ... FOR UPDATE). Holding this lock while
    checking the balance and posting entries serialises credit decisions per
    retailer, so two concurrent orders cannot both use the same headroom.
    """
    statement = (
        select(Retailer)
        .where(
            Retailer.id == retailer_id,
            Retailer.distributor_id == distributor_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    retailer = session.exec(statement).first()
    if not retailer:
        raise NotFoundError("RETAILER_NOT_FOUND", "Retailer not found")
    return retailer


def signed_amount():
    """
    A ledger row's effect on what the retailer owes: PAYMENT reduces it,
    CREDIT increases it, ADJUSTMENT is already signed. Every balance (here
    and in dashboards) is SUM(signed_amount()).
    """
    return case(
        (CreditLedger.transaction_type == TransactionType.PAYMENT, -CreditLedger.amount),
        else_=CreditLedger.amount,
    )


def get_outstanding_balance(
    session: Session,
    distributor_id: UUID,
    retailer_id: UUID,
    as_of: datetime | None = None,
) -> Decimal:
    statement = select(func.coalesce(func.sum(signed_amount()), 0)).where(
        CreditLedger.distributor_id == distributor_id,
        CreditLedger.retailer_id == retailer_id,
    )
    if as_of is not None:
        statement = statement.where(CreditLedger.created_at <= as_of)

    return Decimal(session.exec(statement).one()).quantize(Decimal("0.01"))


def record_entry(
    session: Session,
    *,
    distributor_id: UUID,
    retailer_id: UUID,
    transaction_type: TransactionType,
    amount: Decimal,
    description: str,
    order_id: UUID | None = None,
) -> CreditLedger:
    """Append a ledger row. The caller commits (and should hold the retailer lock)."""
    entry = CreditLedger(
        distributor_id=distributor_id,
        retailer_id=retailer_id,
        order_id=order_id,
        transaction_type=transaction_type,
        amount=amount,
        description=description,
    )
    session.add(entry)
    return entry


def create_manual_entry(
    session: Session,
    *,
    distributor_id: UUID,
    retailer_id: UUID,
    transaction_type: TransactionType,
    amount: Decimal,
    description: str,
    order_id: UUID | None = None,
) -> CreditLedger:
    """
    A ledger entry entered by staff (payment received, opening balance,
    correction). Validates tenant ownership; the caller commits.
    """
    try:
        retailer = lock_retailer(session, distributor_id, retailer_id)
    except NotFoundError as exc:
        # A reference in the request body, not the resource being addressed.
        raise InvalidInputError(exc.code, exc.message) from exc

    if order_id is not None:
        order = session.exec(
            select(Order).where(
                Order.id == order_id,
                Order.distributor_id == distributor_id,
            )
        ).first()
        if not order:
            raise InvalidInputError("ORDER_NOT_FOUND", "Order not found")
        if order.retailer_id != retailer.id:
            raise InvalidInputError(
                "ORDER_RETAILER_MISMATCH", "Order belongs to a different retailer"
            )

    return record_entry(
        session,
        distributor_id=distributor_id,
        retailer_id=retailer.id,
        transaction_type=transaction_type,
        amount=amount,
        description=description,
        order_id=order_id,
    )
