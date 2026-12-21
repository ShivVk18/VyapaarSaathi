"""
Quotations: issue, send, accept, reject, expire, convert.

Amounts are always computed here from database prices
(order_validation.validate_order, the same code an order uses) and then
frozen: an accepted quotation is converted at the quoted prices. A quotation
reserves no stock. Conversion checks stock and credit again under locks and
creates the order through order_service in status RECEIVED; staff confirm it
through the normal endpoint, which reserves stock and enforces the credit
limit or approval. Nothing here confirms an order.

Functions named *_in_tx run in the caller's transaction and commit nothing.

Lock order: conversation -> order draft -> quotation -> distributor
(numbering) -> retailer -> inventory.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID

from sqlmodel import Session, func, select

from src.core.config import settings
from src.core.database import atomic
from src.core.request_context import SYSTEM_ACTOR, Actor
from src.models.base import utc_now
from src.models.conversation import Conversation, ConversationChannel
from src.models.distributor import Distributor
from src.models.message import MessageSenderType
from src.models.order import Order
from src.models.order_draft import DraftChangeSource, DraftStatus, OrderDraft, OrderDraftRevision
from src.models.outbound_delivery import DeliveryStatus, OutboundDelivery, ReplyKind
from src.models.product import Product
from src.models.quotation import (
    LIVE_QUOTATION,
    FollowUpStatus,
    InquiryStatus,
    QuotationFollowUp,
    QuotationStatus,
    SalesInquiry,
    SalesQuotation,
    SalesQuotationItem,
)
from src.models.retailer import Retailer
from src.services import (
    conversation_service,
    credit_service,
    inventory_service,
    notification_service,
    order_service,
    outbound_message_service,
    quotation_texts,
    whatsapp_channel_service,
)
from src.services.audit_service import audit
from src.services.event_service import record_domain_event
from src.services.exceptions import ConflictError, InvalidInputError, NotFoundError, ServiceError
from src.services.order_validation import STOCK_ISSUES, IssueCode, LineInput, Severity, validate_order


Q = QuotationStatus

SUPERSEDED = "SUPERSEDED"
VALIDITY_ENDED = "VALIDITY_ENDED"


# --- reading ------------------------------------------------------------------

def get_quotation(session: Session, distributor_id: UUID, quotation_id: UUID, *, lock: bool = False) -> SalesQuotation:
    statement = select(SalesQuotation).where(SalesQuotation.id == quotation_id,
                                             SalesQuotation.distributor_id == distributor_id)
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    quotation = session.exec(statement).first()
    if quotation is None:
        raise NotFoundError("QUOTATION_NOT_FOUND", "Quotation not found")
    return quotation


def items_of(session: Session, quotation_id: UUID) -> list[SalesQuotationItem]:
    return list(session.exec(
        select(SalesQuotationItem).where(SalesQuotationItem.quotation_id == quotation_id)
        .order_by(SalesQuotationItem.position)
    ).all())


def follow_ups(session: Session, distributor_id: UUID, quotation_id: UUID) -> list[QuotationFollowUp]:
    get_quotation(session, distributor_id, quotation_id)
    return list(session.exec(
        select(QuotationFollowUp).where(QuotationFollowUp.quotation_id == quotation_id)
        .order_by(QuotationFollowUp.sequence)
    ).all())


def live_for_draft(session: Session, draft: OrderDraft) -> SalesQuotation | None:
    """The draft's live quotation, locked. The caller holds the draft lock."""
    return session.exec(
        select(SalesQuotation)
        .where(SalesQuotation.draft_id == draft.id, SalesQuotation.status.in_(LIVE_QUOTATION))
        .with_for_update().execution_options(populate_existing=True)
    ).first()


def pending_staff_quotations(session: Session, distributor_id: UUID, retailer_id: UUID) -> list[SalesQuotation]:
    """Quotations staff sent that wait for this retailer's answer (not tied to a conversation draft)."""
    return list(session.exec(
        select(SalesQuotation)
        .where(SalesQuotation.distributor_id == distributor_id, SalesQuotation.retailer_id == retailer_id,
               SalesQuotation.draft_id.is_(None), SalesQuotation.status == Q.SENT)
        .order_by(SalesQuotation.created_at.desc()).limit(5)
        .with_for_update().execution_options(populate_existing=True)
    ).all())


