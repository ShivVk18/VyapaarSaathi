"""
Audit logs, domain events and outbox, all scoped to the caller's distributor.

  /audit-logs   audit:read (OWNER), read-only.
  /events       events:read (OWNER, STAFF), read-only.
  /outbox       outbox:manage (OWNER). Read, plus retry of FAILED events.

There are no update or delete routes. Audit logs and domain events are
also immutable in the database.
"""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session, select

from src.core.database import get_session
from src.core.request_context import Actor
from src.core.permissions import P
from src.core.security import require_permissions
from src.models.audit_log import ActorType, AuditLog
from src.models.domain_event import DomainEvent
from src.models.outbox_event import OutboxEvent, OutboxStatus
from src.models.user import User
from src.schemas.observability import AuditLogRead, DomainEventRead, OutboxEventRead
from src.services import outbox_service
from src.services.exceptions import NotFoundError


audit_router = APIRouter(prefix="/audit-logs", tags=["Audit logs"])
events_router = APIRouter(prefix="/events", tags=["Domain events"])
outbox_router = APIRouter(prefix="/outbox", tags=["Outbox"])


# --- audit logs ---------------------------------------------------------------

@audit_router.get("/", response_model=list[AuditLogRead])
def list_audit_logs(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    action: str | None = Query(default=None, max_length=100),
    entity_type: str | None = Query(default=None, max_length=50),
    entity_id: str | None = Query(default=None, max_length=255),
    actor_type: ActorType | None = Query(default=None),
    actor_user_id: UUID | None = Query(default=None),
    correlation_id: str | None = Query(default=None, max_length=100),
    created_after: datetime | None = Query(default=None),
    created_before: datetime | None = Query(default=None),
    owner: User = Depends(require_permissions(P.AUDIT_READ)),
    session: Session = Depends(get_session),
):
    """Newest first."""
    statement = select(AuditLog).where(AuditLog.distributor_id == owner.distributor_id)
    filters = {
        AuditLog.action: action,
        AuditLog.entity_type: entity_type,
        AuditLog.entity_id: entity_id,
        AuditLog.actor_type: actor_type,
        AuditLog.actor_user_id: actor_user_id,
        AuditLog.correlation_id: correlation_id,
    }
    for column, value in filters.items():
        if value is not None:
            statement = statement.where(column == value)
    if created_after is not None:
        statement = statement.where(AuditLog.created_at >= created_after)
    if created_before is not None:
        statement = statement.where(AuditLog.created_at < created_before)

    statement = (
        statement.order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .offset(skip)
        .limit(limit)
    )
    return session.exec(statement).all()


@audit_router.get("/{audit_id}", response_model=AuditLogRead)
def get_audit_log(
    audit_id: UUID,
    owner: User = Depends(require_permissions(P.AUDIT_READ)),
    session: Session = Depends(get_session),
):
    entry = session.exec(
        select(AuditLog).where(
            AuditLog.id == audit_id, AuditLog.distributor_id == owner.distributor_id
        )
    ).first()
    if not entry:
        raise NotFoundError("AUDIT_LOG_NOT_FOUND", "Audit log not found")
    return entry


# --- domain events --------------------------------------------------------------

@events_router.get("/", response_model=list[DomainEventRead])
def list_events(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    event_type: str | None = Query(default=None, max_length=100),
    aggregate_type: str | None = Query(default=None, max_length=50),
    aggregate_id: str | None = Query(default=None, max_length=255),
    correlation_id: str | None = Query(default=None, max_length=100),
    occurred_after: datetime | None = Query(default=None),
    occurred_before: datetime | None = Query(default=None),
    user: User = Depends(require_permissions(P.EVENTS_READ)),
    session: Session = Depends(get_session),
):
    """Newest first."""
    statement = select(DomainEvent).where(DomainEvent.distributor_id == user.distributor_id)
    filters = {
        DomainEvent.event_type: event_type,
        DomainEvent.aggregate_type: aggregate_type,
        DomainEvent.aggregate_id: aggregate_id,
        DomainEvent.correlation_id: correlation_id,
    }
    for column, value in filters.items():
        if value is not None:
            statement = statement.where(column == value)
    if occurred_after is not None:
        statement = statement.where(DomainEvent.occurred_at >= occurred_after)
    if occurred_before is not None:
        statement = statement.where(DomainEvent.occurred_at < occurred_before)

    statement = (
        statement.order_by(DomainEvent.occurred_at.desc(), DomainEvent.id.desc())
        .offset(skip)
        .limit(limit)
    )
    return session.exec(statement).all()


@events_router.get("/{event_id}", response_model=DomainEventRead)
def get_event(
    event_id: UUID,
    user: User = Depends(require_permissions(P.EVENTS_READ)),
    session: Session = Depends(get_session),
):
    event = session.exec(
        select(DomainEvent).where(
            DomainEvent.id == event_id, DomainEvent.distributor_id == user.distributor_id
        )
    ).first()
    if not event:
        raise NotFoundError("EVENT_NOT_FOUND", "Event not found")
    return event


# --- outbox ---------------------------------------------------------------------

@outbox_router.get("/", response_model=list[OutboxEventRead])
def list_outbox(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    status_filter: OutboxStatus | None = Query(default=None, alias="status"),
    event_type: str | None = Query(default=None, max_length=100),
    owner: User = Depends(require_permissions(P.OUTBOX_MANAGE)),
    session: Session = Depends(get_session),
):
    """Newest first. Filter status=FAILED to find events needing attention."""
    statement = select(OutboxEvent).where(OutboxEvent.distributor_id == owner.distributor_id)
    if status_filter is not None:
        statement = statement.where(OutboxEvent.status == status_filter)
    if event_type is not None:
        statement = statement.where(OutboxEvent.event_type == event_type)
    statement = (
        statement.order_by(OutboxEvent.created_at.desc(), OutboxEvent.id.desc())
        .offset(skip)
        .limit(limit)
    )
    return session.exec(statement).all()


@outbox_router.get("/{event_id}", response_model=OutboxEventRead)
def get_outbox_event(
    event_id: UUID,
    owner: User = Depends(require_permissions(P.OUTBOX_MANAGE)),
    session: Session = Depends(get_session),
):
    event = session.exec(
        select(OutboxEvent).where(
            OutboxEvent.id == event_id, OutboxEvent.distributor_id == owner.distributor_id
        )
    ).first()
    if not event:
        raise NotFoundError("OUTBOX_EVENT_NOT_FOUND", "Outbox event not found")
    return event


@outbox_router.post("/{event_id}/retry", response_model=OutboxEventRead)
def retry_outbox_event(
    event_id: UUID,
    owner: User = Depends(require_permissions(P.OUTBOX_MANAGE)),
    session: Session = Depends(get_session),
):
    """Manual recovery: re-queue a FAILED event with a fresh attempt budget. Audited."""
    return outbox_service.retry_failed(
        session, owner.distributor_id, event_id, actor=Actor.user(owner)
    )
