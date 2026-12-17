"""
Conversation lifecycle, assignment and human handoff.

Status model:
    ACTIVE   the AI agent handles the conversation (a staff member may be
             assigned to keep an eye on it).
    HANDOFF  a human is in control. An assignee is required, and the AI
             agent must not reply (see ai_may_respond).
    NEEDS_HUMAN
             the AI agent escalated and stopped (unclear or disputed order,
             repeated failures, a request it must not handle). No assignee
             is required; staff take over (handoff) or return it to the AI.
    CLOSED   terminal. History is kept; the retailer's next inbound message
             opens a new conversation.

Transitions:
    ACTIVE      -> HANDOFF (handoff), NEEDS_HUMAN (escalate_to_human, AI only), CLOSED (close)
    NEEDS_HUMAN -> HANDOFF (handoff), ACTIVE (resume_ai), CLOSED (close)
    HANDOFF     -> ACTIVE (resume_ai), CLOSED (close)

The AI acts only in ACTIVE, so once it escalates it cannot override what
staff decide; only a person returns the conversation to the AI.

Only the assignee or a user with conversations:manage (OWNER) may act on a
conversation in HANDOFF: resume
the AI, close it, reassign it or send STAFF messages. This rule is how a human
takeover is protected from being silently overridden.

Every status or assignment change writes a ConversationEvent in the same
transaction. Public functions that write run as a single transaction.

Lock order: conversation row first, then anything else.
"""

from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.core.database import atomic
from src.core.request_context import AI_AGENT_ACTOR, Actor
from src.models.base import utc_now
from src.models.conversation import (
    Conversation,
    ConversationChannel,
    ConversationEvent,
    ConversationEventType,
    ConversationStatus,
)
from src.models.retailer import Retailer
from src.core.permissions import Permission, has_permission
from src.models.user import User
from src.services.audit_service import audit
from src.services.event_service import record_domain_event
from src.services.exceptions import (
    ConflictError,
    InvalidInputError,
    NotFoundError,
    PermissionDeniedError,
)


S = ConversationStatus
E = ConversationEventType

OPEN_CONVERSATION_EXISTS = "uq_conversation_open_per_retailer"
EXTERNAL_ID_TAKEN = "uq_conversation_open_external_id"


# --- helpers ----------------------------------------------------------------

def ai_may_respond(conversation: Conversation) -> bool:
    """The AI agent may send messages only while the conversation is ACTIVE."""
    return conversation.status == S.ACTIVE


def get_conversation(
    session: Session, distributor_id: UUID, conversation_id: UUID, *, lock: bool = False
) -> Conversation:
    statement = select(Conversation).where(
        Conversation.id == conversation_id,
        Conversation.distributor_id == distributor_id,
    )
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    conversation = session.exec(statement).first()
    if not conversation:
        raise NotFoundError("CONVERSATION_NOT_FOUND", "Conversation not found")
    return conversation


def _ensure_open(conversation: Conversation) -> None:
    if conversation.status == S.CLOSED:
        raise ConflictError(
            "CONVERSATION_CLOSED",
            "Conversation is closed",
            current_status=conversation.status.value,
        )


def ensure_can_act_as_human(conversation: Conversation, user: User) -> None:
    """In HANDOFF, only the assignee or a manager may act for the human side."""
    if (
        conversation.status == S.HANDOFF
        and conversation.assigned_user_id != user.id
        and not has_permission(user, Permission.CONVERSATIONS_MANAGE)
    ):
        raise PermissionDeniedError(
            "CONVERSATION_ASSIGNED_TO_OTHER",
            "Conversation is handed off to another staff member",
            assigned_user_id=str(conversation.assigned_user_id),
        )


def _assignable_user(session: Session, distributor_id: UUID, user_id: UUID) -> User:
    user = session.get(User, user_id)
    if not user or user.distributor_id != distributor_id or not user.is_active:
        raise InvalidInputError("USER_NOT_FOUND", "User not found or inactive")
    return user


def _record_event(
    session: Session,
    conversation: Conversation,
    event_type: ConversationEventType,
    *,
    actor: User | None,
    from_status: ConversationStatus | None,
    from_assigned_user_id: UUID | None,
    reason: str | None = None,
) -> None:
    session.add(
        ConversationEvent(
            distributor_id=conversation.distributor_id,
            conversation_id=conversation.id,
            event_type=event_type,
            actor_user_id=actor.id if actor else None,
            from_status=from_status,
            to_status=conversation.status,
            from_assigned_user_id=from_assigned_user_id,
            to_assigned_user_id=conversation.assigned_user_id,
            reason=reason,
        )
    )


