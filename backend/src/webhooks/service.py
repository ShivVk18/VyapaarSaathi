"""
Webhook inbox: accept fast, process later, never twice.

    ingest()          request path. Store the event once, keyed by
                      (distributor, provider, external_event_id). Cheap; no
                      business logic.
    process_event()   after the response (background task) or from the
                      worker. Resolve retailer, find or open the
                      conversation, append the message.
    process_pending() worker sweep: retries PENDING and FAILED events.

After a message is stored, the background task hands it to the AI engine
(services.inbound_service, when INBOUND_AUTO_PROCESS is on), which queues
the reply for delivery through the outbox.

Retailer identity: the distributor comes from the authenticated webhook URL
(one per distributor's WhatsApp number), never from the payload; the sender
number is normalised (libphonenumber, E.164) and must belong to exactly one
active retailer of that distributor. Unknown numbers are not turned into
retailers: the event stays FAILED (retried, so it is applied once staff add
the retailer) and staff are told once ("webhook.unknown_sender").

Idempotency:
  1. A repeated delivery of the same event hits the inbox unique key and
     is acknowledged without new work. If the stored event has not
     succeeded yet, it is scheduled again.
  2. The same provider message arriving under a different event id hits
     the messages unique key. The event is marked PROCESSED and pointed at
     the existing message.
  3. Processing takes the event row with FOR UPDATE SKIP LOCKED, so the
     background task and the worker never process one event concurrently.
"""

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from uuid import UUID, uuid4

from sqlalchemy import or_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.core.config import settings
from src.core.database import atomic
from src.integrations.phone import InvalidPhoneNumber, mask_phone, normalize_phone, stored_forms
from src.models.base import utc_now
from src.models.conversation import ConversationChannel
from src.models.distributor import Distributor
from src.models.message import Message, MessageDirection, MessageSenderType
from src.models.retailer import Retailer
from src.models.webhook_event import WebhookEvent, WebhookEventStatus
from src.services import conversation_service, inbound_service, message_service
from src.services.ai.tracing import log_event
from src.services.event_service import record_domain_event
from src.services.exceptions import InvalidInputError, NotFoundError, ServiceError
from src.webhooks.base import MESSAGE_RECEIVED, NormalizedInboundMessage, ParsedEvent


logger = logging.getLogger(__name__)

W = WebhookEventStatus

MAX_ATTEMPTS = 5
RETRYABLE = (W.PENDING, W.FAILED)

# Every inbound provider event today is a WhatsApp message.
CHANNEL = ConversationChannel.WHATSAPP


@dataclass(frozen=True)
class IngestResult:
    event_id: UUID
    created: bool
    should_process: bool


# --- ingestion (request path) -----------------------------------------------