def is_expired(quotation: SalesQuotation, now: datetime | None = None) -> bool:
    return quotation.valid_until <= (now or utc_now())


def _tz(session: Session, distributor_id: UUID):
    return notification_service.zone(notification_service.get_settings(session, distributor_id).timezone)


def valid_until_text(session: Session, quotation: SalesQuotation) -> str:
    return quotation_texts.valid_until_text(quotation.valid_until, _tz(session, quotation.distributor_id))


def _reference(session: Session, quotation: SalesQuotation) -> str:
    return whatsapp_channel_service.with_sender(session, quotation.distributor_id, quotation.quotation_number)


def text_of(session: Session, quotation: SalesQuotation, *, needs_approval: bool = False,
            intro: str | None = None) -> str:
    return quotation_texts.quotation_text(quotation, items_of(session, quotation.id),
                                          _tz(session, quotation.distributor_id),
                                          needs_approval=needs_approval, intro=intro, reference=_reference(session, quotation))


def template_parameters(session: Session, quotation: SalesQuotation) -> list[str]:
    retailer = session.get(Retailer, quotation.retailer_id)
    return quotation_texts.template_parameters(quotation, items_of(session, quotation.id), retailer.name,
                                               _tz(session, quotation.distributor_id), reference=_reference(session, quotation))


# --- helpers --------------------------------------------------------------------

def _facts(quotation: SalesQuotation, **extra) -> dict:
    return {
        "quotation_id": quotation.id, "quotation_number": quotation.quotation_number,
        "retailer_id": quotation.retailer_id, "conversation_id": quotation.conversation_id,
        "draft_id": quotation.draft_id, "inquiry_id": quotation.inquiry_id, "status": quotation.status,
        "total_amount": quotation.total_amount, "valid_until": quotation.valid_until, **extra,
    }


def _changed(session: Session, quotation: SalesQuotation, event: str, actor: Actor, *,
             previous: QuotationStatus | None = None, **extra) -> None:
    quotation.updated_at = utc_now()
    session.add(quotation)
    session.flush()
    audit(session, actor, quotation.distributor_id, f"quotation.{event}", "quotation", quotation.id,
          old_values={"status": previous} if previous else None,
          new_values=_facts(quotation, status_reason=quotation.status_reason, **extra))
    record_domain_event(session, quotation.distributor_id, f"sales.quotation.{event}", "quotation", quotation.id,
                        _facts(quotation, reason=quotation.status_reason, **extra))


def _set_inquiry(session: Session, quotation: SalesQuotation, status: InquiryStatus) -> None:
    inquiry = session.get(SalesInquiry, quotation.inquiry_id) if quotation.inquiry_id else None
    if inquiry is not None and inquiry.status != status:
        inquiry.status, inquiry.updated_at = status, utc_now()
        session.add(inquiry)


def _drop_follow_ups(session: Session, quotation: SalesQuotation, reason: str) -> None:
    """A follow-up that has not gone out is no longer needed. Its job finds it SKIPPED and does nothing."""
    for follow_up in session.exec(
        select(QuotationFollowUp)
        .where(QuotationFollowUp.quotation_id == quotation.id, QuotationFollowUp.status == FollowUpStatus.SCHEDULED)
        .with_for_update().execution_options(populate_existing=True)
    ).all():
        follow_up.status, follow_up.skip_reason = FollowUpStatus.SKIPPED, reason
        follow_up.updated_at = utc_now()
        session.add(follow_up)


def _status_conflict(quotation: SalesQuotation, action: str) -> ConflictError:
    return ConflictError("QUOTATION_STATUS_CONFLICT", f"Cannot {action} a quotation in status {quotation.status.value}",
                         current_status=quotation.status.value)


def _expired_error(quotation: SalesQuotation) -> ConflictError:
    return ConflictError("QUOTATION_EXPIRED", "The quotation is no longer valid; create a new one",
                         valid_until=quotation.valid_until.isoformat())


def _lock_with_draft(session: Session, distributor_id: UUID, quotation_id: UUID) -> tuple[SalesQuotation, OrderDraft | None]:
    draft_id = get_quotation(session, distributor_id, quotation_id).draft_id
    draft = session.get(OrderDraft, draft_id, with_for_update=True, populate_existing=True) if draft_id else None
    return get_quotation(session, distributor_id, quotation_id, lock=True), draft


