"""
Quotations for the dashboard: quotations:read / quotations:write (OWNER and
STAFF). The distributor always comes from the access token.

Retailers do not call these endpoints: their answers arrive as WhatsApp
messages and are matched to their own quotations through the verified
conversation (services.ai.pipeline). accept and reject here record an answer
the retailer gave staff directly.
"""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Response, status
from sqlmodel import Session, select

from src.core.database import get_session
from src.core.permissions import P
from src.core.request_context import Actor
from src.core.security import require_permissions
from src.models.order import Order
from src.models.outbound_delivery import OutboundDelivery
from src.models.quotation import (
    FollowUpStatus,
    InquiryStatus,
    QuotationFollowUp,
    QuotationStatus,
    SalesInquiry,
    SalesQuotation,
)
from src.models.retailer import Retailer
from src.models.user import User
from src.schemas.quotation import (
    ConversionRead,
    FollowUpListItem,
    FollowUpRead,
    QuotationConvert,
    QuotationCreate,
    QuotationDetail,
    QuotationItemRead,
    QuotationListItem,
    QuotationRead,
    QuotationReject,
    QuotationSend,
    QuotationUpdate,
    SalesInquiryRead,
)
from src.services import quotation_service


router = APIRouter(prefix="/quotations", tags=["Quotations"])
inquiries_router = APIRouter(prefix="/sales-inquiries", tags=["Quotations"])

reader = require_permissions(P.QUOTATIONS_READ)
writer = require_permissions(P.QUOTATIONS_WRITE)


def _detail(session: Session, quotation: SalesQuotation) -> QuotationDetail:
    delivery = session.get(OutboundDelivery, quotation.outbound_delivery_id) if quotation.outbound_delivery_id else None
    order = session.get(Order, quotation.converted_order_id) if quotation.converted_order_id else None
    return QuotationDetail(
        **QuotationRead.model_validate(quotation).model_dump(),
        retailer_name=session.get(Retailer, quotation.retailer_id).name,
        items=[QuotationItemRead.model_validate(i) for i in quotation_service.items_of(session, quotation.id)],
        follow_ups=[FollowUpRead.model_validate(f) for f in quotation_service.follow_ups(
            session, quotation.distributor_id, quotation.id)],
        delivery_status=delivery.status if delivery else None,
        delivery_error_code=(delivery.last_error or "").split(":")[0] or None if delivery else None,
        order_number=order.order_number if order else None, order_status=order.status if order else None,
    )


@router.post("/", response_model=QuotationDetail, status_code=status.HTTP_201_CREATED)
def create_quotation(body: QuotationCreate, user: User = Depends(writer), session: Session = Depends(get_session)):
    """Create a DRAFT at the retailer's current prices. 409 INSUFFICIENT_STOCK if it cannot be supplied now."""
    quotation = quotation_service.create_quotation(
        session, user.distributor_id, retailer_id=body.retailer_id,
        items=[(i.product_id, i.quantity) for i in body.items], notes=body.notes,
        validity_hours=body.validity_hours, user_id=user.id, actor=Actor.user(user))
    return _detail(session, quotation)


@router.get("/", response_model=list[QuotationListItem])
def list_quotations(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    status_filter: QuotationStatus | None = Query(default=None, alias="status"),
    retailer_id: UUID | None = Query(default=None),
    created_from: datetime | None = Query(default=None, description="Inclusive"),
    created_to: datetime | None = Query(default=None, description="Exclusive"),
    user: User = Depends(reader),
    session: Session = Depends(get_session),
):
    """Newest first."""
    statement = (select(SalesQuotation, Retailer.name).join(Retailer, Retailer.id == SalesQuotation.retailer_id)
                 .where(SalesQuotation.distributor_id == user.distributor_id))
    if status_filter is not None:
        statement = statement.where(SalesQuotation.status == status_filter)
    if retailer_id is not None:
        statement = statement.where(SalesQuotation.retailer_id == retailer_id)
    if created_from is not None:
        statement = statement.where(SalesQuotation.created_at >= created_from)
    if created_to is not None:
        statement = statement.where(SalesQuotation.created_at < created_to)
    rows = session.exec(statement.order_by(SalesQuotation.created_at.desc(), SalesQuotation.id)
                        .offset(skip).limit(limit)).all()
    return [QuotationListItem(**QuotationRead.model_validate(q).model_dump(), retailer_name=name) for q, name in rows]


@router.get("/follow-ups/", response_model=list[FollowUpListItem])
def list_follow_ups(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    status_filter: FollowUpStatus = Query(default=FollowUpStatus.SCHEDULED, alias="status"),
    user: User = Depends(reader),
    session: Session = Depends(get_session),
):
    """Follow-ups across all quotations, next due first. Default: the pending ones."""
    rows = session.exec(
        select(QuotationFollowUp, SalesQuotation, Retailer.name)
        .join(SalesQuotation, SalesQuotation.id == QuotationFollowUp.quotation_id)
        .join(Retailer, Retailer.id == SalesQuotation.retailer_id)
        .where(QuotationFollowUp.distributor_id == user.distributor_id, QuotationFollowUp.status == status_filter)
        .order_by(QuotationFollowUp.due_at, QuotationFollowUp.id).offset(skip).limit(limit)).all()
    return [FollowUpListItem(**FollowUpRead.model_validate(f).model_dump(), quotation_number=q.quotation_number,
                             quotation_status=q.status, retailer_id=q.retailer_id, retailer_name=name,
                             total_amount=q.total_amount) for f, q, name in rows]


