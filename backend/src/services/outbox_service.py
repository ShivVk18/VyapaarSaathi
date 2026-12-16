"""
Outbox delivery: claim, run handlers, finalise. Used by
src.workers.outbox_worker; every step is its own short transaction.

Lifecycle of an OutboxEvent:

    PENDING ──claim──> PROCESSING ──all handlers ok──> PUBLISHED
       ^                   │
       │                   ├─handler failed, attempts < max──> PENDING
       │                   │      (available_at = now + exponential backoff)
       │                   ├─handler failed, attempts = max──> FAILED
       │                   └─lease expired (worker crashed)───> PENDING / FAILED
       └──────────── manual retry (OWNER) ─────────────────────── FAILED

Concurrency:
  - claim_batch() locks due PENDING rows with FOR UPDATE SKIP LOCKED, marks
    them PROCESSING with a lease (locked_at, locked_by = claim token) and
    commits. Concurrent workers skip each other's rows, and no row lock is
    held while handlers run.
  - An attempt is counted at claim time, so a poison event that crashes
    the worker still runs out of attempts.
  - finalize() only touches a row that is still PROCESSING under the same
    claim token. A worker whose lease expired and was reclaimed cannot
    overwrite the new owner's outcome.

Idempotency:
  - The outbox id is the domain event id, so an event is queued exactly once.
  - Each handler run commits together with an OutboxHandlerReceipt
    (unique per event and handler). A retried or redelivered event skips
    handlers that already succeeded. If two workers race on one handler,
    the loser's receipt insert fails and its effects roll back.
"""

import logging
import random
import re
from collections.abc import Callable, Collection
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.core.config import settings
from src.core.database import atomic
from src.core.request_context import Actor, causation_id_var, correlation_id_var
from src.events.registry import EventEnvelope, EventHandler, HandlerRegistry, default_registry
from src.models.base import utc_now
from src.models.domain_event import DomainEvent
from src.models.outbox_event import OutboxEvent, OutboxHandlerReceipt, OutboxStatus
from src.services.audit_service import audit, sanitize
from src.services.exceptions import ConflictError, NotFoundError


logger = logging.getLogger(__name__)

O = OutboxStatus

_DIGIT_RUN = re.compile(r"\d{7,}")
MAX_ERROR_LENGTH = 1000


# --- policy -------------------------------------------------------------------

def backoff_delay(
    attempts: int,
    *,
    base: float | None = None,
    cap: float | None = None,
    rng: Callable[[], float] = random.random,
) -> timedelta:
    """
    Exponential backoff with "equal jitter": the nominal delay is
    base * 2^(attempts-1), capped. The actual delay is uniformly between
    half the nominal delay and all of it, which spreads out retries.
    """
    base = settings.OUTBOX_BACKOFF_BASE_SECONDS if base is None else base
    cap = settings.OUTBOX_BACKOFF_MAX_SECONDS if cap is None else cap
    nominal = min(cap, base * 2 ** max(attempts - 1, 0))
    return timedelta(seconds=nominal / 2 + rng() * nominal / 2)


def describe_error(exc: BaseException) -> str:
    """Single-line, length-capped error text with long digit runs masked."""
    text = f"{type(exc).__name__}: {exc}"
    text = " ".join(text.split())
    text = _DIGIT_RUN.sub(lambda m: "*" * (len(m.group()) - 4) + m.group()[-4:], text)
    return text[:MAX_ERROR_LENGTH]


def _release(event: OutboxEvent) -> None:
    event.locked_at = None
    event.locked_by = None


def _schedule_retry_or_fail(event: OutboxEvent, error: str, now: datetime) -> None:
    _release(event)
    event.last_error = error
    if event.attempts >= settings.OUTBOX_MAX_ATTEMPTS:
        event.status = O.FAILED
    else:
        event.status = O.PENDING
        event.available_at = now + backoff_delay(event.attempts)


# --- worker steps ---------------------------------------------------------------

