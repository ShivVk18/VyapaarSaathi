from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Header, Query, Response, status
from sqlmodel import Session, select

from src.core.database import get_session
from src.core.request_context import Actor
from src.core.permissions import P
from src.core.security import get_actor, get_current_distributor, require_permissions
from src.models.distributor import Distributor
from src.models.order import Order, OrderStatus
from src.models.order_item import OrderItem
from src.schemas.order import (
    OrderCancel,
    OrderCreate,
    OrderDetailRead,
    OrderItemCreate,
    OrderItemRead,
    OrderItemUpdate,
    OrderRead,
    OrderStatusChange,
    OrderUpdate,
)
from src.services import order_service
from src.services.exceptions import NotFoundError


router = APIRouter(
    prefix="/orders",
    tags=["Orders"],
)


def _get_scoped_order(session: Session, distributor_id: UUID, order_id: UUID) -> Order:
    order = session.exec(
        select(Order).where(Order.id == order_id, Order.distributor_id == distributor_id)
    ).first()
    if not order:
        raise NotFoundError("ORDER_NOT_FOUND", "Order not found")
    return order


def _items(session: Session, order_id: UUID) -> list[OrderItem]:
    return list(
        session.exec(
            select(OrderItem)
            .where(OrderItem.order_id == order_id)
            .order_by(OrderItem.created_at, OrderItem.id)
        ).all()
    )


def _detail(session: Session, order: Order) -> OrderDetailRead:
    return OrderDetailRead(
        **OrderRead.model_validate(order).model_dump(),
        items=[OrderItemRead.model_validate(i) for i in _items(session, order.id)],
    )


# --- orders -------------------------------------------------------------------

@router.post("/", response_model=OrderDetailRead, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_permissions(P.ORDERS_WRITE))])
def create_order(
    order_in: OrderCreate,
    response: Response,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
        description="Optional. Repeating a request with the same key returns "
        "the original order instead of creating a duplicate.",
    ),
    actor: Actor = Depends(get_actor),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    order, created = order_service.create_order(
        session,
        distributor.id,
        retailer_id=order_in.retailer_id,
        items=[(item.product_id, item.quantity) for item in order_in.items],
        notes=order_in.notes,
        idempotency_key=idempotency_key,
        actor=actor,
    )
    if not created:
        response.status_code = status.HTTP_200_OK
        response.headers["Idempotent-Replayed"] = "true"

    return _detail(session, order)


@router.get("/", response_model=list[OrderRead], dependencies=[Depends(require_permissions(P.ORDERS_READ))])
def list_orders(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    retailer_id: UUID | None = Query(default=None),
    status_filter: OrderStatus | None = Query(default=None, alias="status"),
    created_from: datetime | None = Query(default=None, description="Inclusive"),
    created_to: datetime | None = Query(default=None, description="Exclusive"),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """Newest orders first."""
    statement = select(Order).where(Order.distributor_id == distributor.id)

    if retailer_id is not None:
        statement = statement.where(Order.retailer_id == retailer_id)
    if status_filter is not None:
        statement = statement.where(Order.status == status_filter)
    if created_from is not None:
        statement = statement.where(Order.created_at >= created_from)
    if created_to is not None:
        statement = statement.where(Order.created_at < created_to)

    statement = (
        statement.order_by(Order.created_at.desc(), Order.id)
        .offset(skip)
        .limit(limit)
    )
    return session.exec(statement).all()


@router.get("/{order_id}", response_model=OrderDetailRead, dependencies=[Depends(require_permissions(P.ORDERS_READ))])
def get_order(
    order_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    return _detail(session, _get_scoped_order(session, distributor.id, order_id))


@router.patch("/{order_id}", response_model=OrderRead, dependencies=[Depends(require_permissions(P.ORDERS_WRITE))])
def update_order(
    order_id: UUID,
    order_in: OrderUpdate,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """Only notes, and only before confirmation."""
    return order_service.update_order(
        session, distributor.id, order_id, notes=order_in.notes
    )


@router.post("/{order_id}/confirm", response_model=OrderDetailRead, dependencies=[Depends(require_permissions(P.ORDERS_WRITE))])
def confirm_order(
    order_id: UUID,
    actor: Actor = Depends(get_actor),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """
    Atomically: lock the order, retailer and inventory rows, check stock and
    credit limit, reserve stock, post the CREDIT ledger entry, set CONFIRMED.
    """
    order = order_service.confirm_order(session, distributor.id, order_id, actor=actor)
    return _detail(session, order)


@router.post("/{order_id}/cancel", response_model=OrderRead, dependencies=[Depends(require_permissions(P.ORDERS_WRITE))])
def cancel_order(
    order_id: UUID,
    cancel_in: OrderCancel | None = Body(default=None),
    actor: Actor = Depends(get_actor),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """If stock was reserved, it is released and the CREDIT entry reversed."""
    return order_service.cancel_order(
        session,
        distributor.id,
        order_id,
        reason=cancel_in.reason if cancel_in else None,
        actor=actor,
    )


@router.post("/{order_id}/status", response_model=OrderRead, dependencies=[Depends(require_permissions(P.ORDERS_WRITE))])
def change_order_status(
    order_id: UUID,
    change_in: OrderStatusChange,
    actor: Actor = Depends(get_actor),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """
    Move an order to RECEIVED, NEEDS_CLARIFICATION, PROCESSING, DISPATCHED or
    DELIVERED, following the allowed transitions. Dispatch moves reserved
    stock out (STOCK_OUT). Other statuses have dedicated endpoints.
    """
    return order_service.change_status(
        session, distributor.id, order_id, target=change_in.status, actor=actor
    )


# --- items ----------------------------------------------------------------------

@router.get("/{order_id}/items", response_model=list[OrderItemRead], dependencies=[Depends(require_permissions(P.ORDERS_READ))])
def list_order_items(
    order_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    order = _get_scoped_order(session, distributor.id, order_id)
    return _items(session, order.id)


@router.post(
    "/{order_id}/items",
    response_model=OrderItemRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permissions(P.ORDERS_WRITE))],
)
def add_order_item(
    order_id: UUID,
    item_in: OrderItemCreate,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    return order_service.add_item(
        session,
        distributor.id,
        order_id,
        product_id=item_in.product_id,
        quantity=item_in.quantity,
    )


@router.patch("/{order_id}/items/{item_id}", response_model=OrderItemRead, dependencies=[Depends(require_permissions(P.ORDERS_WRITE))])
def update_order_item(
    order_id: UUID,
    item_id: UUID,
    item_in: OrderItemUpdate,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    return order_service.update_item(
        session, distributor.id, order_id, item_id, quantity=item_in.quantity
    )


@router.delete("/{order_id}/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_permissions(P.ORDERS_WRITE))])
def remove_order_item(
    order_id: UUID,
    item_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    order_service.remove_item(session, distributor.id, order_id, item_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