def _touch(session: Session, conversation: Conversation) -> None:
    conversation.updated_at = utc_now()
    session.add(conversation)


def _raise_for_conflict(exc: IntegrityError, session: Session, distributor_id: UUID,
                        retailer_id: UUID | None, channel: ConversationChannel) -> None:
    message = str(exc.orig)
    if OPEN_CONVERSATION_EXISTS in message and retailer_id is not None:
        existing = find_open_conversation(session, distributor_id, retailer_id, channel)
        raise ConflictError(
            "OPEN_CONVERSATION_EXISTS",
            "Retailer already has an open conversation on this channel",
            conversation_id=str(existing.id) if existing else None,
        ) from exc
    if EXTERNAL_ID_TAKEN in message:
        raise ConflictError(
            "EXTERNAL_CONVERSATION_ID_TAKEN",
            "Another open conversation already uses this external_conversation_id",
        ) from exc


def find_open_conversation(
    session: Session,
    distributor_id: UUID,
    retailer_id: UUID,
    channel: ConversationChannel,
    *,
    lock: bool = False,
) -> Conversation | None:
    statement = select(Conversation).where(
        Conversation.distributor_id == distributor_id,
        Conversation.retailer_id == retailer_id,
        Conversation.channel == channel,
        Conversation.status != S.CLOSED,
    )
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return session.exec(statement).first()


def _new_conversation(
    session: Session,
    distributor_id: UUID,
    retailer_id: UUID,
    channel: ConversationChannel,
    external_conversation_id: str | None,
    actor: User | None,
) -> Conversation:
    conversation = Conversation(
        distributor_id=distributor_id,
        retailer_id=retailer_id,
        channel=channel,
        external_conversation_id=external_conversation_id,
    )
    session.add(conversation)
    session.flush()
    _record_event(session, conversation, E.CREATED, actor=actor,
                  from_status=None, from_assigned_user_id=None)
    return conversation


def _active_retailer(session: Session, distributor_id: UUID, retailer_id: UUID) -> Retailer:
    retailer = session.get(Retailer, retailer_id)
    if not retailer or retailer.distributor_id != distributor_id:
        raise InvalidInputError("RETAILER_NOT_FOUND", "Retailer not found")
    if not retailer.is_active:
        raise InvalidInputError("RETAILER_INACTIVE", "Retailer is inactive")
    return retailer


# --- public API -------------------------------------------------------------

def create_conversation(
    session: Session,
    distributor_id: UUID,
    *,
    retailer_id: UUID,
    channel: ConversationChannel,
    external_conversation_id: str | None,
    actor: User,
) -> Conversation:
    try:
        with atomic(session):
            _active_retailer(session, distributor_id, retailer_id)
            conversation = _new_conversation(
                session, distributor_id, retailer_id, channel, external_conversation_id, actor
            )
    except IntegrityError as exc:
        _raise_for_conflict(exc, session, distributor_id, retailer_id, channel)
        raise
    session.refresh(conversation)
    return conversation


def get_or_create_open_conversation(
    session: Session,
    distributor_id: UUID,
    retailer_id: UUID,
    channel: ConversationChannel,
    *,
    external_conversation_id: str | None = None,
) -> Conversation:
    """
    The retailer's open conversation on `channel`, locked, creating one if
    needed. Runs inside the caller's transaction. A concurrent creator is
    resolved by the partial unique index: the loser re-reads the winner's row.
    """
    _active_retailer(session, distributor_id, retailer_id)

    conversation = find_open_conversation(session, distributor_id, retailer_id, channel, lock=True)
    if conversation is None:
        try:
            with session.begin_nested():
                conversation = _new_conversation(
                    session, distributor_id, retailer_id, channel,
                    external_conversation_id, actor=None,
                )
        except IntegrityError as exc:
            if OPEN_CONVERSATION_EXISTS not in str(exc.orig):
                raise
            conversation = find_open_conversation(
                session, distributor_id, retailer_id, channel, lock=True
            )
            if conversation is None:  # closed again in between; let the caller retry
                raise
    elif external_conversation_id and conversation.external_conversation_id is None:
        conversation.external_conversation_id = external_conversation_id
        _touch(session, conversation)
    return conversation