@router.get("/{quotation_id}", response_model=QuotationDetail)
def get_quotation(quotation_id: UUID, user: User = Depends(reader), session: Session = Depends(get_session)):
    return _detail(session, quotation_service.get_quotation(session, user.distributor_id, quotation_id))


@router.patch("/{quotation_id}", response_model=QuotationDetail)
def update_quotation(quotation_id: UUID, body: QuotationUpdate, user: User = Depends(writer),
                     session: Session = Depends(get_session)):
    """Only an unsent DRAFT that staff created. A quotation from a conversation follows its order draft."""
    quotation = quotation_service.update_quotation(
        session, user.distributor_id, quotation_id, actor=Actor.user(user),
        items=[(i.product_id, i.quantity) for i in body.items] if body.items is not None else None,
        notes=body.notes, notes_set="notes" in body.model_fields_set, validity_hours=body.validity_hours)
    return _detail(session, quotation)


@router.post("/{quotation_id}/send", response_model=QuotationDetail, status_code=status.HTTP_202_ACCEPTED)
def send_quotation(quotation_id: UUID, body: QuotationSend = Body(default=QuotationSend()),
                   user: User = Depends(writer), session: Session = Depends(get_session)):
    """
    Queue it for WhatsApp. It becomes SENT when the provider accepts the
    message; until then it stays DRAFT, and status_reason says why a
    delivery failed. Repeating while a delivery is pending sends nothing new.
    """
    return _detail(session, quotation_service.send_quotation(
        session, user.distributor_id, quotation_id, actor=Actor.user(user), mark_as_sent=body.mark_as_sent))


@router.post("/{quotation_id}/accept", response_model=QuotationDetail)
def accept_quotation(quotation_id: UUID, user: User = Depends(writer), session: Session = Depends(get_session)):
    """The retailer agreed. The outbox worker then places the order (RECEIVED, to be confirmed by staff)."""
    return _detail(session, quotation_service.accept_quotation(
        session, user.distributor_id, quotation_id, actor=Actor.user(user)))


@router.post("/{quotation_id}/reject", response_model=QuotationDetail)
def reject_quotation(quotation_id: UUID, body: QuotationReject = Body(default=QuotationReject()),
                     user: User = Depends(writer), session: Session = Depends(get_session)):
    return _detail(session, quotation_service.reject_quotation(
        session, user.distributor_id, quotation_id, actor=Actor.user(user), reason=body.reason))


@router.post("/{quotation_id}/convert", response_model=ConversionRead, status_code=status.HTTP_201_CREATED,
             responses={200: {"description": "Already converted; the same order is returned"}})
def convert_quotation(
    quotation_id: UUID, response: Response, body: QuotationConvert = Body(default=QuotationConvert()),
    user: User = Depends(require_permissions(P.QUOTATIONS_WRITE, P.ORDERS_WRITE)),
    session: Session = Depends(get_session),
):
    """
    Place the order at the quoted prices. Stock and credit are checked again.
    The order is RECEIVED: confirm it with POST /orders/{id}/confirm, or
    request approval when `requires_approval` is true.
    """
    result = quotation_service.convert_quotation(
        session, user.distributor_id, quotation_id, actor=Actor.user(user),
        retailer_confirmed_out_of_band=body.retailer_confirmed_out_of_band)
    if not result.created:
        response.status_code = status.HTTP_200_OK
    return ConversionRead(
        quotation=QuotationRead.model_validate(result.quotation), order_id=result.order.id,
        order_number=result.order.order_number, order_status=result.order.status, created=result.created,
        requires_approval=result.requires_approval)


@router.get("/{quotation_id}/follow-ups", response_model=list[FollowUpRead])
def get_follow_ups(quotation_id: UUID, user: User = Depends(reader), session: Session = Depends(get_session)):
    return quotation_service.follow_ups(session, user.distributor_id, quotation_id)


@inquiries_router.get("/", response_model=list[SalesInquiryRead])
def list_inquiries(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    status_filter: InquiryStatus | None = Query(default=None, alias="status"),
    retailer_id: UUID | None = Query(default=None),
    user: User = Depends(reader),
    session: Session = Depends(get_session),
):
    """Buying interest recognised in retailer messages, newest first."""
    statement = (select(SalesInquiry, Retailer.name).join(Retailer, Retailer.id == SalesInquiry.retailer_id)
                 .where(SalesInquiry.distributor_id == user.distributor_id))
    if status_filter is not None:
        statement = statement.where(SalesInquiry.status == status_filter)
    if retailer_id is not None:
        statement = statement.where(SalesInquiry.retailer_id == retailer_id)
    rows = session.exec(statement.order_by(SalesInquiry.created_at.desc(), SalesInquiry.id)
                        .offset(skip).limit(limit)).all()
    return [SalesInquiryRead(**i.model_dump(), retailer_name=name) for i, name in rows]
