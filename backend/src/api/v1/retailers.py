from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.core.database import get_session
from src.core.security import get_current_distributor
from src.models.base import utc_now
from src.models.distributor import Distributor
from src.models.retailer import Retailer
from src.schemas.retailer import RetailerCreate, RetailerRead, RetailerUpdate


router = APIRouter(
    prefix="/retailers",
    tags=["Retailers"],
)

DUPLICATE_PHONE_CONSTRAINT = "uq_retailer_distributor_phone"


def _commit_or_409(session: Session) -> None:
    """Commit; turn a duplicate-phone violation into 409, re-raise anything else."""
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        if DUPLICATE_PHONE_CONSTRAINT in str(exc.orig):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A retailer with this phone number already exists",
            ) from exc
        raise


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
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    retailer = Retailer(
        **retailer_in.model_dump(),
        distributor_id=distributor.id,
    )

    session.add(retailer)
    _commit_or_409(session)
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
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    retailer = _get_scoped_retailer(session, distributor.id, retailer_id)

    updates = retailer_in.model_dump(exclude_unset=True)
    if not updates:
        return retailer

    retailer.sqlmodel_update(updates)
    retailer.updated_at = utc_now()

    session.add(retailer)
    _commit_or_409(session)
    session.refresh(retailer)

    return retailer


@router.delete("/{retailer_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_retailer(
    retailer_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """Soft delete: marks the retailer inactive; the row is kept."""
    retailer = _get_scoped_retailer(session, distributor.id, retailer_id)

    if retailer.is_active:
        retailer.is_active = False
        retailer.updated_at = utc_now()
        session.add(retailer)
        session.commit()

    return Response(status_code=status.HTTP_204_NO_CONTENT)