def update_conversation(
    session: Session,
    distributor_id: UUID,
    conversation_id: UUID,
    *,
    external_conversation_id: str | None,
) -> Conversation:
    try:
        with atomic(session):
            conversation = get_conversation(session, distributor_id, conversation_id, lock=True)
            _ensure_open(conversation)
            conversation.external_conversation_id = external_conversation_id
            _touch(session, conversation)
    except IntegrityError as exc:
        _raise_for_conflict(exc, session, distributor_id, None, ConversationChannel.WHATSAPP)
        raise
    session.refresh(conversation)
    return conversation


def assign(
    session: Session,
    distributor_id: UUID,
    conversation_id: UUID,
    *,
    assignee_id: UUID | None,
    actor: User,
    reason: str | None,
) -> Conversation:
    """
    With conversations:manage (OWNER): assign to any active user of the
    distributor, or unassign. Otherwise (STAFF): only assign the conversation
    to yourself, or unassign yourself. A conversation in HANDOFF cannot be left unassigned.
    """
    with atomic(session):
        conversation = get_conversation(session, distributor_id, conversation_id, lock=True)
        _ensure_open(conversation)
        ensure_can_act_as_human(conversation, actor)

        if not has_permission(actor, Permission.CONVERSATIONS_MANAGE):
            claiming_self = assignee_id == actor.id
            releasing_self = assignee_id is None and conversation.assigned_user_id == actor.id
            if not (claiming_self or releasing_self):
                raise PermissionDeniedError(
                    "PERMISSION_DENIED",
                    "You can only assign conversations to yourself",
                    required_permissions=[Permission.CONVERSATIONS_MANAGE.value],
                )

        if assignee_id is None and conversation.status == S.HANDOFF:
            raise ConflictError(
                "HANDOFF_REQUIRES_ASSIGNEE",
                "A handed-off conversation must stay assigned; resume AI or close it instead",
            )
        if assignee_id is not None:
            _assignable_user(session, distributor_id, assignee_id)

        if assignee_id == conversation.assigned_user_id:
            return conversation  # no change, nothing to audit

        previous = conversation.assigned_user_id
        conversation.assigned_user_id = assignee_id
        _touch(session, conversation)
        _record_event(
            session, conversation,
            E.ASSIGNED if assignee_id else E.UNASSIGNED,
            actor=actor, from_status=conversation.status,
            from_assigned_user_id=previous, reason=reason,
        )
        audit(session, Actor.user(actor), distributor_id,
              "conversation.assigned" if assignee_id else "conversation.unassigned",
              "conversation", conversation.id,
              old_values={"assigned_user_id": previous},
              new_values={"assigned_user_id": assignee_id}, description=reason)
    session.refresh(conversation)
    return conversation


def handoff(
    session: Session,
    distributor_id: UUID,
    conversation_id: UUID,
    *,
    reason: str,
    assignee_id: UUID | None,
    actor: User,
) -> Conversation:
    """ACTIVE -> HANDOFF, assigned to `assignee_id` (default: the actor)."""
    with atomic(session):
        conversation = get_conversation(session, distributor_id, conversation_id, lock=True)
        _ensure_open(conversation)
        if conversation.status == S.HANDOFF:
            raise ConflictError(
                "ALREADY_HANDED_OFF",
                "Conversation is already handed off; use /assign to transfer it",
                assigned_user_id=str(conversation.assigned_user_id),
            )

        assignee = _assignable_user(session, distributor_id, assignee_id or actor.id)

        previous_status, previous_assignee = conversation.status, conversation.assigned_user_id
        conversation.status = S.HANDOFF
        conversation.assigned_user_id = assignee.id
        _touch(session, conversation)
        _record_event(
            session, conversation, E.HANDOFF, actor=actor,
            from_status=previous_status, from_assigned_user_id=previous_assignee,
            reason=reason,
        )
        audit(session, Actor.user(actor), distributor_id, "conversation.handoff_initiated",
              "conversation", conversation.id,
              old_values={"status": previous_status, "assigned_user_id": previous_assignee},
              new_values={"status": conversation.status, "assigned_user_id": assignee.id},
              description=reason)
        record_domain_event(session, distributor_id, "conversation.handoff_requested",
                            "conversation", conversation.id, {
                                "conversation_id": conversation.id,
                                "retailer_id": conversation.retailer_id,
                                "assigned_user_id": assignee.id,
                                "requested_by_user_id": actor.id,
                                "reason": reason,
                            })
    session.refresh(conversation)
    return conversation


