"""
Messages are an append-only record of a conversation.

- Content, sender and metadata never change after insert (a database
  trigger enforces this). Only processing_status, processed_at and
  processing_error move, through set_processing_status.
- An external_message_id is accepted once per distributor and channel
  (unique constraint). The webhook path treats a repeat as already done;
  the API reports it as a 409.
- Appending a message advances conversation.last_message_at under the
  conversation's row lock.
"""

from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.core.database import atomic
from src.models.base import utc_now
from src.models.conversation import Conversation, ConversationChannel, ConversationStatus
from src.models.message import (
    Message,
    MessageDirection,
    MessageProcessingStatus,
    MessageSenderType,
)
from src.models.user import User
from src.schemas.message import MessageContent, MessageCreate
from src.services import conversation_service
from src.services.exceptions import ConflictError, NotFoundError


P = MessageProcessingStatus

DUPLICATE_EXTERNAL_ID = "uq_message_distributor_channel_external_id"

ALLOWED_PROCESSING_TRANSITIONS: dict[MessageProcessingStatus, frozenset[MessageProcessingStatus]] = {
    P.RECEIVED: frozenset({P.PROCESSING}),
    P.PROCESSING: frozenset({P.PROCESSED, P.FAILED}),
    P.FAILED: frozenset({P.PROCESSING}),  # retry
    P.PROCESSED: frozenset(),
}


def is_duplicate_external_id(exc: IntegrityError) -> bool:
    return DUPLICATE_EXTERNAL_ID in str(exc.orig)


def find_by_external_id(session: Session, conversation: Conversation, external_message_id: str) -> Message | None:
    return session.exec(
        select(Message).where(
            Message.distributor_id == conversation.distributor_id,
            Message.channel == conversation.channel,
            Message.external_message_id == external_message_id,
        )
    ).first()


def append_message(
    session: Session,
    conversation: Conversation,
    data: MessageContent,
    *,
    direction: MessageDirection,
    sender_type: MessageSenderType,
    sender_user_id: UUID | None = None,
) -> Message:
    """
    Insert a message into a conversation the caller has locked, inside the
    caller's transaction. Raises IntegrityError on a duplicate external id
    (flushed here so the caller sees it immediately).
    """
    now = utc_now()
    # Outbound messages have nothing for the inbound pipeline to process.
    outbound = direction == MessageDirection.OUTBOUND
    message = Message(
        distributor_id=conversation.distributor_id,
        conversation_id=conversation.id,
        channel=conversation.channel,
        external_message_id=data.external_message_id,
        direction=direction,
        sender_type=sender_type,
        sender_user_id=sender_user_id,
        message_type=data.message_type,
        content=data.content,
        media_url=str(data.media_url) if data.media_url else None,
        message_metadata=data.metadata.model_dump(mode="json", exclude_none=True),
        processing_status=P.PROCESSED if outbound else P.RECEIVED,
        processed_at=now if outbound else None,
        created_at=now,
    )
    session.add(message)
    session.flush()

    if conversation.last_message_at is None or conversation.last_message_at < now:
        conversation.last_message_at = now
    conversation.updated_at = now
    session.add(conversation)
    return message


def create_message(
    session: Session,
    distributor_id: UUID,
    conversation_id: UUID,
    data: MessageCreate,
    *,
    user: User,
) -> Message:
    """
    Record a message through the API.

    - Closed conversations accept no messages.
    - AI_AGENT messages are refused unless the conversation is ACTIVE, so the
      AI can never talk over a human who has taken over.
    - STAFF messages are attributed to `user`; in HANDOFF only the assignee
      or an OWNER may send them.
    """
    try:
        with atomic(session):
            conversation = conversation_service.get_conversation(
                session, distributor_id, conversation_id, lock=True
            )
            if conversation.status == ConversationStatus.CLOSED:
                raise ConflictError("CONVERSATION_CLOSED", "Conversation is closed")

            if (data.sender_type == MessageSenderType.AI_AGENT
                    and not conversation_service.ai_may_respond(conversation)):
                raise ConflictError(
                    "AI_NOT_IN_CONTROL",
                    "The AI agent cannot send messages while a human has the conversation",
                    current_status=conversation.status.value,
                    assigned_user_id=str(conversation.assigned_user_id),
                )

            sender_user_id = None
            if data.sender_type == MessageSenderType.STAFF:
                conversation_service.ensure_can_act_as_human(conversation, user)
                sender_user_id = user.id

            message = append_message(
                session, conversation, data,
                direction=data.direction,
                sender_type=data.sender_type,
                sender_user_id=sender_user_id,
            )
            if (data.sender_type == MessageSenderType.STAFF
                    and conversation.channel == ConversationChannel.WHATSAPP and message.content):
                # A staff reply in a WhatsApp conversation goes to the retailer.
                from src.models.outbound_delivery import ReplyKind
                from src.services import outbound_message_service
                outbound_message_service.queue_delivery(session, message, kind=ReplyKind.STAFF_REPLY,
                                                        idempotency_key=f"staff:{message.id}")
    except IntegrityError as exc:
        if is_duplicate_external_id(exc):
            conversation = conversation_service.get_conversation(session, distributor_id, conversation_id)
            existing = find_by_external_id(session, conversation, data.external_message_id)
            raise ConflictError(
                "DUPLICATE_EXTERNAL_MESSAGE",
                "A message with this external_message_id already exists",
                message_id=str(existing.id) if existing else None,
            ) from exc
        raise
    session.refresh(message)
    return message


def get_message(session: Session, distributor_id: UUID, message_id: UUID, *, lock: bool = False) -> Message:
    statement = select(Message).where(
        Message.id == message_id,
        Message.distributor_id == distributor_id,
    )
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    message = session.exec(statement).first()
    if not message:
        raise NotFoundError("MESSAGE_NOT_FOUND", "Message not found")
    return message


def list_messages(
    session: Session,
    distributor_id: UUID,
    conversation_id: UUID,
    *,
    skip: int,
    limit: int,
    newest_first: bool,
) -> list[Message]:
    conversation_service.get_conversation(session, distributor_id, conversation_id)
    order = (
        (Message.created_at.desc(), Message.id.desc())
        if newest_first
        else (Message.created_at, Message.id)
    )
    return list(session.exec(
        select(Message)
        .where(
            Message.conversation_id == conversation_id,
            Message.distributor_id == distributor_id,
        )
        .order_by(*order)
        .offset(skip)
        .limit(limit)
    ).all())


def set_processing_status(
    session: Session,
    distributor_id: UUID,
    message_id: UUID,
    target: MessageProcessingStatus,
    *,
    error: str | None = None,
) -> Message:
    """The only sanctioned way to change a message after it is stored."""
    with atomic(session):
        message = get_message(session, distributor_id, message_id, lock=True)
        if target not in ALLOWED_PROCESSING_TRANSITIONS[message.processing_status]:
            raise ConflictError(
                "INVALID_PROCESSING_TRANSITION",
                f"Cannot change processing status from "
                f"{message.processing_status.value} to {target.value}",
                current_status=message.processing_status.value,
            )
        message.processing_status = target
        message.processed_at = utc_now() if target in (P.PROCESSED, P.FAILED) else None
        message.processing_error = error[:500] if target == P.FAILED and error else None
        session.add(message)
    session.refresh(message)
    return message
