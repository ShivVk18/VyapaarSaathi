from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from src.core.database import get_session
from src.models.distributor import Distributor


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