"""Read-only views of audit logs, domain events and outbox events."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlmodel import SQLModel

from src.models.audit_log import ActorType
from src.models.outbox_event import OutboxStatus


class AuditLogRead(SQLModel):
    id: UUID
    distributor_id: UUID
    actor_type: ActorType
    actor_user_id: UUID | None
    action: str
    entity_type: str
    entity_id: str
    old_values: dict[str, Any] | None
    new_values: dict[str, Any] | None
    description: str | None
    ip_address: str | None
    correlation_id: str | None
    created_at: datetime


class DomainEventRead(SQLModel):
    id: UUID
    distributor_id: UUID
    event_type: str
    aggregate_type: str
    aggregate_id: str
    payload: dict[str, Any]
    correlation_id: str
    causation_id: UUID | None
    occurred_at: datetime


class OutboxEventRead(SQLModel):
    """locked_by (internal worker identity) is deliberately not exposed."""

    id: UUID
    distributor_id: UUID
    event_type: str
    payload: dict[str, Any]
    status: OutboxStatus
    attempts: int
    available_at: datetime
    locked_at: datetime | None
    last_error: str | None
    created_at: datetime
    published_at: datetime | None
