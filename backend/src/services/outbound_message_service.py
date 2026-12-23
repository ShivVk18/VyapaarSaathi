"""
Outgoing WhatsApp messages: store, queue, deliver.

    queue_reply()     inside the caller's transaction: append an OUTBOUND
                      message, an OutboundDelivery row and a
                      "message.outbound_queued" domain event (-> outbox).
                      The idempotency key is unique per tenant, so queueing
                      the same reply twice returns the first one.
    deliver()         run by the outbox worker (OutboundDeliveryHandler):
                      send through the configured MessagingProvider.

Delivery is at-least-once, not exactly-once:
  - a delivery marked SENT is never sent again (checked under a row lock);
  - retryable provider errors (timeout, 429, 5xx) are raised so the outbox
    retries with exponential backoff; the last attempt marks it FAILED;
  - non-retryable errors (auth, validation) mark it FAILED at once;
  - if the provider accepts a message and the commit then fails, the retry
    sends it again. Kipps.AI documents no idempotency key to prevent that.

An AI reply is not sent if a person took the conversation over after it
was queued (SKIPPED); the handoff notice itself is always sent. Retailers
only ever receive the stored text: errors and stack traces stay in
last_error, which holds a code and a short message.
"""

import time
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.core.config import settings
from src.core.request_context import AI_AGENT_ACTOR, SYSTEM_ACTOR, current_correlation_id
from src.events.registry import EventEnvelope, default_registry
from src.integrations.messaging import MessagingProvider, ProviderError, UnsupportedByProvider
from src.integrations.phone import InvalidPhoneNumber, normalize_phone
from src.integrations.kipps.adapter import KippsMessagingProvider
from src.integrations.registry import get_messaging_provider
from src.models.base import utc_now
from src.models.conversation import Conversation, ConversationChannel, ConversationStatus
from src.models.message import Message, MessageDirection, MessageSenderType
from src.models.outbound_delivery import DeliveryStatus, OutboundDelivery, ReplyKind
from src.models.outbox_event import OutboxEvent
from src.models.retailer import Retailer
from src.schemas.message import MessageContent
from src.services import conversation_service, message_service, whatsapp_channel_service
from src.services.ai.tracing import log_event
from src.services.audit_service import audit
from src.services.event_service import record_domain_event

D = DeliveryStatus
QUEUED_EVENT = "message.outbound_queued"
# Final outcome of a delivery whose result changes a business record.
FINISHED_EVENT = "message.delivery_finished"
TRACKED_KINDS = frozenset({ReplyKind.QUOTATION, ReplyKind.QUOTATION_FOLLOWUP})
TERMINAL = frozenset({D.SENT, D.FAILED, D.UNSUPPORTED, D.NOT_SENT, D.SKIPPED})


class RetryableDeliveryError(Exception):
    """Raised to make the outbox retry the delivery later."""


def find_by_key(session: Session, distributor_id: UUID, idempotency_key: str) -> OutboundDelivery | None:
    return session.exec(
        select(OutboundDelivery).where(
            OutboundDelivery.distributor_id == distributor_id,
            OutboundDelivery.idempotency_key == idempotency_key,
        )
    ).first()


def queue_delivery(session: Session, message: Message, *, kind: ReplyKind, idempotency_key: str,
                   template_name: str | None = None,
                   template_parameters: list[str] | None = None) -> OutboundDelivery:
    """Queue an already stored OUTBOUND message for sending (caller's transaction)."""
    if message.direction != MessageDirection.OUTBOUND:
        raise ValueError("only outbound messages are delivered")
    existing = find_by_key(session, message.distributor_id, idempotency_key)
    if existing is not None:
        return existing
    delivery = OutboundDelivery(
        distributor_id=message.distributor_id, conversation_id=message.conversation_id, message_id=message.id,
        idempotency_key=idempotency_key, kind=kind, provider=get_messaging_provider().name,
        template_name=template_name, template_parameters=template_parameters if template_name else None,
    )
    session.add(delivery)
    session.flush()
    record_domain_event(session, message.distributor_id, QUEUED_EVENT, "message", message.id, {
        "delivery_id": delivery.id, "message_id": message.id, "conversation_id": message.conversation_id,
        "kind": kind.value,
    })
    return delivery


