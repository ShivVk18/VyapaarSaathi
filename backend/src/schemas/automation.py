"""Responses for the n8n workflow. They carry no names, phone numbers or message text: n8n stores them."""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel


class InquiryFacts(BaseModel):
    intent: str
    item_count: int


class SaveResponse(BaseModel):
    result: Literal["SAVED", "SKIPPED"]
    reason: str | None
    provider: str | None
    contact_created: bool
    inquiry: InquiryFacts | None


class QuotedItem(BaseModel):
    product: str
    quantity: Decimal
    unit_price: Decimal
    subtotal: Decimal


class QuotationFacts(BaseModel):
    quotation_number: str
    status: str
    total_amount: Decimal
    valid_until: datetime
    items: list[QuotedItem]


class SendResponse(BaseModel):
    result: Literal["QUEUED", "ALREADY_QUEUED", "SKIPPED"]
    reason: str | None
    quotation: QuotationFacts
    check_again_at: datetime | None


class NextStepResponse(BaseModel):
    next: Literal["WAIT", "FOLLOW_UP", "DONE"]
    reason: str | None
    quotation_status: str
    check_again_at: datetime | None


class FollowUpResponse(BaseModel):
    result: Literal["QUEUED", "ALREADY_QUEUED", "SKIPPED", "DEFERRED"]
    reason: str | None
    check_again_at: datetime | None
