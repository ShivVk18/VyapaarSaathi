from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session, select

from src.core.database import get_session
from src.core.permissions import P
from src.core.security import get_current_distributor, require_permissions
from src.models.distributor import Distributor
from src.models.stock_movement import MovementType, StockMovement
from src.schemas.stock_movement import StockMovementRead
from src.services.exceptions import NotFoundError


# Read-only by design: movements are written only by inventory and order
# operations, and the database rejects UPDATE/DELETE on this table.
router = APIRouter(
    prefix="/stock-movements",
    tags=["Stock Movements"],
)


@router.get("/", response_model=list[StockMovementRead], dependencies=[Depends(require_permissions(P.INVENTORY_READ))])
def list_stock_movements(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    product_id: UUID | None = Query(default=None),
    movement_type: MovementType | None = Query(default=None),
    order_id: UUID | None = Query(default=None),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    statement = select(StockMovement).where(
        StockMovement.distributor_id == distributor.id
    )

    if product_id is not None:
        statement = statement.where(StockMovement.product_id == product_id)
    if movement_type is not None:
        statement = statement.where(StockMovement.movement_type == movement_type)
    if order_id is not None:
        statement = statement.where(StockMovement.order_id == order_id)

    statement = (
        statement.order_by(StockMovement.created_at, StockMovement.id)
        .offset(skip)
        .limit(limit)
    )
    return session.exec(statement).all()


@router.get("/{movement_id}", response_model=StockMovementRead, dependencies=[Depends(require_permissions(P.INVENTORY_READ))])
def get_stock_movement(
    movement_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    movement = session.exec(
        select(StockMovement).where(
            StockMovement.id == movement_id,
            StockMovement.distributor_id == distributor.id,
        )
    ).first()
    if not movement:
        raise NotFoundError("STOCK_MOVEMENT_NOT_FOUND", "Stock movement not found")
    return movement
