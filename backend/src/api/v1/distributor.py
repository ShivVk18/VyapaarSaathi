from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from src.core.database import get_session
from src.models.audit_log import ActorType
from src.models.distributor import Distributor
from src.services.audit_service import record_audit_event, snapshot


router = APIRouter(
    prefix="/distributors",
    tags=["Distributors"],
)


@router.post("/", response_model=Distributor, status_code=201)
def create_distributor(
    distributor: Distributor,
    session: Session = Depends(get_session),
):
    session.add(distributor)
    # The audit row references the new distributor: insert that first (the
    # ORM does not order inserts by foreign keys alone).
    session.flush()
    # Creation is unauthenticated today, so it is attributed to SYSTEM.
    record_audit_event(
        session, distributor.id, ActorType.SYSTEM, "distributor.created", "distributor",
        distributor.id,
        new_values=snapshot(distributor, ("name", "business_name", "phone", "email", "is_active")),
    )
    session.commit()
    session.refresh(distributor)

    return distributor


@router.get("/", response_model=list[Distributor])
def get_distributors(
    session: Session = Depends(get_session),
):
    statement = select(Distributor)

    return session.exec(statement).all()


@router.get("/{distributor_id}", response_model=Distributor)
def get_distributor(
    distributor_id: str,
    session: Session = Depends(get_session),
):
    statement = select(Distributor).where(
        Distributor.id == distributor_id
    )

    distributor = session.exec(statement).first()

    if not distributor:
        raise HTTPException(
            status_code=404,
            detail="Distributor not found",
        )

    return distributor