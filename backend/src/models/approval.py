from enum import Enum
from uuid import UUID

from sqlalchemy import Index, text
from sqlmodel import Field

from src.models.base import BaseModel


class ApprovalStatus(str, Enum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class Approval(BaseModel, table=True):
    __tablename__ = "approvals"

    __table_args__ = (
        # At most one open approval request per order.
        Index(
            "uq_approval_order_pending",
            "order_id",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
        ),
    )

    distributor_id: UUID = Field(
        foreign_key="distributors.id",
        index=True,
    )

    order_id: UUID = Field(
        foreign_key="orders.id",
        index=True,
    )

    requested_by: UUID = Field(foreign_key="users.id")

    # The user who decided the request: set on approval *and* on rejection.
    approved_by: UUID | None = Field(default=None, foreign_key="users.id")

    status: ApprovalStatus = Field(default=ApprovalStatus.PENDING, index=True)

    reason: str = Field(max_length=500)
