from datetime import datetime
from enum import Enum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, Column, DateTime, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from src.models.base import utc_now


class ActorType(str, Enum):
    USER = "USER"
    AI_AGENT = "AI_AGENT"
    SYSTEM = "SYSTEM"
    WEBHOOK = "WEBHOOK"


class AuditLog(SQLModel, table=True):
    """
    Who did what to which business record. Append-only: a database trigger
    rejects UPDATE and DELETE. Values are sanitised before they are stored
    (see services.audit_service).
    """

    __tablename__ = "audit_logs"

    __table_args__ = (
        Index("ix_audit_logs_distributor_created", "distributor_id", "created_at"),
        Index("ix_audit_logs_entity", "distributor_id", "entity_type", "entity_id"),
        CheckConstraint(
            "actor_user_id IS NULL OR actor_type = 'USER'",
            name="ck_audit_log_user_actor",
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    distributor_id: UUID = Field(foreign_key="distributors.id")

    actor_type: ActorType
    actor_user_id: UUID | None = Field(default=None, foreign_key="users.id")

    action: str = Field(max_length=100, index=True)
    entity_type: str = Field(max_length=50)
    entity_id: str = Field(max_length=255)

    old_values: dict[str, Any] | None = Field(default=None, sa_column=Column(JSONB))
    new_values: dict[str, Any] | None = Field(default=None, sa_column=Column(JSONB))

    description: str | None = Field(default=None, max_length=500)
    ip_address: str | None = Field(default=None, max_length=64)
    correlation_id: str | None = Field(default=None, max_length=100, index=True)

    created_at: datetime = Field(
        default_factory=utc_now,
        sa_type=DateTime(timezone=True),
        nullable=False,
    )
