from decimal import Decimal

from sqlmodel import Session

from src.models.base import utc_now
from src.models.inventory import Inventory
from src.models.inventory_adjustment import InventoryAdjustment


class InsufficientStockError(Exception):
    """The change would make available_quantity negative."""


def apply_stock_change(
    session: Session,
    inventory: Inventory,
    delta: Decimal,
    reason: str,
) -> InventoryAdjustment:
    """
    Change available_quantity by `delta` and record it in the ledger.

    The caller must have locked `inventory` (SELECT ... FOR UPDATE) in the
    current transaction, and is responsible for committing. Nothing is
    changed if the result would be negative.
    """
    if delta == 0:
        raise ValueError("delta must be non-zero")

    resulting_quantity = inventory.available_quantity + delta
    if resulting_quantity < 0:
        raise InsufficientStockError(
            f"Insufficient stock: available {inventory.available_quantity}, "
            f"change {delta}"
        )

    inventory.available_quantity = resulting_quantity
    inventory.updated_at = utc_now()

    adjustment = InventoryAdjustment(
        distributor_id=inventory.distributor_id,
        inventory_id=inventory.id,
        quantity_delta=delta,
        resulting_quantity=resulting_quantity,
        reason=reason,
    )

    session.add(inventory)
    session.add(adjustment)

    return adjustment
