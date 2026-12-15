from datetime import datetime
from uuid import UUID

from pydantic import ConfigDict
from sqlmodel import Field, SQLModel

from src.models.approval import ApprovalStatus


class ApprovalCreate(SQLModel):
    """requested_by is the current user; it is never taken from the body."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    order_id: UUID
    reason: str = Field(min_length=1, max_length=500)


class ApprovalRead(SQLModel):
    id: UUID
    distributor_id: UUID
    order_id: UUID
    requested_by: UUID
    approved_by: UUID | None
    status: ApprovalStatus
    reason: str
    created_at: datetime
    updated_at: datetime