# --- issuing --------------------------------------------------------------------

@dataclass(frozen=True)
class PricedLine:
    product_id: UUID
    quantity: Decimal
    unit_price: Decimal
    price_source: str


def price_lines(session: Session, distributor_id: UUID, retailer_id: UUID,
                items: Sequence[tuple[UUID, Decimal]]) -> list[PricedLine]:
    """Validate and price lines chosen by staff. Raises for anything that cannot be quoted as asked."""
    if not items:
        raise InvalidInputError("QUOTATION_HAS_NO_ITEMS", "A quotation needs at least one item")
    if len({pid for pid, _ in items}) != len(items):
        raise InvalidInputError("DUPLICATE_PRODUCT", "Each product may appear only once per quotation")
    report = validate_order(session, distributor_id, retailer_id, [
        LineInput(line_id=str(n), product_id=pid, quantity=quantity) for n, (pid, quantity) in enumerate(items)])
    # Asking again for the price of a recent order is fine; that check matters for orders.
    issues = [i for i in report.all_issues
              if i.severity != Severity.WARNING and i.code != IssueCode.DUPLICATE_ORDER]
    shortages = [i for i in issues if i.code in STOCK_ISSUES]
    for issue in issues:
        if issue not in shortages:
            raise InvalidInputError(issue.code.value, issue.message, **{
                k: v for k, v in issue.details.items() if isinstance(v, str)})
    if shortages:
        raise ConflictError("INSUFFICIENT_STOCK", "Insufficient stock for one or more items",
                            shortages=[i.details for i in shortages])
    return [PricedLine(r.product_id, r.quantity, r.unit_price, r.price_source) for r in report.lines]


def _write_items(session: Session, quotation: SalesQuotation, lines: Sequence[PricedLine]) -> None:
    products = {p.id: p for p in session.exec(select(Product).where(
        Product.id.in_([l.product_id for l in lines]), Product.distributor_id == quotation.distributor_id)).all()}
    subtotal = Decimal("0.00")
    rows = []
    for position, line in enumerate(lines):
        product = products[line.product_id]
        total = order_service._subtotal(line.quantity, line.unit_price)  # same rounding as orders
        subtotal += total
        rows.append(SalesQuotationItem(
            quotation_id=quotation.id, product_id=product.id, position=position, product_name_snapshot=product.name,
            sku_snapshot=product.sku, quantity=line.quantity, unit_snapshot=product.unit,
            unit_price=line.unit_price, price_source=line.price_source, line_total=total))
    # There is no discount rule in the system, so none is applied.
    quotation.subtotal, quotation.discount_amount, quotation.total_amount = subtotal, Decimal("0.00"), subtotal
    session.add(quotation)
    session.flush()
    session.add_all(rows)
    session.flush()


def _valid_until(session: Session, distributor_id: UUID, hours: int | None, now: datetime) -> datetime:
    stored = notification_service.get_settings(session, distributor_id).quotation_validity_hours
    return now + timedelta(hours=hours or stored or settings.QUOTATION_VALIDITY_HOURS)


def _issue_in_tx(session: Session, quotation: SalesQuotation, lines: Sequence[PricedLine], actor: Actor) -> SalesQuotation:
    # Serialises numbering per distributor. Quotations are never deleted, so count + 1 is free.
    # FOR NO KEY UPDATE: plain FOR UPDATE deadlocks with other transactions' foreign-key locks on this row.
    session.exec(select(Distributor.id).where(Distributor.id == quotation.distributor_id)
                 .with_for_update(key_share=True)).one()
    count = session.exec(select(func.count()).select_from(SalesQuotation).where(
        SalesQuotation.distributor_id == quotation.distributor_id)).one()
    quotation.quotation_number = f"QTN-{count + 1:06d}"
    _write_items(session, quotation, lines)
    _set_inquiry(session, quotation, InquiryStatus.QUOTED)
    _changed(session, quotation, "created", actor, item_count=len(lines))
    return quotation


