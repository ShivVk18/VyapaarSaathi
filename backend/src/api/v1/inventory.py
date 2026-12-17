from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlmodel import Session, select

from src.api.v1.errors import commit_or_409
from src.core.database import get_session
from src.core.request_context import Actor
from src.core.permissions import P
from src.core.security import get_actor, get_current_distributor, require_permissions
from src.models.distributor import Distributor
from src.models.inventory import Inventory
from src.models.product import Product
from src.schemas.inventory import (
    InventoryAdjust,
    InventoryCreate,
    InventoryRead,
    InventoryThresholdUpdate,
    InventoryUpdate,
)
from src.models.base import utc_now
from src.services.audit_service import audit
from src.models.stock_movement import MovementType
from src.services.inventory_service import InsufficientStockError, apply_stock_change


router = APIRouter(
    prefix="/inventory",
    tags=["Inventory"],
)

DUPLICATE_INVENTORY_DETAIL = "Inventory already exists for this product"
CREATE_CONFLICTS = {
    "uq_inventory_distributor_product": DUPLICATE_INVENTORY_DETAIL,
    "inventory_product_id_key": DUPLICATE_INVENTORY_DETAIL,
}
# Database-level backstop; the service checks this before writing.
STOCK_CONFLICTS = {
    "ck_inventory_available_nonnegative": "Insufficient stock",
}


def _get_scoped_inventory(
    session: Session,
    distributor_id: UUID,
    inventory_id: UUID,
    *,
    lock: bool = False,
) -> Inventory:
    """
    Fetch an inventory row only if it belongs to the current distributor.
    With lock=True the row is locked FOR UPDATE until commit, so concurrent
    stock changes are applied one after another.
    """
    statement = select(Inventory).where(
        Inventory.id == inventory_id,
        Inventory.distributor_id == distributor_id,
    )
    if lock:
        statement = statement.with_for_update().execution_options(
            populate_existing=True
        )

    inventory = session.exec(statement).first()

    if not inventory:
        # Same 404 for "missing" and "other tenant's" to avoid leaking existence.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Inventory not found",
        )

    return inventory


def _require_active_product(
    session: Session,
    distributor_id: UUID,
    product_id: UUID,
) -> None:
    """The product must belong to this distributor and be active."""
    statement = (
        select(Product)
        .where(
            Product.id == product_id,
            Product.distributor_id == distributor_id,
        )
        .with_for_update(read=True)
    )
    product = session.exec(statement).first()

    if not product:
        # Another tenant's product is reported exactly like a missing one.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Product not found",
        )

    if not product.is_active:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Product is inactive",
        )


@router.post("/", response_model=InventoryRead, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_permissions(P.INVENTORY_WRITE))])
def create_inventory(
    inventory_in: InventoryCreate,
    actor: Actor = Depends(get_actor),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    _require_active_product(session, distributor.id, inventory_in.product_id)

    inventory = Inventory(
        distributor_id=distributor.id,
        product_id=inventory_in.product_id,
    )
    session.add(inventory)

    # Opening stock goes through the ledger like any other change.
    if inventory_in.available_quantity > 0:
        apply_stock_change(
            session,
            inventory,
            inventory_in.available_quantity,
            "Initial stock",
            MovementType.STOCK_IN,
            actor=actor,
        )

    commit_or_409(session, CREATE_CONFLICTS)
    session.refresh(inventory)

    return inventory


@router.get("/", response_model=list[InventoryRead], dependencies=[Depends(require_permissions(P.INVENTORY_READ))])
def list_inventory(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    statement = (
        select(Inventory)
        .where(Inventory.distributor_id == distributor.id)
        .order_by(Inventory.created_at, Inventory.id)
        .offset(skip)
        .limit(limit)
    )

    return session.exec(statement).all()


@router.get("/product/{product_id}", response_model=InventoryRead, dependencies=[Depends(require_permissions(P.INVENTORY_READ))])
def get_inventory_for_product(
    product_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    statement = select(Inventory).where(
        Inventory.product_id == product_id,
        Inventory.distributor_id == distributor.id,
    )
    inventory = session.exec(statement).first()

    if not inventory:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Inventory not found",
        )

    return inventory


@router.get("/{inventory_id}", response_model=InventoryRead, dependencies=[Depends(require_permissions(P.INVENTORY_READ))])
def get_inventory(
    inventory_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    return _get_scoped_inventory(session, distributor.id, inventory_id)


@router.patch("/{inventory_id}", response_model=InventoryRead, dependencies=[Depends(require_permissions(P.INVENTORY_WRITE))])
def set_stock_count(
    inventory_id: UUID,
    inventory_in: InventoryUpdate,
    actor: Actor = Depends(get_actor),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """
    Set available_quantity to an absolute value (e.g. after a stock-take).
    The difference is recorded as an adjustment with the given reason.
    """
    inventory = _get_scoped_inventory(
        session, distributor.id, inventory_id, lock=True
    )

    delta = inventory_in.available_quantity - inventory.available_quantity
    if delta == 0:
        session.rollback()  # release the row lock; nothing to change
        return inventory

    apply_stock_change(session, inventory, delta, inventory_in.reason, actor=actor)
    commit_or_409(session, STOCK_CONFLICTS)
    session.refresh(inventory)

    return inventory


@router.put("/{inventory_id}/low-stock-threshold", response_model=InventoryRead, dependencies=[Depends(require_permissions(P.INVENTORY_WRITE))])
def set_low_stock_threshold(
    inventory_id: UUID,
    threshold_in: InventoryThresholdUpdate,
    actor: Actor = Depends(get_actor),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """
    Low-stock threshold used by the dashboard (free stock at or below it).
    null falls back to LOW_STOCK_DEFAULT_THRESHOLD. Does not change stock.
    """
    inventory = _get_scoped_inventory(session, distributor.id, inventory_id, lock=True)
    previous = inventory.low_stock_threshold
    if previous != threshold_in.low_stock_threshold:
        inventory.low_stock_threshold = threshold_in.low_stock_threshold
        inventory.updated_at = utc_now()
        session.add(inventory)
        audit(session, actor, distributor.id, "inventory.threshold_updated", "inventory", inventory.id,
              old_values={"low_stock_threshold": previous},
              new_values={"low_stock_threshold": inventory.low_stock_threshold})
    session.commit()
    session.refresh(inventory)
    return inventory


@router.post("/{inventory_id}/adjust", response_model=InventoryRead, dependencies=[Depends(require_permissions(P.INVENTORY_WRITE))])
def adjust_stock(
    inventory_id: UUID,
    adjustment_in: InventoryAdjust,
    actor: Actor = Depends(get_actor),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """Add (positive delta) or remove (negative delta) stock."""
    inventory = _get_scoped_inventory(
        session, distributor.id, inventory_id, lock=True
    )

    try:
        apply_stock_change(
            session,
            inventory,
            adjustment_in.quantity_delta,
            adjustment_in.reason,
            adjustment_in.movement_type,
            actor=actor,
        )
    except InsufficientStockError as exc:
        session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    commit_or_409(session, STOCK_CONFLICTS)
    session.refresh(inventory)

    return inventory