def ingest(
    session: Session,
    distributor_id: UUID,
    provider: str,
    event: ParsedEvent,
) -> IngestResult:
    distributor = session.get(Distributor, distributor_id)
    if not distributor or not distributor.is_active:
        raise NotFoundError("DISTRIBUTOR_NOT_FOUND", "Distributor not found")

    actionable = event.event_type == MESSAGE_RECEIVED
    now = utc_now()

    with atomic(session):
        inserted_id = session.execute(
            insert(WebhookEvent)
            .values(
                id=uuid4(),
                distributor_id=distributor_id,
                provider=provider,
                external_event_id=event.external_event_id,
                event_type=event.event_type,
                status=W.PENDING if actionable else W.IGNORED,
                attempts=0,
                payload=event.payload,
                normalized=event.message.model_dump(mode="json") if event.message else None,
                processed_at=None if actionable else now,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(constraint="uq_webhook_event_provider_external_id")
            .returning(WebhookEvent.id)
        ).scalar_one_or_none()

    if inserted_id is not None:
        return IngestResult(inserted_id, created=True, should_process=actionable)

    existing = session.exec(
        select(WebhookEvent).where(
            WebhookEvent.distributor_id == distributor_id,
            WebhookEvent.provider == provider,
            WebhookEvent.external_event_id == event.external_event_id,
        )
    ).one()
    retry = existing.status in RETRYABLE and existing.attempts < MAX_ATTEMPTS
    return IngestResult(existing.id, created=False, should_process=retry)


# --- processing (after the response) ----------------------------------------

def _resolve_retailer(session: Session, distributor_id: UUID, phone: str) -> Retailer:
    try:
        e164 = normalize_phone(phone)
    except InvalidPhoneNumber:
        raise InvalidInputError("INVALID_SENDER_PHONE", "Sender phone number is not valid") from None
    matches = session.exec(
        select(Retailer).where(
            Retailer.distributor_id == distributor_id,
            Retailer.phone.in_(stored_forms(e164)),
        )
    ).all()
    active = [r for r in matches if r.is_active]
    if len(active) == 1:
        return active[0]
    if len(active) > 1:
        raise InvalidInputError("AMBIGUOUS_RETAILER_PHONE", "Several retailers match this phone")
    if matches:
        raise InvalidInputError("RETAILER_INACTIVE", "Retailer is inactive")
    raise InvalidInputError("UNKNOWN_RETAILER", "No retailer has this phone number")


def _apply(session: Session, event: WebhookEvent) -> Message:
    inbound = NormalizedInboundMessage.model_validate(event.normalized)
    retailer = _resolve_retailer(session, event.distributor_id, inbound.from_phone)
    conversation = conversation_service.get_or_create_open_conversation(
        session,
        event.distributor_id,
        retailer.id,
        CHANNEL,
        external_conversation_id=inbound.external_conversation_id,
    )
    return message_service.append_message(
        session,
        conversation,
        inbound,
        direction=MessageDirection.INBOUND,
        sender_type=MessageSenderType.RETAILER,
    )


def _existing_message_id(session: Session, event: WebhookEvent) -> UUID | None:
    external_id = (event.normalized or {}).get("external_message_id")
    return session.exec(
        select(Message.id).where(
            Message.distributor_id == event.distributor_id,
            Message.channel == CHANNEL,
            Message.external_message_id == external_id,
        )
    ).first()


def process_event(session: Session, event_id: UUID) -> WebhookEventStatus | None:
    """
    Process one event. Returns its new status, or None if it was not
    eligible (already done, out of attempts, or being processed elsewhere).
    """
    started = utc_now()
    with atomic(session):
        event = session.exec(
            select(WebhookEvent)
            .where(
                WebhookEvent.id == event_id,
                WebhookEvent.status.in_(RETRYABLE),
                WebhookEvent.attempts < MAX_ATTEMPTS,
            )
            .with_for_update(skip_locked=True)
            .execution_options(populate_existing=True)
        ).first()
        if event is None:
            return None

        event.attempts += 1
        session.add(event)

        try:
            with session.begin_nested():
                message = _apply(session, event)
            event.status, event.message_id, event.last_error = W.PROCESSED, message.id, None
        except IntegrityError as exc:
            if not message_service.is_duplicate_external_id(exc):
                raise
            # Same provider message delivered under another event id.
            event.status, event.last_error = W.PROCESSED, None
            event.message_id = _existing_message_id(session, event)
        except ServiceError as exc:
            event.status, event.last_error = W.FAILED, f"{exc.code}: {exc.message}"[:500]
            if exc.code == "UNKNOWN_RETAILER" and event.attempts == 1:
                phone = (event.normalized or {}).get("from_phone") or ""
                record_domain_event(session, event.distributor_id, "webhook.unknown_sender", "webhook_event",
                                    event.id, {"webhook_event_id": event.id, "phone_last4": mask_phone(phone)[-4:]})
        except Exception as exc:  # noqa: BLE001 - recorded, then retried by the worker
            logger.exception("Webhook event %s failed", event_id)
            event.status, event.last_error = W.FAILED, f"INTERNAL_ERROR: {type(exc).__name__}"

        event.processed_at = utc_now()
        event.updated_at = event.processed_at
        session.add(event)
        status = event.status
        log_fields = dict(
            distributor_id=event.distributor_id, webhook_event_id=event.id, provider=event.provider,
            external_message_id=(event.normalized or {}).get("external_message_id"), message_id=event.message_id,
            processing_stage="ingest", processing_status=status.value, attempt=event.attempts,
            provider_error_code=(event.last_error or "").split(":")[0] or None,
            duration_ms=int((utc_now() - started).total_seconds() * 1000),
        )
    log_event("webhook_event_processed", **log_fields)
    return status


def process_event_in_background(
    session_factory: Callable[[], AbstractContextManager[Session]],
    event_id: UUID,
) -> None:
    """
    Background-task entry point: store the message, then let the AI engine
    process it. Failures stay on the rows for the worker.
    """
    try:
        with session_factory() as session:
            status = process_event(session, event_id)
            if status == W.PROCESSED and settings.INBOUND_AUTO_PROCESS:
                row = session.exec(
                    select(WebhookEvent.distributor_id, WebhookEvent.message_id).where(WebhookEvent.id == event_id)
                ).one()
                session.rollback()
                if row.message_id is not None:
                    inbound_service.process_inbound_safely(session, row.distributor_id, row.message_id)
    except Exception:  # noqa: BLE001
        logger.exception("Background processing of webhook event %s crashed", event_id)


def process_pending(session: Session, *, limit: int = 100) -> int:
    """Retry sweep for a worker or cron job. Returns events processed."""
    event_ids = session.exec(
        select(WebhookEvent.id)
        .where(
            or_(
                WebhookEvent.status == W.PENDING,
                WebhookEvent.status == W.FAILED,
            ),
            WebhookEvent.attempts < MAX_ATTEMPTS,
        )
        .order_by(WebhookEvent.created_at)
        .limit(limit)
    ).all()
    session.rollback()  # end the read transaction before per-event ones
    return sum(1 for event_id in event_ids if process_event(session, event_id) is not None)