def create_quotation(session: Session, distributor_id: UUID, *, retailer_id: UUID,
                     items: Sequence[tuple[UUID, Decimal]], notes: str | None, validity_hours: int | None,
                     user_id: UUID, actor: Actor) -> SalesQuotation:
    """A quotation made by staff. It is a DRAFT until sent."""
    with atomic(session):
        lines = price_lines(session, distributor_id, retailer_id, items)
        quotation = _issue_in_tx(session, SalesQuotation(
            distributor_id=distributor_id, retailer_id=retailer_id, created_by_user_id=user_id, notes=notes,
            quotation_number="", subtotal=Decimal(0), total_amount=Decimal(0),
            valid_until=_valid_until(session, distributor_id, validity_hours, utc_now())), lines, actor)
    session.refresh(quotation)
    return quotation


def issue_for_draft_in_tx(session: Session, draft: OrderDraft, *, actor: Actor) -> SalesQuotation:
    """
    Snapshot a complete conversation draft. The draft's lines were validated
    and priced from the database in this transaction
    (order_draft_service.store); the caller holds the conversation and draft
    locks and has checked that the decision is confirmable.
    """
    inquiry = session.exec(select(SalesInquiry).where(SalesInquiry.draft_id == draft.id)).first()
    close_for_draft_in_tx(session, draft, status=Q.EXPIRED, reason=SUPERSEDED, actor=actor)
    return _issue_in_tx(session, SalesQuotation(
        distributor_id=draft.distributor_id, retailer_id=draft.retailer_id, conversation_id=draft.conversation_id,
        inquiry_id=inquiry.id if inquiry else None, draft_id=draft.id, draft_version=draft.version,
        quotation_number="", subtotal=Decimal(0), total_amount=Decimal(0),
        valid_until=_valid_until(session, draft.distributor_id, None, utc_now()),
    ), [PricedLine(UUID(str(l["product_id"])), Decimal(str(l["quantity"])), Decimal(str(l["unit_price"])),
                   l["price_source"]) for l in draft.lines], actor)


def update_quotation(session: Session, distributor_id: UUID, quotation_id: UUID, *, actor: Actor,
                     items: Sequence[tuple[UUID, Decimal]] | None = None, notes: str | None = None,
                     notes_set: bool = False, validity_hours: int | None = None) -> SalesQuotation:
    """Change a quotation that has not gone out. New items are priced again from current prices."""
    with atomic(session):
        quotation = get_quotation(session, distributor_id, quotation_id, lock=True)
        if quotation.draft_id is not None:
            raise ConflictError("QUOTATION_FROM_CONVERSATION",
                                "This quotation follows a conversation draft; edit the draft instead",
                                draft_id=str(quotation.draft_id))
        if quotation.status != Q.DRAFT or _in_flight(session, quotation):
            raise _status_conflict(quotation, "edit")
        if items is not None:
            lines = price_lines(session, distributor_id, quotation.retailer_id, items)
            for row in items_of(session, quotation.id):
                session.delete(row)
            session.flush()
            _write_items(session, quotation, lines)
        if notes_set:
            quotation.notes = notes
        if validity_hours is not None:
            quotation.valid_until = utc_now() + timedelta(hours=validity_hours)
        quotation.updated_at = utc_now()
        session.add(quotation)
        audit(session, actor, distributor_id, "quotation.updated", "quotation", quotation.id,
              new_values=_facts(quotation, items_replaced=items is not None))
    session.refresh(quotation)
    return quotation


# --- sending ----------------------------------------------------------------------

def _in_flight(session: Session, quotation: SalesQuotation) -> bool:
    delivery = session.get(OutboundDelivery, quotation.outbound_delivery_id) if quotation.outbound_delivery_id else None
    return delivery is not None and delivery.status in (DeliveryStatus.PENDING, DeliveryStatus.SENT)


def queue_in_tx(session: Session, quotation: SalesQuotation, conversation: Conversation, *, text: str,
                idempotency_key: str, sender_type: MessageSenderType) -> OutboundDelivery | None:
    """Queue the quotation through the messaging provider. It becomes SENT once the provider accepts it."""
    language = notification_service.message_language(
        session.get(Retailer, quotation.retailer_id),
        notification_service.get_settings(session, quotation.distributor_id))
    delivery = outbound_message_service.queue_reply(
        session, conversation, text=text, kind=ReplyKind.QUOTATION, idempotency_key=idempotency_key,
        sender_type=sender_type, template_name=settings.whatsapp_template("QUOTATION", language.value),
        template_parameters=template_parameters(session, quotation))
    if delivery is not None:
        quotation.outbound_delivery_id, quotation.status_reason = delivery.id, None
        quotation.conversation_id = conversation.id
        quotation.updated_at = utc_now()
        session.add(quotation)
        session.flush()
    return delivery