def queue_reply(
    session: Session,
    conversation: Conversation,
    *,
    text: str,
    kind: ReplyKind,
    idempotency_key: str,
    sender_type: MessageSenderType = MessageSenderType.AI_AGENT,
    template_name: str | None = None,
    template_parameters: list[str] | None = None,
) -> OutboundDelivery | None:
    """
    Store and queue a reply in a conversation the caller has locked. Returns
    the existing delivery for a repeated key. Only WhatsApp conversations
    are delivered; others return None. An approved template with the same
    content is used when the provider cannot send free text.
    """
    if conversation.channel != ConversationChannel.WHATSAPP or not text:
        return None
    existing = find_by_key(session, conversation.distributor_id, idempotency_key)
    if existing is not None:
        return existing
    if template_name is None and kind in HELP_KINDS and sends_templates_only():
        template_name, template_parameters = _help_template(session, conversation)
    message = message_service.append_message(
        session, conversation, MessageContent(content=text[:4096]),
        direction=MessageDirection.OUTBOUND, sender_type=sender_type,
    )
    return queue_delivery(session, message, kind=kind, idempotency_key=idempotency_key,
                          template_name=template_name, template_parameters=template_parameters)


# --- delivery (outbox worker) ----------------------------------------------------------

def _finish(session: Session, delivery: OutboundDelivery, status: DeliveryStatus, *, error: str | None = None,
            external_id: str | None = None, provider_status: str | None = None) -> None:
    now = utc_now()
    delivery.status, delivery.updated_at = status, now
    delivery.last_error = error[:500] if error else None
    if status == D.SENT:
        delivery.sent_at, delivery.external_message_id, delivery.provider_status = now, external_id, provider_status
    session.add(delivery)
    actor = AI_AGENT_ACTOR if delivery.kind != ReplyKind.STAFF_REPLY else SYSTEM_ACTOR
    audit(session, actor, delivery.distributor_id, f"message.delivery_{status.value.lower()}", "message",
          delivery.message_id, new_values={"delivery_id": delivery.id, "provider": delivery.provider,
                                           "kind": delivery.kind, "attempts": delivery.attempts,
                                           "error_code": (error or "").split(":")[0] or None})
    if delivery.kind in TRACKED_KINDS:
        record_domain_event(session, delivery.distributor_id, FINISHED_EVENT, "outbound_delivery", delivery.id, {
            "delivery_id": delivery.id, "kind": delivery.kind, "status": status,
            "error_code": (error or "").split(":")[0] or None,
        })


def _provider_for(session: Session, distributor_id: UUID) -> MessagingProvider:
    """Real messages leave through the distributor's own WhatsApp agent, never another's."""
    return provider_for_agent(whatsapp_channel_service.agent_of(session, distributor_id))


# Replies that only ask the retailer to try again: sent as the help template when free text cannot be.
HELP_KINDS = frozenset({ReplyKind.CLARIFICATION, ReplyKind.FALLBACK, ReplyKind.TEXT})


def _help_template(session: Session, conversation: Conversation) -> tuple[str | None, list[str] | None]:
    """The help template and its values in the retailer's language, or (None, None) if none is set."""
    from src.models.distributor import Distributor
    from src.services import notification_service, quotation_texts

    retailer = session.get(Retailer, conversation.retailer_id)
    distributor = session.get(Distributor, conversation.distributor_id)
    if retailer is None or distributor is None:
        return None, None
    language = notification_service.message_language(
        retailer, notification_service.get_settings(session, conversation.distributor_id))
    template = settings.whatsapp_template("HELP", language.value)
    if not template:
        return None, None
    business = getattr(distributor, "business_name", None) or distributor.name
    return template, quotation_texts.template_values(retailer.name[:100], business[:100])


def sends_templates_only() -> bool:
    """
    The configured provider reaches the retailer only with approved templates
    (Kipps.AI): a free-text reply would be stored but never delivered.
    """
    provider = get_messaging_provider()
    return provider.name != "none" and not provider.supports_text


