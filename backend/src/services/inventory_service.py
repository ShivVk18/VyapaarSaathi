"""
All changes to inventory quantities go through this module, and every change
writes a StockMovement row in the same transaction. Callers commit.

Quantity semantics:
- available_quantity: stock that can still be promised to new orders.
- reserved_quantity:  stock promised to confirmed orders, not yet dispatched.
"""

from collections.abc import Iterable
from decimal import Decimal
from uuid import UUID

from sqlmodel import Session, select

from src.core.request_context import SYSTEM_ACTOR, Actor
from src.models.base import utc_now
from src.models.inventory import Inventory
from src.models.stock_movement import MovementType, StockMovement
from src.services.audit_service import audit
from src.services.event_service import record_domain_event
from src.services.exceptions import ConflictError, InvalidInputError


class InsufficientStockError(ConflictError):
    """The change would make available_quantity negative."""

    def __init__(self, message: str, **details) -> None:
        super().__init__("INSUFFICIENT_STOCK", message, **details)


def lock_inventory(
    session: Session,
    distributor_id: UUID,
    product_ids: Iterable[UUID],
) -> dict[UUID, Inventory]:
    """
    Lock the inventory rows for these products (SELECT ... FOR UPDATE) and
    return them by product_id. Rows are locked in product_id order so that
    concurrent transactions touching overlapping products cannot deadlock.
    Products without an inventory row are absent from the result.
    """
    statement = (
        select(Inventory)
        .where(
            Inventory.distributor_id == distributor_id,
            Inventory.product_id.in_(sorted(set(product_ids))),
        )
        .order_by(Inventory.product_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {row.product_id: row for row in session.exec(statement).all()}


def _record(
    session: Session,
    inventory: Inventory,
    movement_type: MovementType,
    quantity: Decimal,
    reason: str,
    order_id: UUID | None = None,
) -> StockMovement:
    inventory.updated_at = utc_now()
    movement = StockMovement(
        distributor_id=inventory.distributor_id,
        product_id=inventory.product_id,
        order_id=order_id,
        movement_type=movement_type,
        quantity=quantity,
        reason=reason,
    )
    session.add(inventory)
    session.add(movement)
    return movement


def apply_stock_change(
    session: Session,
    inventory: Inventory,
    delta: Decimal,
    reason: str,
    movement_type: MovementType = MovementType.ADJUSTMENT,
    *,
    actor: Actor = SYSTEM_ACTOR,
) -> StockMovement:
    """
    Manual change to available_quantity: STOCK_IN (delta > 0, goods received)
    or ADJUSTMENT (signed correction). The caller must hold the row lock.
    Records the audit entry and inventory.adjusted event in the same session.
    """
    if delta == 0:
        raise InvalidInputError("INVALID_QUANTITY", "Quantity change must be non-zero")
    if movement_type not in (MovementType.STOCK_IN, MovementType.ADJUSTMENT):
        raise InvalidInputError(
            "INVALID_MOVEMENT_TYPE",
            "Manual stock changes must be STOCK_IN or ADJUSTMENT",
        )
    if movement_type == MovementType.STOCK_IN and delta < 0:
        raise InvalidInputError("INVALID_QUANTITY", "STOCK_IN quantity must be positive")

    resulting_quantity = inventory.available_quantity + delta
    if resulting_quantity < 0:
        raise InsufficientStockError(
            f"Insufficient stock: available {inventory.available_quantity}, "
            f"change {delta}",
            product_id=str(inventory.product_id),
        )

    previous_quantity = inventory.available_quantity
    inventory.available_quantity = resulting_quantity
    movement = _record(session, inventory, movement_type, delta, reason)

    facts = {
        "inventory_id": inventory.id,
        "product_id": inventory.product_id,
        "movement_type": movement_type,
        "quantity_delta": delta,
        "available_quantity": resulting_quantity,
        "reason": reason,
    }
    audit(session, actor, inventory.distributor_id, "inventory.adjusted", "inventory", inventory.id,
          old_values={"available_quantity": previous_quantity},
          new_values={"available_quantity": resulting_quantity,
                      "movement_type": movement_type, "quantity_delta": delta},
          description=reason)
    record_domain_event(session, inventory.distributor_id, "inventory.adjusted", "inventory",
                        inventory.id, {**facts, "movement_id": movement.id})
    return movement


def reserve_stock(
    session: Session,
    inventory: Inventory,
    quantity: Decimal,
    reason: str,
    order_id: UUID,
) -> StockMovement:
    """Move stock from available to reserved for a confirmed order."""
    if inventory.available_quantity < quantity:
        raise InsufficientStockError(
            "Insufficient stock to reserve",
            product_id=str(inventory.product_id),
        )
    inventory.available_quantity -= quantity
    inventory.reserved_quantity += quantity
    return _record(session, inventory, MovementType.RESERVED, quantity, reason, order_id)


def release_stock(
    session: Session,
    inventory: Inventory,
    quantity: Decimal,
    reason: str,
    order_id: UUID,
) -> StockMovement:
    """Return reserved stock to available (e.g. a confirmed order is cancelled)."""
    inventory.reserved_quantity -= quantity
    inventory.available_quantity += quantity
    return _record(session, inventory, MovementType.RELEASED, quantity, reason, order_id)


def dispatch_stock(
    session: Session,
    inventory: Inventory,
    quantity: Decimal,
    reason: str,
    order_id: UUID,
) -> StockMovement:
    """Reserved stock physically leaves the warehouse."""
    inventory.reserved_quantity -= quantity
    return _record(session, inventory, MovementType.STOCK_OUT, quantity, reason, order_id)