def send_quotation(session: Session, distributor_id: UUID, quotation_id: UUID, *, actor: Actor,
                   mark_as_sent: bool = False) -> SalesQuotation:
    """
    Staff send (or retry) a quotation. While a delivery is under way, sending
    again returns it unchanged. `mark_as_sent` records that staff gave the
    quotation to the retailer themselves (phone, paper).
    """
    expired = False
    with atomic(session):
        retailer_id = get_quotation(session, distributor_id, quotation_id).retailer_id
        conversation = None
        if not mark_as_sent:
            conversation = conversation_service.get_or_create_open_conversation(
                session, distributor_id, retailer_id, ConversationChannel.WHATSAPP)
        quotation = get_quotation(session, distributor_id, quotation_id, lock=True)
        if quotation.status != Q.DRAFT:
            raise _status_conflict(quotation, "send")
        if is_expired(quotation):
            expire_in_tx(session, quotation, actor=actor)
            expired = True
        elif mark_as_sent:
            mark_sent_in_tx(session, quotation, actor=actor, out_of_band=True)
        elif not _in_flight(session, quotation):
            retailer = session.get(Retailer, retailer_id)
            if retailer.notifications_opt_out and quotation.draft_id is None:
                raise ConflictError("RETAILER_OPTED_OUT", "The retailer does not want WhatsApp messages from us")
            credit_exceeded = quotation.total_amount > 0 and _exceeds_credit(session, quotation, retailer)
            attempt = quotation.outbound_delivery_id or "first"
            queue_in_tx(session, quotation, conversation,
                        text=text_of(session, quotation, needs_approval=credit_exceeded),
                        idempotency_key=f"quotation:{quotation.id}:after:{attempt}",
                        sender_type=MessageSenderType.SYSTEM)
            audit(session, actor, distributor_id, "quotation.send_requested", "quotation", quotation.id,
                  new_values={"delivery_id": quotation.outbound_delivery_id})
    if expired:
        raise _expired_error(quotation)
    session.refresh(quotation)
    return quotation


def mark_sent_in_tx(session: Session, quotation: SalesQuotation, *, actor: Actor = SYSTEM_ACTOR,
                    out_of_band: bool = False) -> None:
    """DRAFT -> SENT. If the retailer answered before the receipt was recorded, only sent_at is filled in."""
    quotation.sent_at = quotation.sent_at or utc_now()
    if quotation.status != Q.DRAFT:
        session.add(quotation)
        return
    quotation.status, quotation.status_reason = Q.SENT, "MARKED_BY_STAFF" if out_of_band else None
    _changed(session, quotation, "sent", actor, previous=Q.DRAFT, sent_at=quotation.sent_at)


# --- the retailer's answer ------------------------------------------------------------

def accept_in_tx(session: Session, quotation: SalesQuotation, *, actor: Actor, message_id: UUID | None = None) -> None:
    """
    The caller holds the lock and has checked validity. A DRAFT can be
    accepted only from the conversation, where the retailer evidently saw it
    (the delivery receipt may be recorded a moment later). Repeating is a no-op.
    """
    if quotation.status == Q.ACCEPTED:
        return
    if quotation.status not in (Q.DRAFT, Q.SENT):
        raise _status_conflict(quotation, "accept")
    previous = quotation.status
    quotation.status, quotation.accepted_at, quotation.status_reason = Q.ACCEPTED, utc_now(), None
    _drop_follow_ups(session, quotation, "QUOTATION_ACCEPTED")
    _changed(session, quotation, "accepted", actor, previous=previous, message_id=message_id)


def _close_in_tx(session: Session, quotation: SalesQuotation, status: QuotationStatus, reason: str | None,
                 actor: Actor) -> None:
    previous = quotation.status
    quotation.status, quotation.status_reason = status, reason[:200] if reason else None
    if status == Q.REJECTED:
        quotation.rejected_at = utc_now()
    _drop_follow_ups(session, quotation, f"QUOTATION_{status.value}")
    _set_inquiry(session, quotation, InquiryStatus.CLOSED)
    _changed(session, quotation, "rejected" if status == Q.REJECTED else "expired", actor, previous=previous)


