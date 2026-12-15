from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlmodel import SQLModel

from src.models.stock_movement import MovementType


class StockMovementRead(SQLModel):
    """Read-only: movements are created by inventory and order operations."""

    id: UUID
    distributor_id: UUID
    product_id: UUID
    order_id: UUID | None
    movement_type: MovementType
    quantity: Decimal
    reason: str
    created_at: datetime