def claim_batch(
    session: Session,
    worker_id: str,
    *,
    limit: int,
    now: datetime | None = None,
    event_types: Collection[str] | None = None,
) -> list[UUID]:
    """Claim up to `limit` due events (optionally only some event types)."""
    now = now or utc_now()
    statement = select(OutboxEvent).where(
        OutboxEvent.status == O.PENDING, OutboxEvent.available_at <= now
    )
    if event_types is not None:
        statement = statement.where(OutboxEvent.event_type.in_(list(event_types)))
    with atomic(session):
        events = session.exec(
            statement
            .order_by(OutboxEvent.available_at, OutboxEvent.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).all()
        for event in events:
            event.status = O.PROCESSING
            event.locked_at = now
            event.locked_by = worker_id
            event.attempts += 1
            session.add(event)
        claimed = [event.id for event in events]
    return claimed


def recover_stale(session: Session, *, now: datetime | None = None, lease_seconds: int | None = None) -> int:
    """Return PROCESSING rows whose lease expired (crashed worker) to the queue."""
    now = now or utc_now()
    lease = settings.OUTBOX_LEASE_SECONDS if lease_seconds is None else lease_seconds
    with atomic(session):
        stale = session.exec(
            select(OutboxEvent)
            .where(
                OutboxEvent.status == O.PROCESSING,
                OutboxEvent.locked_at < now - timedelta(seconds=lease),
            )
            .with_for_update(skip_locked=True)
        ).all()
        for event in stale:
            logger.warning("Outbox event %s: lease of %s expired", event.id, event.locked_by)
            _schedule_retry_or_fail(
                event, f"LEASE_EXPIRED: worker {event.locked_by} did not finish within {lease}s", now
            )
            session.add(event)
        count = len(stale)
    return count


def _run_handler(session: Session, handler: EventHandler, envelope: EventEnvelope) -> None:
    receipt_exists = session.exec(
        select(OutboxHandlerReceipt.id).where(
            OutboxHandlerReceipt.event_id == envelope.id,
            OutboxHandlerReceipt.handler_name == handler.name,
        )
    ).first()
    if receipt_exists:
        session.rollback()
        return

    # Anything the handler records inherits this event's correlation and
    # names it as the cause.
    correlation_token = correlation_id_var.set(envelope.correlation_id)
    causation_token = causation_id_var.set(envelope.id)
    try:
        with atomic(session):
            result = handler.handle(session, envelope)
            session.add(OutboxHandlerReceipt(
                event_id=envelope.id,
                distributor_id=envelope.distributor_id,
                handler_name=handler.name,
                result=sanitize(result) if result is not None else None,
            ))
    except IntegrityError as exc:
        if "uq_outbox_receipt_event_handler" not in str(exc.orig):
            raise
        # Another worker completed this handler first; its effects stand.
    finally:
        correlation_id_var.reset(correlation_token)
        causation_id_var.reset(causation_token)


def finalize(
    session: Session, event_id: UUID, worker_id: str, error: str | None, *, now: datetime | None = None
) -> OutboxStatus | None:
    now = now or utc_now()
    with atomic(session):
        event = session.exec(
            select(OutboxEvent)
            .where(
                OutboxEvent.id == event_id,
                OutboxEvent.status == O.PROCESSING,
                OutboxEvent.locked_by == worker_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()
        if event is None:
            logger.warning("Outbox event %s: lease lost before finalising", event_id)
            return None

        if error is None:
            _release(event)
            event.status = O.PUBLISHED
            event.published_at = now
            event.last_error = None
        else:
            _schedule_retry_or_fail(event, error, now)
        session.add(event)
        status = event.status
    return status


def process_claimed(
    session: Session,
    event_id: UUID,
    worker_id: str,
    *,
    registry: HandlerRegistry = default_registry,
) -> OutboxStatus | None:
    """Run every handler for one claimed event, then finalise it."""
    owned = session.exec(
        select(OutboxEvent.id).where(
            OutboxEvent.id == event_id,
            OutboxEvent.status == O.PROCESSING,
            OutboxEvent.locked_by == worker_id,
        )
    ).first()
    domain_event = session.get(DomainEvent, event_id) if owned else None
    envelope = EventEnvelope.from_domain_event(domain_event) if domain_event else None
    session.rollback()  # end the read; each handler runs in its own transaction
    if envelope is None:
        return None

    error = None
    for handler in registry.handlers_for(envelope.event_type):
        try:
            _run_handler(session, handler, envelope)
        except Exception as exc:  # noqa: BLE001 - recorded on the event and retried
            session.rollback()
            logger.exception("Handler %s failed for event %s", handler.name, event_id)
            error = f"{handler.name}: {describe_error(exc)}"[:MAX_ERROR_LENGTH]
            break
    return finalize(session, event_id, worker_id, error)


# --- manual recovery ------------------------------------------------------------

def retry_failed(session: Session, distributor_id: UUID, event_id: UUID, *, actor: Actor) -> OutboxEvent:
    """Re-queue a FAILED event with a fresh attempt budget (administrators only)."""
    with atomic(session):
        event = session.exec(
            select(OutboxEvent)
            .where(OutboxEvent.id == event_id, OutboxEvent.distributor_id == distributor_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).first()
        if event is None:
            raise NotFoundError("OUTBOX_EVENT_NOT_FOUND", "Outbox event not found")
        if event.status != O.FAILED:
            raise ConflictError(
                "OUTBOX_EVENT_NOT_FAILED",
                f"Only FAILED events can be retried, not {event.status.value}",
                current_status=event.status.value,
            )
        previous_attempts = event.attempts
        event.status = O.PENDING
        event.attempts = 0
        event.available_at = utc_now()
        session.add(event)
        audit(session, actor, distributor_id, "outbox.retried", "outbox_event", event.id,
              old_values={"status": O.FAILED, "attempts": previous_attempts},
              new_values={"status": O.PENDING, "attempts": 0},
              description=event.last_error)
    session.refresh(event)
    return event