def reject_in_tx(session: Session, quotation: SalesQuotation, *, actor: Actor, reason: str | None) -> None:
    if quotation.status == Q.REJECTED:
        return
    if quotation.status not in LIVE_QUOTATION:
        raise _status_conflict(quotation, "reject")
    _close_in_tx(session, quotation, Q.REJECTED, reason, actor)


def expire_in_tx(session: Session, quotation: SalesQuotation, *, actor: Actor = SYSTEM_ACTOR,
                 reason: str = VALIDITY_ENDED) -> None:
    if quotation.status in LIVE_QUOTATION:
        _close_in_tx(session, quotation, Q.EXPIRED, reason, actor)


def close_for_draft_in_tx(session: Session, draft: OrderDraft, *, status: QuotationStatus, reason: str,
                          actor: Actor) -> None:
    """The draft changed or was cancelled (caller holds its lock): its live quotation no longer applies."""
    quotation = live_for_draft(session, draft)
    if quotation is not None:
        _close_in_tx(session, quotation, status, reason, actor)


def _revise_draft(session: Session, draft: OrderDraft, change: dict, *, actor: Actor) -> None:
    draft.version += 1
    draft.updated_at = utc_now()
    session.add(draft)
    session.add(OrderDraftRevision(
        distributor_id=draft.distributor_id, draft_id=draft.id, version=draft.version,
        change_source=DraftChangeSource.USER if actor.user_id else DraftChangeSource.SYSTEM,
        actor_user_id=actor.user_id, changes=[change], lines=draft.lines, decision=draft.decision,
        total_amount=draft.total_amount))


def accept_quotation(session: Session, distributor_id: UUID, quotation_id: UUID, *, actor: Actor) -> SalesQuotation:
    """Staff record an answer the retailer gave outside the chat. Only a SENT quotation can be accepted."""
    expired = False
    with atomic(session):
        quotation, draft = _lock_with_draft(session, distributor_id, quotation_id)
        if quotation.status == Q.DRAFT:
            raise _status_conflict(quotation, "accept")
        if quotation.status == Q.SENT and is_expired(quotation):
            expire_in_tx(session, quotation, actor=actor)
            expired = True
        else:
            accept_in_tx(session, quotation, actor=actor)
            if draft is not None and draft.status == DraftStatus.ACTIVE and draft.version == quotation.draft_version:
                draft.retailer_confirmed_version = draft.version
                session.add(draft)
    if expired:
        raise _expired_error(quotation)
    session.refresh(quotation)
    return quotation


def reject_quotation(session: Session, distributor_id: UUID, quotation_id: UUID, *, actor: Actor,
                     reason: str | None) -> SalesQuotation:
    with atomic(session):
        quotation, draft = _lock_with_draft(session, distributor_id, quotation_id)
        reject_in_tx(session, quotation, actor=actor, reason=reason)
        if draft is not None and draft.status == DraftStatus.ACTIVE:
            draft.status, draft.clarifications, draft.retailer_confirmed_version = DraftStatus.CANCELLED, [], None
            _revise_draft(session, draft, {"op": "CANCEL", "reason": "quotation rejected"}, actor=actor)
    session.refresh(quotation)
    return quotation


# --- conversion -------------------------------------------------------------------------

@dataclass(frozen=True)
class Conversion:
    quotation: SalesQuotation
    order: Order
    created: bool
    # The order is above the credit limit: staff must request approval to confirm it.
    requires_approval: bool


def _exceeds_credit(session: Session, quotation: SalesQuotation, retailer: Retailer) -> bool:
    balance = credit_service.get_outstanding_balance(session, quotation.distributor_id, retailer.id)
    return balance + quotation.total_amount > retailer.credit_limit