def provider_for_agent(agent_uuid: UUID | None) -> MessagingProvider:
    provider = get_messaging_provider()
    return provider.for_agent(agent_uuid) if isinstance(provider, KippsMessagingProvider) else provider


def deliver(session: Session, delivery_id: UUID, *, provider: MessagingProvider | None = None,
            outbox_attempt: int = 1) -> DeliveryStatus:
    """Send one queued message. Runs inside the caller's transaction (the outbox handler's)."""
    started = time.monotonic()
    delivery = session.get(OutboundDelivery, delivery_id, with_for_update=True, populate_existing=True)
    if delivery is None:
        raise LookupError(f"delivery {delivery_id} not found")
    if delivery.status in TERMINAL:
        return delivery.status

    message = session.get(Message, delivery.message_id)
    conversation = session.get(Conversation, delivery.conversation_id)
    retailer = session.get(Retailer, conversation.retailer_id)
    provider = provider or _provider_for(session, delivery.distributor_id)
    delivery.attempts = max(delivery.attempts + 1, outbox_attempt)
    log_fields: dict[str, Any] = dict(
        correlation_id=current_correlation_id(), distributor_id=delivery.distributor_id, conversation_id=delivery.conversation_id,
        message_id=delivery.message_id, retailer_id=conversation.retailer_id, delivery_id=delivery.id,
        provider=provider.name, kind=delivery.kind.value, attempt=delivery.attempts, processing_stage="deliver",
    )

    def done(status: DeliveryStatus, **kw: Any) -> DeliveryStatus:
        _finish(session, delivery, status, **kw)
        log_event("outbound_delivery", **log_fields, processing_status=status.value,
                  provider_error_code=(kw.get("error") or "").split(":")[0] or None,
                  external_message_id=kw.get("external_id"),
                  duration_ms=int((time.monotonic() - started) * 1000))
        return status

    ai_message = message.sender_type == MessageSenderType.AI_AGENT
    if conversation.status == ConversationStatus.CLOSED or (
            ai_message and delivery.kind != ReplyKind.HANDOFF_NOTICE
            and not conversation_service.ai_may_respond(conversation)):
        return done(D.SKIPPED, error=f"CONVERSATION_{conversation.status.value}: a person has the conversation")
    try:
        to_phone = normalize_phone(retailer.phone)
    except InvalidPhoneNumber:
        return done(D.FAILED, error="INVALID_RECIPIENT: retailer phone is not a valid number")

    try:
        if delivery.template_name and not provider.supports_text and provider.name != "none":
            result = provider.send_template(
                to_phone=to_phone, template_name=delivery.template_name,
                parameters=delivery.template_parameters or [], idempotency_key=str(delivery.id))
        else:
            result = provider.send_text(to_phone=to_phone, text=message.content or "",
                                        idempotency_key=str(delivery.id))
    except UnsupportedByProvider as exc:
        return done(D.NOT_SENT if provider.name == "none" else D.UNSUPPORTED, error=f"UNSUPPORTED: {exc}")
    except ProviderError as exc:
        error = f"{exc.code}: {exc.message}"
        if exc.retryable and outbox_attempt < settings.OUTBOX_MAX_ATTEMPTS:
            log_event("outbound_delivery", **log_fields, processing_status="RETRY", provider_error_code=exc.code,
                      duration_ms=int((time.monotonic() - started) * 1000))
            raise RetryableDeliveryError(error) from None
        return done(D.FAILED, error=error if not exc.retryable else f"RETRIES_EXHAUSTED: {error}")
    return done(D.SENT, external_id=result.external_message_id, provider_status=result.provider_status)


@default_registry.register
class OutboundDeliveryHandler:
    name = "whatsapp_outbound_delivery"
    event_types = (QUEUED_EVENT,)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        outbox = session.get(OutboxEvent, event.id)
        attempt = outbox.attempts if outbox is not None else 1
        status = deliver(session, UUID(str(event.payload["delivery_id"])), outbox_attempt=attempt)
        return {"status": status.value}


def is_duplicate_key(exc: IntegrityError) -> bool:
    return "uq_outbound_delivery_idempotency" in str(exc.orig)
