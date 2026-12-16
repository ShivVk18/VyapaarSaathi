"""
Domain events and the transactional outbox.

record_domain_event() adds two rows to the caller's session: the immutable
DomainEvent and an OutboxEvent with the same id. Nothing is committed here.
The caller's transaction commits both with the business change, or rolls
all three back. So an event exists if and only if the fact it describes
does, and no event is lost between a commit and a publish.

Event types are past-tense facts ("order.confirmed"), never commands.
"""

from typing import Any
from uuid import UUID, uuid4

from sqlmodel import Session

from src.core.request_context import causation_id_var, current_correlation_id, new_correlation_id
from src.models.base import utc_now
from src.models.domain_event import DomainEvent
from src.models.outbox_event import OutboxEvent
from src.services.audit_service import sanitize


def record_domain_event(
    session: Session,
    distributor_id: UUID,
    event_type: str,
    aggregate_type: str,
    aggregate_id: UUID | str,
    payload: dict[str, Any],
    *,
    correlation_id: str | None = None,
    causation_id: UUID | None = None,
) -> DomainEvent:
    now = utc_now()
    clean_payload = sanitize(payload)
    event = DomainEvent(
        id=uuid4(),
        distributor_id=distributor_id,
        event_type=event_type,
        aggregate_type=aggregate_type,
        aggregate_id=str(aggregate_id),
        payload=clean_payload,
        correlation_id=correlation_id or current_correlation_id() or new_correlation_id(),
        causation_id=causation_id or causation_id_var.get(),
        occurred_at=now,
    )
    session.add(event)
    session.add(
        OutboxEvent(
            id=event.id,
            distributor_id=distributor_id,
            event_type=event_type,
            payload=clean_payload,
            available_at=now,
            created_at=now,
        )
    )
    return event