def escalate_to_human(session: Session, conversation: Conversation, *, reason: str,
                      details: dict | None = None) -> bool:
    """
    ACTIVE -> NEEDS_HUMAN, by the AI agent. Runs inside the caller's
    transaction, which must hold the conversation row lock. Returns False
    (and changes nothing) unless the conversation is ACTIVE, so repeated
    triggers never stack events.
    """
    if conversation.status != S.ACTIVE:
        return False
    conversation.status = S.NEEDS_HUMAN
    _touch(session, conversation)
    _record_event(session, conversation, E.AI_ESCALATED, actor=None, from_status=S.ACTIVE,
                  from_assigned_user_id=conversation.assigned_user_id, reason=reason[:500])
    audit(session, AI_AGENT_ACTOR, conversation.distributor_id, "conversation.escalated_to_human",
          "conversation", conversation.id,
          old_values={"status": S.ACTIVE}, new_values={"status": S.NEEDS_HUMAN, **(details or {})},
          description=reason[:500])
    record_domain_event(session, conversation.distributor_id, "conversation.escalated_to_human",
                        "conversation", conversation.id, {
                            "conversation_id": conversation.id,
                            "retailer_id": conversation.retailer_id,
                            "assigned_user_id": conversation.assigned_user_id,
                            "reason": reason[:500],
                            **(details or {}),
                        })
    return True


def resume_ai(
    session: Session,
    distributor_id: UUID,
    conversation_id: UUID,
    *,
    actor: User,
    reason: str | None,
) -> Conversation:
    """HANDOFF or NEEDS_HUMAN -> ACTIVE. In HANDOFF only the assignee or a manager. The assignee is kept."""
    with atomic(session):
        conversation = get_conversation(session, distributor_id, conversation_id, lock=True)
        _ensure_open(conversation)
        if conversation.status not in (S.HANDOFF, S.NEEDS_HUMAN):
            raise ConflictError(
                "NOT_HANDED_OFF",
                "Only a handed-off or escalated conversation can be returned to the AI agent",
                current_status=conversation.status.value,
            )
        ensure_can_act_as_human(conversation, actor)

        previous_status = conversation.status
        conversation.status = S.ACTIVE
        _touch(session, conversation)
        _record_event(
            session, conversation, E.AI_RESUMED, actor=actor,
            from_status=previous_status, from_assigned_user_id=conversation.assigned_user_id,
            reason=reason,
        )
        audit(session, Actor.user(actor), distributor_id, "conversation.ai_resumed",
              "conversation", conversation.id,
              old_values={"status": previous_status}, new_values={"status": S.ACTIVE},
              description=reason)
    session.refresh(conversation)
    return conversation


def close(
    session: Session,
    distributor_id: UUID,
    conversation_id: UUID,
    *,
    actor: User,
    reason: str | None,
) -> Conversation:
    """ACTIVE, NEEDS_HUMAN or HANDOFF -> CLOSED. Messages and events are kept."""
    with atomic(session):
        conversation = get_conversation(session, distributor_id, conversation_id, lock=True)
        _ensure_open(conversation)
        ensure_can_act_as_human(conversation, actor)

        previous_status = conversation.status
        conversation.status = S.CLOSED
        _touch(session, conversation)
        _record_event(
            session, conversation, E.CLOSED, actor=actor,
            from_status=previous_status,
            from_assigned_user_id=conversation.assigned_user_id,
            reason=reason,
        )
        audit(session, Actor.user(actor), distributor_id, "conversation.closed",
              "conversation", conversation.id,
              old_values={"status": previous_status}, new_values={"status": S.CLOSED},
              description=reason)
    session.refresh(conversation)
    return conversation


def list_events(session: Session, distributor_id: UUID, conversation_id: UUID) -> list[ConversationEvent]:
    get_conversation(session, distributor_id, conversation_id)
    return list(session.exec(
        select(ConversationEvent)
        .where(
            ConversationEvent.conversation_id == conversation_id,
            ConversationEvent.distributor_id == distributor_id,
        )
        .order_by(ConversationEvent.created_at, ConversationEvent.id)
    ).all())
