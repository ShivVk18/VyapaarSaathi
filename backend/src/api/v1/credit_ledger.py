from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlmodel import Session, select

from src.core.database import atomic, get_session
from src.core.permissions import P
from src.core.security import get_current_distributor, require_permissions
from src.models.credit_ledger import CreditLedger, TransactionType
from src.models.distributor import Distributor
from src.models.retailer import Retailer
from src.schemas.credit_ledger import (
    CreditLedgerCreate,
    CreditLedgerRead,
    RetailerBalanceRead,
)
from src.services import credit_service
from src.services.exceptions import NotFoundError


# Entries are append-only: there is no update or delete. Correct a mistake
# with an ADJUSTMENT entry.
router = APIRouter(
    prefix="/credit-ledger",
    tags=["Credit Ledger"],
)


def _get_scoped_retailer(session: Session, distributor_id: UUID, retailer_id: UUID) -> Retailer:
    retailer = session.exec(
        select(Retailer).where(
            Retailer.id == retailer_id,
            Retailer.distributor_id == distributor_id,
        )
    ).first()
    if not retailer:
        raise NotFoundError("RETAILER_NOT_FOUND", "Retailer not found")
    return retailer


@router.post("/", response_model=CreditLedgerRead, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_permissions(P.CREDIT_WRITE))])
def create_ledger_entry(
    entry_in: CreditLedgerCreate,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """Record a payment, opening balance or correction."""
    with atomic(session):
        entry = credit_service.create_manual_entry(
            session,
            distributor_id=distributor.id,
            retailer_id=entry_in.retailer_id,
            transaction_type=entry_in.transaction_type,
            amount=entry_in.amount,
            description=entry_in.description,
            order_id=entry_in.order_id,
        )
    session.refresh(entry)
    return entry


@router.get("/retailer/{retailer_id}", response_model=list[CreditLedgerRead], dependencies=[Depends(require_permissions(P.CREDIT_READ))])
def list_retailer_ledger(
    retailer_id: UUID,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    transaction_type: TransactionType | None = Query(default=None),
    created_from: datetime | None = Query(default=None, description="Inclusive"),
    created_to: datetime | None = Query(default=None, description="Exclusive"),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    retailer = _get_scoped_retailer(session, distributor.id, retailer_id)

    statement = select(CreditLedger).where(
        CreditLedger.distributor_id == distributor.id,
        CreditLedger.retailer_id == retailer.id,
    )
    if transaction_type is not None:
        statement = statement.where(CreditLedger.transaction_type == transaction_type)
    if created_from is not None:
        statement = statement.where(CreditLedger.created_at >= created_from)
    if created_to is not None:
        statement = statement.where(CreditLedger.created_at < created_to)

    statement = (
        statement.order_by(CreditLedger.created_at, CreditLedger.id)
        .offset(skip)
        .limit(limit)
    )
    return session.exec(statement).all()


@router.get("/retailer/{retailer_id}/balance", response_model=RetailerBalanceRead, dependencies=[Depends(require_permissions(P.CREDIT_READ))])
def get_retailer_balance(
    retailer_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """Computed from ledger entries on every request; never stored."""
    retailer = _get_scoped_retailer(session, distributor.id, retailer_id)
    balance = credit_service.get_outstanding_balance(session, distributor.id, retailer.id)

    return RetailerBalanceRead(
        retailer_id=retailer.id,
        outstanding_balance=balance,
        credit_limit=retailer.credit_limit,
        available_credit=retailer.credit_limit - balance,
    )
