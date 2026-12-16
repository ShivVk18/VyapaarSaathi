from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlmodel import Session, select

from src.core.database import get_session
from src.core.permissions import P
from src.core.security import get_current_active_user, get_current_distributor, require_permissions
from src.models.conversation import Conversation, ConversationStatus
from src.models.distributor import Distributor
from src.models.user import User
from src.schemas.conversation import (
    ConversationAssign,
    ConversationCreate,
    ConversationEventRead,
    ConversationHandoff,
    ConversationRead,
    ConversationStatusReason,
    ConversationUpdate,
)
from src.schemas.message import MessageCreate, MessageRead
from src.services import conversation_service, message_service


router = APIRouter(
    prefix="/conversations",
    tags=["Conversations"],
)


@router.post("/", response_model=ConversationRead, status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_permissions(P.CONVERSATIONS_PARTICIPATE))])
def create_conversation(
    conversation_in: ConversationCreate,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """409 OPEN_CONVERSATION_EXISTS if the retailer already has an open one."""
    return conversation_service.create_conversation(
        session,
        user.distributor_id,
        retailer_id=conversation_in.retailer_id,
        channel=conversation_in.channel,
        external_conversation_id=conversation_in.external_conversation_id,
        actor=user,
    )


@router.get("/", response_model=list[ConversationRead], dependencies=[Depends(require_permissions(P.CONVERSATIONS_READ))])
def list_conversations(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    retailer_id: UUID | None = Query(default=None),
    status_filter: ConversationStatus | None = Query(default=None, alias="status"),
    assigned_user_id: UUID | None = Query(default=None),
    sort: Literal["-last_message_at", "last_message_at"] = Query(
        default="-last_message_at",
        description="Conversations without messages sort last either way.",
    ),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    statement = select(Conversation).where(Conversation.distributor_id == distributor.id)

    if retailer_id is not None:
        statement = statement.where(Conversation.retailer_id == retailer_id)
    if status_filter is not None:
        statement = statement.where(Conversation.status == status_filter)
    if assigned_user_id is not None:
        statement = statement.where(Conversation.assigned_user_id == assigned_user_id)

    last = Conversation.last_message_at
    primary = last.desc().nulls_last() if sort.startswith("-") else last.asc().nulls_last()
    statement = (
        statement.order_by(primary, Conversation.created_at.desc(), Conversation.id)
        .offset(skip)
        .limit(limit)
    )
    return session.exec(statement).all()


@router.get("/{conversation_id}", response_model=ConversationRead, dependencies=[Depends(require_permissions(P.CONVERSATIONS_READ))])
def get_conversation(
    conversation_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    return conversation_service.get_conversation(session, distributor.id, conversation_id)


@router.patch("/{conversation_id}", response_model=ConversationRead, dependencies=[Depends(require_permissions(P.CONVERSATIONS_PARTICIPATE))])
def update_conversation(
    conversation_id: UUID,
    conversation_in: ConversationUpdate,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    return conversation_service.update_conversation(
        session,
        user.distributor_id,
        conversation_id,
        external_conversation_id=conversation_in.external_conversation_id,
    )


@router.post("/{conversation_id}/assign", response_model=ConversationRead, dependencies=[Depends(require_permissions(P.CONVERSATIONS_PARTICIPATE))])
def assign_conversation(
    conversation_id: UUID,
    assign_in: ConversationAssign,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """OWNER: assign anyone or unassign. STAFF: claim or release only for themselves."""
    return conversation_service.assign(
        session,
        user.distributor_id,
        conversation_id,
        assignee_id=assign_in.user_id,
        actor=user,
        reason=assign_in.reason,
    )


@router.post("/{conversation_id}/handoff", response_model=ConversationRead, dependencies=[Depends(require_permissions(P.CONVERSATIONS_PARTICIPATE))])
def handoff_conversation(
    conversation_id: UUID,
    handoff_in: ConversationHandoff,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """Take the conversation from the AI agent. Assignee defaults to the caller."""
    return conversation_service.handoff(
        session,
        user.distributor_id,
        conversation_id,
        reason=handoff_in.reason,
        assignee_id=handoff_in.user_id,
        actor=user,
    )


@router.post("/{conversation_id}/resume-ai", response_model=ConversationRead, dependencies=[Depends(require_permissions(P.CONVERSATIONS_PARTICIPATE))])
def resume_ai(
    conversation_id: UUID,
    body: ConversationStatusReason | None = None,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """Return a handed-off conversation to the AI agent. Assignee or OWNER only."""
    return conversation_service.resume_ai(
        session,
        user.distributor_id,
        conversation_id,
        actor=user,
        reason=body.reason if body else None,
    )


@router.post("/{conversation_id}/close", response_model=ConversationRead, dependencies=[Depends(require_permissions(P.CONVERSATIONS_PARTICIPATE))])
def close_conversation(
    conversation_id: UUID,
    body: ConversationStatusReason | None = None,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    return conversation_service.close(
        session,
        user.distributor_id,
        conversation_id,
        actor=user,
        reason=body.reason if body else None,
    )


@router.get("/{conversation_id}/events", response_model=list[ConversationEventRead], dependencies=[Depends(require_permissions(P.CONVERSATIONS_READ))])
def list_conversation_events(
    conversation_id: UUID,
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    """Assignment and status history, oldest first."""
    return conversation_service.list_events(session, distributor.id, conversation_id)


# --- messages ----------------------------------------------------------------

@router.post(
    "/{conversation_id}/messages",
    response_model=MessageRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permissions(P.CONVERSATIONS_PARTICIPATE))],
)
def create_message(
    conversation_id: UUID,
    message_in: MessageCreate,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    return message_service.create_message(
        session, user.distributor_id, conversation_id, message_in, user=user
    )


@router.get("/{conversation_id}/messages", response_model=list[MessageRead], dependencies=[Depends(require_permissions(P.CONVERSATIONS_READ))])
def list_messages(
    conversation_id: UUID,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    order: Literal["asc", "desc"] = Query(default="asc", description="By created_at"),
    distributor: Distributor = Depends(get_current_distributor),
    session: Session = Depends(get_session),
):
    return message_service.list_messages(
        session,
        distributor.id,
        conversation_id,
        skip=skip,
        limit=limit,
        newest_first=order == "desc",
    )

