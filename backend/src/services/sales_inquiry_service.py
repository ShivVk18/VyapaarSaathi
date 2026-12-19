"""
Sales inquiries: the local record that a retailer showed buying interest.
Written in the transaction that processes the message, before anything is
sent to the CMS, so it exists whether or not the CMS is reachable.
"""

from typing import Any
from uuid import UUID

from sqlmodel import Session, select

from src.models.base import utc_now
from src.models.conversation import Conversation
from src.models.message import Message
from src.models.order_draft import OrderDraft
from src.models.quotation import InquiryStatus, SalesInquiry
from src.services.event_service import record_domain_event


def items_of_draft(draft: OrderDraft) -> list[dict[str, Any]]:
    return [{
        "product": line.get("product_name") or line.get("product_mention"),
        "product_id": line.get("product_id"), "quantity": line.get("quantity"),
        "unit": line.get("unit_mention") or line.get("product_unit"),
    } for line in draft.lines or []]


def for_draft(session: Session, draft_id: UUID) -> SalesInquiry | None:
    return session.exec(select(SalesInquiry).where(SalesInquiry.draft_id == draft_id)).first()


def set_status_for_draft(session: Session, draft_id: UUID, status: InquiryStatus) -> None:
    inquiry = for_draft(session, draft_id)
    if inquiry is not None:
        inquiry.status, inquiry.updated_at = status, utc_now()
        session.add(inquiry)


def record(
    session: Session,
    conversation: Conversation,
    message: Message,
    *,
    intent: str,
    items: list[dict[str, Any]],
    quote_requested: bool,
    status: InquiryStatus = InquiryStatus.RECEIVED,
    draft: OrderDraft | None = None,
) -> SalesInquiry:
    """One inquiry per draft (later messages update it), else one per message. Caller's transaction."""
    inquiry = for_draft(session, draft.id) if draft is not None else None
    if inquiry is None:
        inquiry = session.exec(select(SalesInquiry).where(SalesInquiry.message_id == message.id)).first()
    is_new = inquiry is None
    if inquiry is None:
        inquiry = SalesInquiry(
            distributor_id=conversation.distributor_id, retailer_id=conversation.retailer_id,
            conversation_id=conversation.id, message_id=message.id, intent=intent,
        )
    inquiry.draft_id = draft.id if draft is not None else inquiry.draft_id
    inquiry.items, inquiry.status = items, status
    inquiry.quote_requested = inquiry.quote_requested or quote_requested
    inquiry.updated_at = utc_now()
    session.add(inquiry)
    session.flush()
    if is_new:
        record_domain_event(session, conversation.distributor_id, "sales.inquiry.received", "sales_inquiry", inquiry.id, {
            "inquiry_id": inquiry.id, "retailer_id": inquiry.retailer_id, "conversation_id": conversation.id,
            "message_id": message.id, "draft_id": inquiry.draft_id, "intent": intent,
            "quote_requested": quote_requested, "item_count": len(items),
        })
    return inquiry
