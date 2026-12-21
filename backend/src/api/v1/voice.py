"""
API Functions of a Kipps.AI voice agent (services.voice_service). Called by
the agent during a phone or web call with the X-Voice-Key header, not by
users. The key decides the distributor; user tokens do not work here.

Business outcomes ("which product?", out of stock, unknown caller) answer
200 with ok=false and a `say` sentence, so the agent always has something to
speak. Only a missing or wrong key is an error (401).
"""

from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field
from sqlmodel import Session

from src.core.config import settings
from src.core.database import get_session
from src.services import voice_service
from src.services.exceptions import AuthenticationError
from src.webhooks.rate_limit import limiter


router = APIRouter(prefix="/voice", tags=["Voice agent (Kipps.AI)"])
_key_header = APIKeyHeader(name="X-Voice-Key", scheme_name="VoiceKey", auto_error=False)


def voice_distributor(request: Request, key: str | None = Depends(_key_header),
                      session: Session = Depends(get_session)):
    client = request.client.host if request.client else "unknown"
    if not limiter.allow(f"voice:{client}", settings.VOICE_RATE_LIMIT_PER_MINUTE):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS,
                            detail={"code": "RATE_LIMITED", "message": "Too many requests. Try again in a minute."},
                            headers={"Retry-After": "60"})
    distributor_id = voice_service.distributor_for_key(session, key)
    if distributor_id is None:
        raise AuthenticationError("NOT_AUTHENTICATED", "Not authenticated")
    return distributor_id


class QuoteRequest(BaseModel):
    phone: str = Field(min_length=6, max_length=20, description="The caller's phone number")
    order: str = Field(min_length=1, max_length=voice_service.MAX_ORDER_TEXT,
                       description="Products and quantities, with numbers as digits: '10 cola, 5 chips'")


class AcceptRequest(BaseModel):
    phone: str = Field(min_length=6, max_length=20, description="The caller's phone number")
    quotation_number: str = Field(min_length=1, max_length=30, description="The number given by /voice/quote")


class Item(BaseModel):
    product: str
    quantity: Decimal
    unit: str
    unit_price: Decimal
    line_total: Decimal


class VoiceResponse(BaseModel):
    ok: bool
    status: str
    say: str = Field(description="Speak this to the caller, word for word")
    quotation_number: str | None = None
    total_amount: Decimal | None = None
    items: list[Item] = []


def _response(reply: voice_service.VoiceReply) -> VoiceResponse:
    return VoiceResponse(
        ok=reply.ok, status=reply.status, say=reply.say, quotation_number=reply.quotation_number,
        total_amount=reply.total_amount,
        items=[Item(product=i.product, quantity=i.quantity, unit=i.unit, unit_price=i.unit_price,
                    line_total=i.line_total) for i in reply.items])


@router.post("/quote", response_model=VoiceResponse)
def quote(body: QuoteRequest, distributor_id=Depends(voice_distributor), session: Session = Depends(get_session)):
    """Price the caller's order from the database and issue a quotation (read out, so SENT)."""
    return _response(voice_service.quote(session, distributor_id, phone=body.phone, order=body.order))


@router.post("/accept", response_model=VoiceResponse)
def accept(body: AcceptRequest, distributor_id=Depends(voice_distributor), session: Session = Depends(get_session)):
    """The caller said yes: the order is created for staff to confirm."""
    return _response(voice_service.accept(session, distributor_id, phone=body.phone,
                                          quotation_number=body.quotation_number))
