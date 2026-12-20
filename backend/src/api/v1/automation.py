"""
Steps of the n8n workflow (docs/n8n-integration-plan.md). Called by a machine
with the X-Automation-Key header, not by users. The key opens nothing else and
user tokens do not work here. The distributor comes from the stored quotation
(and must be AUTOMATION_DISTRIBUTOR_ID if that is set), never from the caller.
"""

import hmac
from uuid import UUID

from fastapi import APIRouter, Depends
from fastapi.security import APIKeyHeader
from sqlmodel import Session

from src.core.config import settings
from src.core.database import get_session
from src.models.distributor import Distributor
from src.models.quotation import SalesQuotation
from src.schemas.automation import (
    FollowUpResponse,
    InquiryFacts,
    NextStepResponse,
    QuotationFacts,
    QuotedItem,
    SaveResponse,
    SendResponse,
)
from src.services import automation_service, quotation_service
from src.services.exceptions import AuthenticationError, NotFoundError


router = APIRouter(prefix="/automation", tags=["Automation (n8n)"])
_key_header = APIKeyHeader(name="X-Automation-Key", scheme_name="AutomationKey", auto_error=False)


def automation_distributor(quotation_id: UUID, key: str | None = Depends(_key_header), session: Session = Depends(get_session)) -> UUID:
    """The distributor this call acts for. Refuses everything unless AUTOMATION_MODE=n8n."""
    expected = settings.AUTOMATION_SERVICE_KEY.get_secret_value() if settings.AUTOMATION_SERVICE_KEY else ""
    if settings.AUTOMATION_MODE == "n8n" and expected and key \
            and hmac.compare_digest(key.encode(), expected.encode()):
        distributor_id = settings.AUTOMATION_DISTRIBUTOR_ID
        if distributor_id is None:
            quotation = session.get(SalesQuotation, quotation_id)
            if quotation is None:
                raise NotFoundError("QUOTATION_NOT_FOUND", "Quotation not found")
            distributor_id = quotation.distributor_id
        distributor = session.get(Distributor, distributor_id)
        if distributor is not None and distributor.is_active:
            return distributor.id
    raise AuthenticationError("NOT_AUTHENTICATED", "Not authenticated")


@router.post("/quotations/{quotation_id}/save", response_model=SaveResponse)
def save(quotation_id: UUID, distributor_id: UUID = Depends(automation_distributor),
         session: Session = Depends(get_session)):
    """SAVE: the retailer, inquiry and quotation go to the CMS. Answers when that is done (502 if it failed)."""
    step, provider, created, inquiry = automation_service.save_contact(session, distributor_id, quotation_id)
    return SaveResponse(
        result=step.result, reason=step.reason, provider=provider, contact_created=created,
        inquiry=InquiryFacts(intent=inquiry.intent, item_count=len(inquiry.items)) if inquiry else None)


@router.post("/quotations/{quotation_id}/send", response_model=SendResponse)
def send(quotation_id: UUID, distributor_id: UUID = Depends(automation_distributor),
         session: Session = Depends(get_session)):
    """ACTION: queue the checked and priced quotation for WhatsApp. Safe to repeat."""
    step = automation_service.send_quotation(session, distributor_id, quotation_id)
    quotation = quotation_service.get_quotation(session, distributor_id, quotation_id)
    return SendResponse(
        result=step.result, reason=step.reason, check_again_at=step.check_again_at,
        quotation=QuotationFacts(
            quotation_number=quotation.quotation_number, status=quotation.status.value,
            total_amount=quotation.total_amount, valid_until=quotation.valid_until,
            items=[QuotedItem(product=i.product_name_snapshot, quantity=i.quantity, unit_price=i.unit_price,
                              subtotal=i.line_total) for i in quotation_service.items_of(session, quotation.id)]))


@router.get("/quotations/{quotation_id}", response_model=NextStepResponse)
def next_step(quotation_id: UUID, distributor_id: UUID = Depends(automation_distributor),
              session: Session = Depends(get_session)):
    """FOLLOW-UP: wait, send the follow-up, or stop."""
    step, quotation = automation_service.next_step(session, distributor_id, quotation_id)
    return NextStepResponse(next=step.result, reason=step.reason, quotation_status=quotation.status.value,
                            check_again_at=step.check_again_at)


@router.post("/quotations/{quotation_id}/follow-up", response_model=FollowUpResponse)
def follow_up(quotation_id: UUID, distributor_id: UUID = Depends(automation_distributor),
              session: Session = Depends(get_session)):
    """FOLLOW-UP: send the one reminder if it is due and still appropriate. Safe to repeat."""
    step = automation_service.send_follow_up(session, distributor_id, quotation_id)
    return FollowUpResponse(result=step.result, reason=step.reason, check_again_at=step.check_again_at)
