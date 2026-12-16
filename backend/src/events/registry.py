"""
Event handler registry.

A handler reacts to facts; it receives an EventEnvelope (the domain event,
without outbox bookkeeping) and a session whose transaction also commits
the handler's receipt. Handlers must therefore:

  - keep database effects inside that session (they commit atomically with
    the receipt, so a redelivered event will not repeat them);
  - use EventEnvelope.id as the idempotency key for anything external,
    since delivery is at-least-once;
  - raise to signal failure (the event is retried with backoff).

Register a handler class with @default_registry.register.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Any, ClassVar, Protocol
from uuid import UUID

from sqlmodel import Session

from src.models.domain_event import DomainEvent


@dataclass(frozen=True)
class EventEnvelope:
    id: UUID
    distributor_id: UUID
    event_type: str
    aggregate_type: str
    aggregate_id: str
    payload: dict[str, Any]
    correlation_id: str
    causation_id: UUID | None
    occurred_at: datetime

    @classmethod
    def from_domain_event(cls, event: DomainEvent) -> "EventEnvelope":
        return cls(
            id=event.id,
            distributor_id=event.distributor_id,
            event_type=event.event_type,
            aggregate_type=event.aggregate_type,
            aggregate_id=event.aggregate_id,
            payload=dict(event.payload),
            correlation_id=event.correlation_id,
            causation_id=event.causation_id,
            occurred_at=event.occurred_at,
        )


class EventHandler(Protocol):
    name: ClassVar[str]
    event_types: ClassVar[tuple[str, ...]]

    def handle(self, session: Session, event: EventEnvelope) -> dict[str, Any] | None:
        """Return a small JSON-compatible outcome, stored on the receipt."""


class HandlerRegistry:
    def __init__(self) -> None:
        self._by_type: dict[str, list[EventHandler]] = defaultdict(list)
        self._names: set[str] = set()

    def register(self, handler_cls: type) -> type:
        """Class decorator: instantiate and subscribe to its event_types."""
        handler = handler_cls()
        if handler.name in self._names:
            raise ValueError(f"Duplicate event handler name: {handler.name}")
        self._names.add(handler.name)
        for event_type in handler.event_types:
            self._by_type[event_type].append(handler)
        return handler_cls

    def handlers_for(self, event_type: str) -> list[EventHandler]:
        return list(self._by_type.get(event_type, ()))


default_registry = HandlerRegistry()
