"""
Order lifecycle: creation, line items, confirmation, cancellation and status
transitions. Every public function here runs as a single transaction.

Lock order (always acquired in this sequence, to avoid deadlocks):
    distributor (order numbering) -> order -> approval -> retailer
    -> inventory rows (sorted by product_id)
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, select

from src.core.database import atomic
from src.core.request_context import SYSTEM_ACTOR, Actor
from src.models.base import utc_now
from src.models.credit_ledger import TransactionType
from src.models.distributor import Distributor
from src.models.order import Order, OrderStatus
from src.models.order_item import OrderItem
from src.models.product import Product
from src.models.retailer import Retailer
from src.services import credit_service, inventory_service
from src.services.audit_service import audit
from src.services.event_service import record_domain_event
from src.services.exceptions import (
    ConflictError,
    InvalidInputError,
    NotFoundError,
)
from src.services.pricing_service import get_effective_price


S = OrderStatus

# Every status change in the system must appear here.
ALLOWED_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    S.RECEIVED: frozenset({S.NEEDS_CLARIFICATION, S.PENDING_APPROVAL, S.CONFIRMED, S.CANCELLED}),
    S.NEEDS_CLARIFICATION: frozenset({S.RECEIVED, S.CANCELLED}),
    S.PENDING_APPROVAL: frozenset({S.CONFIRMED, S.REJECTED}),
    S.CONFIRMED: frozenset({S.PROCESSING, S.DISPATCHED, S.CANCELLED}),
    S.PROCESSING: frozenset({S.DISPATCHED, S.CANCELLED}),
    S.DISPATCHED: frozenset({S.DELIVERED}),
    S.DELIVERED: frozenset(),
    S.REJECTED: frozenset(),
    S.CANCELLED: frozenset(),
}

# Targets reachable through the generic status endpoint. CONFIRMED, CANCELLED,
# PENDING_APPROVAL and REJECTED have side effects and their own endpoints.
MANUAL_TARGETS = frozenset({
    S.RECEIVED, S.NEEDS_CLARIFICATION, S.PROCESSING, S.DISPATCHED, S.DELIVERED,
})

# Items and notes can only change before the order is confirmed.
EDITABLE_STATUSES = frozenset({S.RECEIVED, S.NEEDS_CLARIFICATION})

# Statuses in which stock is reserved and a CREDIT entry has been posted.
STOCK_RESERVED_STATUSES = frozenset({S.CONFIRMED, S.PROCESSING})

CONFIRMED_OR_LATER = frozenset({S.CONFIRMED, S.PROCESSING, S.DISPATCHED, S.DELIVERED})

MONEY = Decimal("0.01")
QUANTITY = Decimal("0.001")


# --- helpers ----------------------------------------------------------------

def _order_facts(order: Order, **extra) -> dict:
    """Common payload for order events and audit entries."""
    return {
        "order_id": order.id,
        "order_number": order.order_number,
        "retailer_id": order.retailer_id,
        "status": order.status,
        "total_amount": order.total_amount,
        **extra,
    }


def _ensure_transition(order: Order, target: OrderStatus) -> None:
    if target not in ALLOWED_TRANSITIONS[order.status]:
        raise ConflictError(
            "INVALID_STATUS_TRANSITION",
            f"Cannot change order from {order.status.value} to {target.value}",
            current_status=order.status.value,
            requested_status=target.value,
        )


def set_status(order: Order, target: OrderStatus) -> None:
    _ensure_transition(order, target)
    order.status = target
    order.updated_at = utc_now()


def _ensure_editable(order: Order) -> None:
    if order.status not in EDITABLE_STATUSES:
        raise ConflictError(
            "ORDER_NOT_EDITABLE",
            f"Order in status {order.status.value} cannot be modified; "
            "cancel it instead",
            current_status=order.status.value,
        )


def lock_order(session: Session, distributor_id: UUID, order_id: UUID) -> Order:
    """Fetch and lock (FOR UPDATE) an order belonging to this distributor."""
    statement = (
        select(Order)
        .where(Order.id == order_id, Order.distributor_id == distributor_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    order = session.exec(statement).first()
    if not order:
        raise NotFoundError("ORDER_NOT_FOUND", "Order not found")
    return order


def _items(session: Session, order: Order) -> list[OrderItem]:
    statement = (
        select(OrderItem)
        .where(OrderItem.order_id == order.id)
        .order_by(OrderItem.product_id)
        .execution_options(populate_existing=True)
    )
    return list(session.exec(statement).all())


def _recalculate_total(session: Session, order: Order) -> None:
    session.flush()
    total = session.exec(
        select(func.coalesce(func.sum(OrderItem.subtotal), 0)).where(
            OrderItem.order_id == order.id
        )
    ).one()
    order.total_amount = Decimal(total).quantize(MONEY)
    order.updated_at = utc_now()
    session.add(order)


def _subtotal(quantity: Decimal, unit_price: Decimal) -> Decimal:
    # Matches the database check: round(quantity * unit_price, 2).
    return (quantity * unit_price).quantize(MONEY, rounding=ROUND_HALF_UP)


def _new_item(session: Session, order: Order, product_id: UUID, quantity: Decimal,
              quoted_price: Decimal | None = None) -> OrderItem:
    """
    Build an item with the price resolved and snapshotted server-side.
    `quoted_price` comes only from a stored quotation, never from a request.
    """
    product = session.exec(
        select(Product)
        .where(Product.id == product_id, Product.distributor_id == order.distributor_id)
        .with_for_update(read=True)
    ).first()
    if not product:
        raise InvalidInputError(
            "PRODUCT_NOT_FOUND", "Product not found", product_id=str(product_id)
        )
    if not product.is_active:
        raise InvalidInputError(
            "PRODUCT_INACTIVE", "Product is inactive", product_id=str(product_id)
        )

    unit_price = quoted_price
    if unit_price is None:
        unit_price, _source = get_effective_price(session, order.retailer_id, product)

    item = OrderItem(
        order_id=order.id,
        product_id=product.id,
        quantity=quantity,
        unit_price=unit_price,
        product_name_snapshot=product.name,
        subtotal=_subtotal(quantity, unit_price),
    )
    session.add(item)
    return item


def _request_hash(retailer_id: UUID, notes: str | None, items: Sequence[tuple[UUID, Decimal]]) -> str:
    canonical = json.dumps(
        {
            "retailer_id": str(retailer_id),
            "notes": notes,
            "items": sorted(
                (str(pid), str(Decimal(qty).quantize(QUANTITY))) for pid, qty in items
            ),
        },
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


# --- creation and editing ---------------------------------------------------

def create_order_in_tx(
    session: Session,
    distributor_id: UUID,
    *,
    retailer_id: UUID,
    items: Sequence[tuple[UUID, Decimal]],
    notes: str | None = None,
    idempotency_key: str | None = None,
    actor: Actor = SYSTEM_ACTOR,
    unit_prices: Mapping[UUID, Decimal] | None = None,
) -> tuple[Order, bool]:
    """
    Core of order creation, in the caller's transaction (nothing is committed
    here). `unit_prices` are the prices of an accepted quotation; without
    them the current prices apply.
    """
    request_hash = _request_hash(retailer_id, notes, items) if idempotency_key else None

    product_ids = [pid for pid, _ in items]
    if len(product_ids) != len(set(product_ids)):
        raise InvalidInputError(
            "DUPLICATE_PRODUCT", "Each product may appear only once per order"
        )

    # Serialises order creation per distributor: makes the sequential
    # order number and the idempotency check race-free.
    session.exec(
        select(Distributor.id).where(Distributor.id == distributor_id).with_for_update()
    ).one()

    if idempotency_key:
        existing = session.exec(
            select(Order).where(
                Order.distributor_id == distributor_id,
                Order.idempotency_key == idempotency_key,
            )
        ).first()
        if existing:
            if existing.idempotency_request_hash != request_hash:
                raise InvalidInputError(
                    "IDEMPOTENCY_KEY_REUSED",
                    "This Idempotency-Key was already used for a different request",
                )
            return existing, False

    retailer = session.exec(
        select(Retailer).where(
            Retailer.id == retailer_id,
            Retailer.distributor_id == distributor_id,
        )
    ).first()
    if not retailer:
        raise InvalidInputError("RETAILER_NOT_FOUND", "Retailer not found")
    if not retailer.is_active:
        raise InvalidInputError("RETAILER_INACTIVE", "Retailer is inactive")

    # Orders are never deleted, so count + 1 is a gap-free sequence.
    count = session.exec(
        select(func.count()).select_from(Order).where(Order.distributor_id == distributor_id)
    ).one()

    order = Order(
        distributor_id=distributor_id,
        retailer_id=retailer.id,
        order_number=f"ORD-{count + 1:06d}",
        notes=notes,
        idempotency_key=idempotency_key,
        idempotency_request_hash=request_hash,
    )
    session.add(order)

    for product_id, quantity in items:
        _new_item(session, order, product_id, quantity, (unit_prices or {}).get(product_id))

    _recalculate_total(session, order)

    item_facts = [{"product_id": pid, "quantity": qty} for pid, qty in items]
    audit(session, actor, distributor_id, "order.created", "order", order.id,
          new_values=_order_facts(order, item_count=len(items)))
    record_domain_event(session, distributor_id, "order.created", "order", order.id,
                        _order_facts(order, items=item_facts))
    return order, True


def create_order(
    session: Session,
    distributor_id: UUID,
    *,
    retailer_id: UUID,
    items: Sequence[tuple[UUID, Decimal]],
    notes: str | None = None,
    idempotency_key: str | None = None,
    actor: Actor = SYSTEM_ACTOR,
) -> tuple[Order, bool]:
    """
    Create an order with its items. Returns (order, created). With an
    idempotency key, a repeat of the same request returns the original order
    with created=False; reusing the key for a different request is rejected.
    """
    try:
        with atomic(session):
            order, created = create_order_in_tx(
                session, distributor_id, retailer_id=retailer_id, items=items, notes=notes,
                idempotency_key=idempotency_key, actor=actor,
            )
    except IntegrityError as exc:
        # Backstop only: the distributor lock above should prevent this.
        if "uq_order_distributor_idempotency_key" in str(exc.orig):
            raise ConflictError(
                "IDEMPOTENCY_CONFLICT", "A request with this key is already being processed"
            ) from exc
        raise

    session.refresh(order)
    return order, created


def update_order(session: Session, distributor_id: UUID, order_id: UUID, *, notes: str | None) -> Order:
    with atomic(session):
        order = lock_order(session, distributor_id, order_id)
        _ensure_editable(order)
        order.notes = notes
        order.updated_at = utc_now()
        session.add(order)
    session.refresh(order)
    return order


def add_item(
    session: Session,
    distributor_id: UUID,
    order_id: UUID,
    *,
    product_id: UUID,
    quantity: Decimal,
) -> OrderItem:
    with atomic(session):
        order = lock_order(session, distributor_id, order_id)
        _ensure_editable(order)

        if any(item.product_id == product_id for item in _items(session, order)):
            raise ConflictError(
                "ITEM_ALREADY_EXISTS",
                "Product is already on this order; update its quantity instead",
            )

        item = _new_item(session, order, product_id, quantity)
        _recalculate_total(session, order)
    session.refresh(item)
    return item


def _get_item(session: Session, order: Order, item_id: UUID) -> OrderItem:
    item = session.exec(
        select(OrderItem).where(OrderItem.id == item_id, OrderItem.order_id == order.id)
    ).first()
    if not item:
        raise NotFoundError("ORDER_ITEM_NOT_FOUND", "Order item not found")
    return item


def update_item(
    session: Session,
    distributor_id: UUID,
    order_id: UUID,
    item_id: UUID,
    *,
    quantity: Decimal,
) -> OrderItem:
    """Only the quantity changes; the snapshotted unit price is kept."""
    with atomic(session):
        order = lock_order(session, distributor_id, order_id)
        _ensure_editable(order)
        item = _get_item(session, order, item_id)

        item.quantity = quantity
        item.subtotal = _subtotal(quantity, item.unit_price)
        item.updated_at = utc_now()
        session.add(item)

        _recalculate_total(session, order)
    session.refresh(item)
    return item


def remove_item(session: Session, distributor_id: UUID, order_id: UUID, item_id: UUID) -> None:
    with atomic(session):
        order = lock_order(session, distributor_id, order_id)
        _ensure_editable(order)
        session.delete(_get_item(session, order, item_id))
        _recalculate_total(session, order)


# --- confirmation -------------------------------------------------------------

def reserve_and_confirm(
    session: Session,
    order: Order,
    *,
    enforce_credit_limit: bool,
    actor: Actor = SYSTEM_ACTOR,
) -> None:
    """
    Core of order confirmation. The caller must hold the order lock and run
    this inside a transaction; nothing is committed here. Any error leaves the
    caller to roll back, so either everything below happens or nothing does.
    """
    _ensure_transition(order, S.CONFIRMED)

    items = _items(session, order)
    if not items:
        raise InvalidInputError("ORDER_HAS_NO_ITEMS", "Cannot confirm an order with no items")

    # 1. Lock the retailer: serialises credit decisions for this retailer.
    retailer = credit_service.lock_retailer(session, order.distributor_id, order.retailer_id)
    if not retailer.is_active:
        raise InvalidInputError("RETAILER_INACTIVE", "Retailer is inactive")

    product_ids = [item.product_id for item in items]

    inactive = session.exec(
        select(Product.id).where(
            Product.id.in_(product_ids),
            Product.is_active == False,  # noqa: E712
        )
    ).all()
    if inactive:
        raise InvalidInputError(
            "PRODUCT_INACTIVE",
            "Order contains inactive products",
            product_ids=[str(pid) for pid in inactive],
        )

    # 2. Lock inventory rows (sorted) and verify stock for every item.
    inventory = inventory_service.lock_inventory(session, order.distributor_id, product_ids)
    shortages = [
        {
            "product_id": str(item.product_id),
            "product_name": item.product_name_snapshot,
            "requested": str(item.quantity),
            "available": str(inventory[item.product_id].available_quantity
                             if item.product_id in inventory else Decimal("0")),
        }
        for item in items
        if item.product_id not in inventory
        or inventory[item.product_id].available_quantity < item.quantity
    ]
    if shortages:
        raise ConflictError(
            "INSUFFICIENT_STOCK",
            "Insufficient stock for one or more items",
            shortages=shortages,
        )

    # 3. Credit check against the current ledger balance.
    if enforce_credit_limit:
        balance = credit_service.get_outstanding_balance(
            session, order.distributor_id, retailer.id
        )
        if balance + order.total_amount > retailer.credit_limit:
            raise ConflictError(
                "CREDIT_LIMIT_EXCEEDED",
                "Order would exceed the retailer's credit limit; request approval",
                outstanding_balance=str(balance),
                order_total=str(order.total_amount),
                credit_limit=str(retailer.credit_limit),
            )

    # 4. Reserve stock, with one RESERVED movement per item.
    reason = f"Order {order.order_number} confirmed"
    for item in items:
        inventory_service.reserve_stock(
            session, inventory[item.product_id], item.quantity, reason, order.id
        )

    # 5. Post the receivable.
    if order.total_amount > 0:
        credit_service.record_entry(
            session,
            distributor_id=order.distributor_id,
            retailer_id=retailer.id,
            transaction_type=TransactionType.CREDIT,
            amount=order.total_amount,
            description=f"Order {order.order_number}",
            order_id=order.id,
        )

    # 6. Status last: it is only reached if everything above succeeded.
    previous = order.status
    set_status(order, S.CONFIRMED)
    session.add(order)

    via = "direct" if enforce_credit_limit else "approval"
    audit(session, actor, order.distributor_id, "order.confirmed", "order", order.id,
          old_values={"status": previous}, new_values={"status": order.status},
          description=f"Confirmed ({via})")
    record_domain_event(session, order.distributor_id, "order.confirmed", "order", order.id,
                        _order_facts(order, confirmed_via=via))


def confirm_order(
    session: Session, distributor_id: UUID, order_id: UUID, *, actor: Actor = SYSTEM_ACTOR
) -> Order:
    with atomic(session):
        # The order lock makes a concurrent duplicate confirmation wait here,
        # then fail the status check below.
        order = lock_order(session, distributor_id, order_id)

        if order.status in CONFIRMED_OR_LATER:
            raise ConflictError(
                "ORDER_ALREADY_CONFIRMED",
                "Order has already been confirmed",
                current_status=order.status.value,
            )
        if order.status != S.RECEIVED:
            # PENDING_APPROVAL orders are confirmed by approving the request.
            raise ConflictError(
                "INVALID_STATUS_TRANSITION",
                f"Cannot confirm an order in status {order.status.value}",
                current_status=order.status.value,
                requested_status=S.CONFIRMED.value,
            )

        reserve_and_confirm(session, order, enforce_credit_limit=True, actor=actor)
    session.refresh(order)
    return order


# --- cancellation and other transitions --------------------------------------

def cancel_order(
    session: Session,
    distributor_id: UUID,
    order_id: UUID,
    *,
    reason: str | None,
    actor: Actor = SYSTEM_ACTOR,
) -> Order:
    with atomic(session):
        order = lock_order(session, distributor_id, order_id)

        if order.status == S.PENDING_APPROVAL:
            raise ConflictError(
                "APPROVAL_PENDING",
                "Order has a pending approval request; reject it instead",
                current_status=order.status.value,
            )

        was_reserved = order.status in STOCK_RESERVED_STATUSES
        previous = order.status
        set_status(order, S.CANCELLED)

        if was_reserved:
            note = f"Order {order.order_number} cancelled" + (f": {reason}" if reason else "")
            items = _items(session, order)
            inventory = inventory_service.lock_inventory(
                session, order.distributor_id, [i.product_id for i in items]
            )
            for item in items:
                inventory_service.release_stock(
                    session, inventory[item.product_id], item.quantity, note, order.id
                )

            if order.total_amount > 0:
                credit_service.lock_retailer(session, order.distributor_id, order.retailer_id)
                credit_service.record_entry(
                    session,
                    distributor_id=order.distributor_id,
                    retailer_id=order.retailer_id,
                    transaction_type=TransactionType.ADJUSTMENT,
                    amount=-order.total_amount,
                    description=f"Reversal: {note}"[:255],
                    order_id=order.id,
                )

        session.add(order)
        audit(session, actor, distributor_id, "order.cancelled", "order", order.id,
              old_values={"status": previous}, new_values={"status": order.status},
              description=reason)
        record_domain_event(session, distributor_id, "order.cancelled", "order", order.id,
                            _order_facts(order, previous_status=previous, reason=reason,
                                         stock_released=was_reserved))
    session.refresh(order)
    return order


def change_status(
    session: Session,
    distributor_id: UUID,
    order_id: UUID,
    *,
    target: OrderStatus,
    actor: Actor = SYSTEM_ACTOR,
) -> Order:
    """Transitions without financial side effects, plus dispatch (STOCK_OUT)."""
    if target not in MANUAL_TARGETS:
        raise InvalidInputError(
            "USE_DEDICATED_ENDPOINT",
            f"Status {target.value} must be set through its own endpoint "
            "(confirm, cancel or approvals)",
        )

    with atomic(session):
        order = lock_order(session, distributor_id, order_id)
        _ensure_transition(order, target)

        if target == S.DISPATCHED:
            items = _items(session, order)
            inventory = inventory_service.lock_inventory(
                session, order.distributor_id, [i.product_id for i in items]
            )
            for item in items:
                inventory_service.dispatch_stock(
                    session,
                    inventory[item.product_id],
                    item.quantity,
                    f"Order {order.order_number} dispatched",
                    order.id,
                )

        previous = order.status
        set_status(order, target)
        session.add(order)
        audit(session, actor, distributor_id, "order.status_changed", "order", order.id,
              old_values={"status": previous}, new_values={"status": target})
        record_domain_event(session, distributor_id, "order.status_changed", "order", order.id,
                            _order_facts(order, previous_status=previous))
    session.refresh(order)
    return order
