"""
Incoming WhatsApp messages from Kipps.AI, by polling.

Kipps.AI documents no outbound webhook (see webhook.py), so poll_once() reads
the agent's conversations and puts every new customer message into the webhook
inbox, as a webhook delivery would. From there nothing is Kipps-specific:
retailer lookup, duplicates, the AI engine and retries are webhooks.service.

  - Tenant: the configured distributor, never the payload. For an agent that
    several distributors share, services.shared_number_service decides. Conversations of
    any other agent are dropped, in case Kipps ignores the filter.
  - Only role "user" is a customer; the agent's own replies are skipped.
  - Each Kipps message id is stored once, so polling repeatedly is harmless.
  - A message too old when first seen, or not valid, is stored as IGNORED.
  - Message text and phone numbers are never logged.
"""

import logging
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from pydantic import ValidationError
from sqlmodel import Session, select

from src.core.config import settings
from src.integrations.kipps.client import KippsClient
from src.integrations.kipps.schemas import AgentConversation, ConversationMessage
from src.integrations.messaging import ProviderError
from src.models.base import utc_now
from src.models.message import MessageType
from src.models.webhook_event import WebhookEvent
from src.services import shared_number_service
from src.webhooks import service
from src.webhooks.base import MESSAGE_RECEIVED, NormalizedInboundMessage, ParsedEvent

logger = logging.getLogger(__name__)

PROVIDER = "kipps"
TOO_OLD = "message.too_old"
INVALID = "message.invalid"
MAX_PAGES = 10


@dataclass
class PollResult:
    accepted: int = 0  # new messages handed to the sales flow
    ignored: int = 0   # new, but too old or not valid
    malformed: int = 0  # entries that do not have the expected shape
    failed: int = 0    # could not be stored; tried again at the next poll


def _event_id(message: ConversationMessage) -> str:
    return f"kipps-{message.id}"


def _fetch(client: KippsClient, agent_uuid: UUID, result: PollResult) -> dict[str, tuple[str, ConversationMessage]]:
    """Customer messages of the agent, by event id, with the sender's number."""
    found: dict[str, tuple[str, ConversationMessage]] = {}
    for page_number in range(1, MAX_PAGES + 1):
        page = client.list_conversations(str(agent_uuid), page=page_number)
        for raw in page.results:
            try:
                conversation = AgentConversation.model_validate(raw)
            except ValidationError:
                result.malformed += 1
                continue
            if conversation.whatsapp_agent_uuid != agent_uuid:
                continue
            for raw_message in conversation.messages:
                try:
                    message = ConversationMessage.model_validate(raw_message)
                except ValidationError:
                    result.malformed += 1
                    continue
                if message.role == "user":
                    found[_event_id(message)] = (conversation.phone_number, message)
        if not page.next:
            return found
    logger.warning("Kipps has more than %d pages of conversations; the rest were not read", MAX_PAGES)
    return found


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value


def _to_event(phone: str, message: ConversationMessage, oldest: datetime) -> ParsedEvent:
    sent_at = _utc(message.created_at)
    content = (message.content or "").replace("\x00", "").strip() or None  # PostgreSQL stores no NUL
    if message.images:
        kind = MessageType.IMAGE
    elif message.s3_media_url or not content:
        kind = MessageType.UNKNOWN  # the media kind is undocumented: a person looks at it
    else:
        kind = MessageType.TEXT
    digits = phone.strip().replace("\x00", "").lstrip("+")
    payload = {"id": message.id, "phone_number": digits, "content": content, "message_type": kind.value,
               "media_url": message.s3_media_url, "created_at": sent_at.isoformat()}
    event_id = _event_id(message)
    if sent_at < oldest:
        return ParsedEvent(event_id, TOO_OLD, None, payload)
    try:
        normalized = NormalizedInboundMessage.model_validate({
            "external_message_id": event_id,
            "from_phone": f"+{digits}",  # always includes the country code
            "message_type": kind,
            "content": content,
            "media_url": message.s3_media_url or None,
            "metadata": {"provider_timestamp": sent_at},
        })
    except ValidationError:
        return ParsedEvent(event_id, INVALID, None, payload)
    return ParsedEvent(event_id, MESSAGE_RECEIVED, normalized, payload)


def _known(session: Session, distributor_ids: Sequence[UUID], agent_uuid: UUID, event_ids: list[str]) -> set[str]:
    known = set(session.exec(
        select(WebhookEvent.external_event_id).where(
            WebhookEvent.distributor_id.in_(distributor_ids),
            WebhookEvent.provider == PROVIDER,
            WebhookEvent.external_event_id.in_(event_ids),
        )
    ).all())
    # Also for an agent that was shared before: those messages were for somebody.
    known |= shared_number_service.known_events(session, agent_uuid, event_ids)
    session.rollback()
    return known


def _route(session: Session, agent_uuid: UUID, distributor_ids: Sequence[UUID], phone: str, event: ParsedEvent,
           now: datetime | None) -> shared_number_service.Delivery | None:
    """Committed here if there is nothing to store; otherwise together with the stored message."""
    try:
        delivery = shared_number_service.route(session, agent_uuid, distributor_ids, f"+{phone.strip().lstrip('+')}",
                                               event, now=now)
        if delivery is None:
            session.commit()
        return delivery
    except BaseException:
        session.rollback()
        raise


def poll_once(
    session_factory: Callable[[], AbstractContextManager[Session]],
    client: KippsClient,
    *,
    distributor_id: UUID | None,
    agent_uuid: UUID,
    shared_by: Sequence[UUID] = (),
    now: datetime | None = None,
) -> PollResult:
    """
    Read Kipps once. Raises ProviderError if Kipps cannot be read. `shared_by`:
    the distributors of a shared agent; distributor_id is then not used.
    """
    result = PollResult()
    found = _fetch(client, agent_uuid, result)
    if found:
        with session_factory() as session:
            for event_id in _known(session, shared_by or [distributor_id], agent_uuid, list(found)):
                del found[event_id]
    oldest = (now or utc_now()) - timedelta(minutes=settings.KIPPS_POLL_MAX_AGE_MINUTES)

    # Oldest first: "10 peti Coke ka rate?" must be applied before "haan".
    for phone, message in sorted(found.values(), key=lambda item: item[1].id):
        try:
            event = _to_event(phone, message, oldest)
            with session_factory() as session:
                if shared_by:
                    delivery = _route(session, agent_uuid, shared_by, phone, event, now)
                    if delivery is None:
                        result.accepted += event.message is not None
                        result.ignored += event.message is None
                        continue
                    stored = service.ingest(session, delivery.distributor_id, PROVIDER, delivery.event)
                else:
                    stored = service.ingest(session, distributor_id, PROVIDER, event)
        except ProviderError:  # the question could not be sent: the poller backs off and tries again
            raise
        except Exception as exc:  # noqa: BLE001 - one message must not hold up the others
            logger.error("Kipps message %d could not be stored: %s", message.id, type(exc).__name__)
            result.failed += 1
            continue
        if not stored.created:
            continue  # another poller stored it first
        if stored.should_process:
            result.accepted += 1
            # Never raises. What fails here is retried by src.webhooks.worker.
            service.process_event_in_background(session_factory, stored.event_id)
        else:
            result.ignored += 1
            logger.warning("Kipps message %d not processed: %s", message.id, event.event_type)
    if result.malformed:
        logger.warning("%d Kipps entries did not have the expected shape", result.malformed)
    return result