def convert_in_tx(session: Session, quotation: SalesQuotation, draft: OrderDraft | None, *, actor: Actor) -> Conversion:
    """
    Create the order. The caller holds the draft and quotation locks. Every
    check that can fail runs before the first write, so a caller may catch
    the ConflictError and record the reason in the same transaction.
    """
    d = quotation.distributor_id
    if quotation.status == Q.CONVERTED:
        retailer = session.get(Retailer, quotation.retailer_id)
        order = session.get(Order, quotation.converted_order_id)
        pending = order.status == order_service.S.RECEIVED
        return Conversion(quotation, order, False, pending and _exceeds_credit(session, quotation, retailer))
    if quotation.status not in (Q.SENT, Q.ACCEPTED):
        raise _status_conflict(quotation, "convert")
    if is_expired(quotation):
        raise _expired_error(quotation)

    session.exec(select(Distributor.id).where(Distributor.id == d).with_for_update(key_share=True)).one()
    items = items_of(session, quotation.id)
    retailer = credit_service.lock_retailer(session, d, quotation.retailer_id)
    if not retailer.is_active:
        raise ConflictError("RETAILER_INACTIVE", "Retailer is inactive")
    product_ids = [i.product_id for i in items]
    inactive = session.exec(select(Product.id).where(
        Product.id.in_(product_ids), Product.is_active == False)).all()  # noqa: E712
    if inactive:
        raise ConflictError("PRODUCT_INACTIVE", "A quoted product is no longer sold",
                            product_ids=[str(p) for p in inactive])
    inventory = inventory_service.lock_inventory(session, d, product_ids)
    shortages = [
        {"product_id": str(i.product_id), "product_name": i.product_name_snapshot, "requested": str(i.quantity),
         "available": str(inventory[i.product_id].available_quantity if i.product_id in inventory else Decimal(0))}
        for i in items
        if i.product_id not in inventory or inventory[i.product_id].available_quantity < i.quantity
    ]
    if shortages:
        raise ConflictError("INSUFFICIENT_STOCK", "Insufficient stock for one or more items", shortages=shortages)
    requires_approval = _exceeds_credit(session, quotation, retailer)

    order, _ = order_service.create_order_in_tx(
        session, d, retailer_id=quotation.retailer_id, items=[(i.product_id, i.quantity) for i in items],
        unit_prices={i.product_id: i.unit_price for i in items},  # the price the retailer accepted
        notes=f"Quotation {quotation.quotation_number}" + (f": {quotation.notes}" if quotation.notes else ""),
        idempotency_key=f"quotation:{quotation.id}", actor=actor)
    if order.total_amount != quotation.total_amount:
        raise RuntimeError("order total differs from the quotation")  # rolls everything back

    previous = quotation.status
    quotation.status, quotation.converted_order_id, quotation.status_reason = Q.CONVERTED, order.id, None
    quotation.accepted_at = quotation.accepted_at or utc_now()
    _drop_follow_ups(session, quotation, "QUOTATION_CONVERTED")
    _set_inquiry(session, quotation, InquiryStatus.CONVERTED)
    if draft is not None and draft.status == DraftStatus.ACTIVE:
        draft.status, draft.order_id = DraftStatus.CONFIRMED, order.id
        _revise_draft(session, draft, {"op": "QUOTATION_CONVERTED", "order_id": str(order.id),
                                       "order_number": order.order_number}, actor=actor)
    _changed(session, quotation, "converted_to_order", actor, previous=previous, order_id=order.id,
             order_number=order.order_number, requires_approval=requires_approval)
    return Conversion(quotation, order, True, requires_approval)


def convert_quotation(session: Session, distributor_id: UUID, quotation_id: UUID, *, actor: Actor,
                      retailer_confirmed_out_of_band: bool = False) -> Conversion:
    """
    Idempotent: converting again returns the same order. A quotation that is
    only SENT needs `retailer_confirmed_out_of_band`, the statement that the
    retailer agreed outside the chat.
    """
    failure: ServiceError | None = None
    conversion = None
    with atomic(session):
        quotation, draft = _lock_with_draft(session, distributor_id, quotation_id)
        if quotation.status in LIVE_QUOTATION and is_expired(quotation):
            expire_in_tx(session, quotation, actor=actor)
            failure = _expired_error(quotation)
        elif quotation.status == Q.SENT and not retailer_confirmed_out_of_band:
            raise ConflictError("RETAILER_CONFIRMATION_REQUIRED", "The retailer has not accepted this quotation")
        else:
            try:
                conversion = convert_in_tx(session, quotation, draft, actor=actor)
            except ConflictError as exc:
                failure = exc
                if quotation.status == Q.ACCEPTED:
                    quotation.status_reason = exc.code
                    session.add(quotation)
    if failure is not None:
        raise failure
    session.refresh(conversion.quotation)
    session.refresh(conversion.order)
    return conversion


