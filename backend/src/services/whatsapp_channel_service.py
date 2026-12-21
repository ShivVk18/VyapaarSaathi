"""
Which WhatsApp agent belongs to which distributor.

Incoming messages get their distributor from here (the agent they were read
from), never from anything in the message, and outgoing messages leave through
the distributor's own agent. Distributors can ask for a connection and switch
it off; only an administrator can link an agent (src/cli.py
connect-whatsapp), because nothing proves to us that a distributor who types
an agent id owns that number.

KIPPS_POLL_DISTRIBUTOR_ID + KIPPS_WHATSAPP_AGENT_UUID, the single link of
earlier versions, still count while neither of them has a row in
whatsapp_channels.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, func, or_, select

from src.core.config import settings
from src.core.database import atomic
from src.core.request_context import SYSTEM_ACTOR, Actor
from src.integrations.phone import InvalidPhoneNumber, normalize_phone
from src.models.base import utc_now
from src.models.distributor import Distributor
from src.models.retailer import Retailer
from src.models.webhook_event import WebhookEvent, WebhookEventStatus
from src.models.whatsapp_channel import ChannelStatus, WhatsAppChannel
from src.services.audit_service import audit
from src.services.exceptions import ConflictError, InvalidInputError, NotFoundError


S = ChannelStatus
NOT_CONNECTED = "NOT_CONNECTED"
UNKNOWN_SENDER_DAYS = 30


@dataclass(frozen=True)
class ChannelView:
    status: str
    phone: str | None = None
    connected_at: datetime | None = None
    last_message_at: datetime | None = None


@dataclass(frozen=True)
class UnknownSender:
    phone: str
    message_count: int
    last_message_at: datetime


def _row(session: Session, distributor_id: UUID, *, lock: bool = False) -> WhatsAppChannel | None:
    query = select(WhatsAppChannel).where(WhatsAppChannel.distributor_id == distributor_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return session.exec(query).first()


def _configured(session: Session) -> tuple[UUID, UUID] | None:
    """The link from the environment, unless the table says something about either side."""
    if not (settings.KIPPS_POLL_DISTRIBUTOR_ID and settings.KIPPS_WHATSAPP_AGENT_UUID):
        return None
    distributor_id, agent = settings.KIPPS_POLL_DISTRIBUTOR_ID, UUID(str(settings.KIPPS_WHATSAPP_AGENT_UUID))
    known = session.exec(select(WhatsAppChannel.id).where(
        or_(WhatsAppChannel.distributor_id == distributor_id, WhatsAppChannel.agent_uuid == agent)).limit(1)).first()
    return None if known else (distributor_id, agent)


def connected(session: Session) -> list[tuple[UUID, UUID]]:
    """(distributor, agent) of every connected channel of an active distributor."""
    links = [(d, a) for d, a in session.exec(
        select(WhatsAppChannel.distributor_id, WhatsAppChannel.agent_uuid)
        .join(Distributor, Distributor.id == WhatsAppChannel.distributor_id)
        .where(WhatsAppChannel.status == S.CONNECTED.value, Distributor.is_active)
        .order_by(WhatsAppChannel.created_at)
    ).all()]
    configured = _configured(session)
    if configured:
        distributor = session.get(Distributor, configured[0])
        if distributor is not None and distributor.is_active:
            links.append(configured)
    return links


def shared_agents(session: Session) -> dict[UUID, list[UUID]]:
    """Agents that several distributors can share, with their connected distributors."""
    found: dict[UUID, list[UUID]] = {}
    for agent, distributor_id in session.exec(
        select(WhatsAppChannel.agent_uuid, WhatsAppChannel.distributor_id)
        .join(Distributor, Distributor.id == WhatsAppChannel.distributor_id)
        .where(WhatsAppChannel.status == S.CONNECTED.value, WhatsAppChannel.shared, Distributor.is_active)
    ).all():
        found.setdefault(agent, []).append(distributor_id)
    return found


def with_sender(session: Session, distributor_id: UUID, reference: str) -> str:
    """A quotation or order number; on a shared number also whose it is: "QT-1 (Sharma Traders)"."""
    row = _row(session, distributor_id)
    if row is None or not row.shared or row.status != S.CONNECTED.value:
        return reference
    distributor = session.get(Distributor, distributor_id)
    return f"{reference} ({(distributor.business_name or distributor.name)[:60]})"


def agent_of(session: Session, distributor_id: UUID) -> UUID | None:
    row = _row(session, distributor_id)
    if row is not None:
        return row.agent_uuid if row.status == S.CONNECTED.value else None
    configured = _configured(session)
    return configured[1] if configured and configured[0] == distributor_id else None


def view(session: Session, distributor_id: UUID) -> ChannelView:
    row = _row(session, distributor_id)
    if agent_of(session, distributor_id) is None:
        return ChannelView(status=row.status, phone=row.phone) if row else ChannelView(status=NOT_CONNECTED)
    last = session.exec(select(func.max(WebhookEvent.created_at)).where(
        WebhookEvent.distributor_id == distributor_id)).one()
    return ChannelView(status=S.CONNECTED.value, phone=row.phone if row else None,
                       connected_at=row.connected_at if row else None, last_message_at=last)


def unknown_senders(session: Session, distributor_id: UUID, *, limit: int = 50) -> list[UnknownSender]:
    """Numbers that wrote to this distributor and are still not one of its retailers. Latest first."""
    events = session.exec(
        select(WebhookEvent).where(
            WebhookEvent.distributor_id == distributor_id,
            WebhookEvent.status == WebhookEventStatus.FAILED,
            WebhookEvent.last_error.startswith("UNKNOWN_RETAILER"),
            WebhookEvent.created_at >= utc_now() - timedelta(days=UNKNOWN_SENDER_DAYS),
        ).order_by(WebhookEvent.created_at.desc()).limit(500)
    ).all()
    known = set()
    for phone in session.exec(select(Retailer.phone).where(Retailer.distributor_id == distributor_id)).all():
        try:
            known.add(normalize_phone(phone))
        except InvalidPhoneNumber:
            continue
    found: dict[str, UnknownSender] = {}
    for event in events:
        try:
            phone = normalize_phone((event.normalized or {}).get("from_phone") or "")
        except InvalidPhoneNumber:
            continue
        if phone in known:
            continue
        seen = found.get(phone)
        found[phone] = UnknownSender(phone, seen.message_count + 1 if seen else 1,
                                     seen.last_message_at if seen else event.created_at)
    return list(found.values())[:limit]


# --- changes -------------------------------------------------------------------------------

def _save(session: Session, row: WhatsAppChannel, actor: Actor, action: str) -> None:
    row.updated_at = utc_now()
    session.add(row)
    session.flush()
    audit(session, actor, row.distributor_id, f"whatsapp.{action}", "whatsapp_channel", row.id,
          new_values={"status": row.status, "phone": row.phone, "agent_uuid": row.agent_uuid, "shared": row.shared})


def _phone(raw: str) -> str:
    try:
        return normalize_phone(raw)
    except InvalidPhoneNumber:
        raise InvalidInputError("INVALID_PHONE", "Enter a valid phone number") from None


def request_connection(session: Session, distributor_id: UUID, phone: str, *, actor: Actor) -> None:
    """The distributor asks for its number to be connected. Connects nothing by itself."""
    e164 = _phone(phone)
    try:
        with atomic(session):
            if agent_of(session, distributor_id) is not None:
                raise ConflictError("WHATSAPP_ALREADY_CONNECTED", "WhatsApp is already connected")
            row = _row(session, distributor_id, lock=True) or WhatsAppChannel(distributor_id=distributor_id)
            row.phone, row.status = e164, S.REQUESTED.value
            _save(session, row, actor, "connection_requested")
    except IntegrityError:  # two first requests at once: the other one is stored
        raise ConflictError("WHATSAPP_REQUEST_EXISTS", "A request was just made; refresh the page") from None


def connect(session: Session, distributor_id: UUID, agent_uuid: UUID, *, phone: str | None = None,
            shared: bool = False, actor: Actor = SYSTEM_ACTOR) -> None:
    """
    Administrators only (src/cli.py): link an agent to a distributor. With
    `shared`, other distributors connected as shared can use the same agent.
    """
    e164 = _phone(phone) if phone else None
    taken = ConflictError("AGENT_IN_USE", "This agent belongs to another distributor; disconnect that one first, "
                          "or connect both as shared")
    try:
        with atomic(session):
            distributor = session.get(Distributor, distributor_id)
            if distributor is None or not distributor.is_active:
                raise NotFoundError("DISTRIBUTOR_NOT_FOUND", "No active distributor has this id")
            configured = _configured(session)
            if configured and configured[1] == agent_uuid and configured[0] != distributor_id:
                raise taken
            others = session.exec(select(WhatsAppChannel.shared).where(
                WhatsAppChannel.agent_uuid == agent_uuid, WhatsAppChannel.distributor_id != distributor_id)
                .with_for_update()).all()
            if others and not (shared and all(others)):
                raise taken
            row = _row(session, distributor_id, lock=True) or WhatsAppChannel(distributor_id=distributor_id)
            row.agent_uuid, row.status, row.connected_at = agent_uuid, S.CONNECTED.value, utc_now()
            row.shared = shared
            row.phone = e164 or row.phone
            _save(session, row, actor, "connected")
    except IntegrityError:
        raise taken from None


def disconnect(session: Session, distributor_id: UUID, *, actor: Actor) -> None:
    """Stop receiving and sending. The agent becomes free for another distributor. Repeating is harmless."""
    with atomic(session):
        linked = agent_of(session, distributor_id) is not None
        row = _row(session, distributor_id, lock=True)
        if row is None and not linked:
            return
        row = row or WhatsAppChannel(distributor_id=distributor_id)
        if row.status == S.DISABLED.value:
            return
        row.agent_uuid, row.connected_at, row.status, row.shared = None, None, S.DISABLED.value, False
        _save(session, row, actor, "disconnected")
