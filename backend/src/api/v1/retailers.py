from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlmodel import Session, select

from src.api.v1.errors import commit_or_409
from src.core.database import get_session
from src.core.request_context import Actor
from src.core.security import get_actor, get_current_distributor
from src.models.base import utc_now
from src.models.distributor import Distributor
from src.models.retailer import Retailer
from src.schemas.retailer import RetailerCreate, RetailerRead, RetailerUpdate
from src.services.audit_service import audit, changes, snapshot
from src.services.event_service import record_domain_event


router = APIRouter(
    prefix="/retailers",
    tags=["Retailers"],
)

AUDITED_FIELDS = ("name", "phone", "address", "credit_limit", "is_active")

DUPLICATE_PHONE = {
    "uq_retailer_distributor_phone": "A retailer with this phone number already exists",
}


def _get_scoped_retailer(
    session: Session,
    distributor_id: UUID,
    retailer_id: UUID,
) -> Retailer:
    """Fetch a retailer only if it belongs to the current distributor."""
    statement = select(Retailer).where(
        Retailer.id == retailer_id,
        Retailer.distributor_id == distributor_id,
    )
    retailer = session.exec(statement).first()

    if not retailer:
        # Same 404 for "missing" and "other tenant's" to avoid leaking existence.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Retailer not found",
        )

    return retailer


@router.post("/", response_model=RetailerRead, status_code=status.HTTP_201_CREATED)
def create_retailer(
    retailer_in: RetailerCreate,
    actor: Actor = Depends(get_actor),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    retailer = Retailer(
        **retailer_in.model_dump(),
        distributor_id=distributor.id,
    )

    session.add(retailer)
    values = snapshot(retailer, AUDITED_FIELDS)
    audit(session, actor, distributor.id, "retailer.created", "retailer", retailer.id,
          new_values=values)
    record_domain_event(session, distributor.id, "retailer.created", "retailer", retailer.id,
                        {"retailer_id": retailer.id, **values})
    commit_or_409(session, DUPLICATE_PHONE)
    session.refresh(retailer)

    return retailer


@router.get("/", response_model=list[RetailerRead])
def list_retailers(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    include_inactive: bool = Query(default=False),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    statement = select(Retailer).where(Retailer.distributor_id == distributor.id)

    if not include_inactive:
        statement = statement.where(Retailer.is_active == True)  # noqa: E712

    statement = (
        statement.order_by(Retailer.created_at, Retailer.id)
        .offset(skip)
        .limit(limit)
    )

    return session.exec(statement).all()


@router.get("/{retailer_id}", response_model=RetailerRead)
def get_retailer(
    retailer_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    return _get_scoped_retailer(session, distributor.id, retailer_id)


@router.patch("/{retailer_id}", response_model=RetailerRead)
def update_retailer(
    retailer_id: UUID,
    retailer_in: RetailerUpdate,
    actor: Actor = Depends(get_actor),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    retailer = _get_scoped_retailer(session, distributor.id, retailer_id)

    updates = retailer_in.model_dump(exclude_unset=True)
    if not updates:
        return retailer

    before = snapshot(retailer, AUDITED_FIELDS)
    retailer.sqlmodel_update(updates)
    retailer.updated_at = utc_now()

    session.add(retailer)
    old_values, new_values = changes(before, snapshot(retailer, AUDITED_FIELDS))
    if new_values:
        audit(session, actor, distributor.id, "retailer.updated", "retailer", retailer.id,
              old_values=old_values, new_values=new_values)
    commit_or_409(session, DUPLICATE_PHONE)
    session.refresh(retailer)

    return retailer


@router.delete("/{retailer_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_retailer(
    retailer_id: UUID,
    actor: Actor = Depends(get_actor),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """Soft delete: marks the retailer inactive; the row is kept."""
    retailer = _get_scoped_retailer(session, distributor.id, retailer_id)

    if retailer.is_active:
        retailer.is_active = False
        retailer.updated_at = utc_now()
        session.add(retailer)
        audit(session, actor, distributor.id, "retailer.deactivated", "retailer", retailer.id,
              old_values={"is_active": True}, new_values={"is_active": False})
        session.commit()

    return Response(status_code=status.HTTP_204_NO_CONTENT)
