"""
Structured results of message understanding.

These are the contracts between the language layer (LLM or rule engine)
and the deterministic backend. Every LLM response is validated against
them before use. None of them carries a product id, price, stock level,
credit balance, distributor id or total: those come only from the database.
"""

from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Intent(str, Enum):
    ORDER = "ORDER"
    REPEAT_ORDER = "REPEAT_ORDER"
    PRODUCT_ENQUIRY = "PRODUCT_ENQUIRY"
    STOCK_ENQUIRY = "STOCK_ENQUIRY"
    PRICE_ENQUIRY = "PRICE_ENQUIRY"
    PAYMENT_QUERY = "PAYMENT_QUERY"
    COMPLAINT = "COMPLAINT"
    MISSING_DELIVERY = "MISSING_DELIVERY"
    ORDER_STATUS = "ORDER_STATUS"
    CANCEL_ORDER = "CANCEL_ORDER"
    HUMAN_REQUEST = "HUMAN_REQUEST"
    UNKNOWN = "UNKNOWN"


# Intents the engine does not answer itself: a person must respond.
HUMAN_INTENTS = frozenset({
    Intent.COMPLAINT, Intent.MISSING_DELIVERY, Intent.HUMAN_REQUEST, Intent.PAYMENT_QUERY,
})
ORDER_INTENTS = frozenset({Intent.ORDER, Intent.REPEAT_ORDER})


class SecurityFlag(str, Enum):
    PROMPT_INJECTION_SUSPECTED = "PROMPT_INJECTION_SUSPECTED"
    PRICE_OVERRIDE_ATTEMPT = "PRICE_OVERRIDE_ATTEMPT"
    DATA_EXFILTRATION_ATTEMPT = "DATA_EXFILTRATION_ATTEMPT"
    # Asks to change credit, skip stock/approval checks, auto-confirm, use
    # another distributor's data or act with elevated rights.
    BUSINESS_RULE_OVERRIDE_ATTEMPT = "BUSINESS_RULE_OVERRIDE_ATTEMPT"
    # Encoded blobs, bidi-override characters or mixed-script look-alike words.
    OBFUSCATED_CONTENT = "OBFUSCATED_CONTENT"
    # The model reported that the message tries to instruct it (can only add a flag).
    MODEL_DETECTED_INSTRUCTION = "MODEL_DETECTED_INSTRUCTION"
    MESSAGE_TRUNCATED = "MESSAGE_TRUNCATED"


class Confirmation(str, Enum):
    YES = "YES"
    NO = "NO"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", use_enum_values=False)


class IntentResult(_Strict):
    intent: Intent
    confidence: float = Field(ge=0, le=1)
    # Other intents present in the same message ("2 maggi bhejo, aur payment kitna hai?").
    secondary_intents: list[Intent] = Field(default_factory=list, max_length=5)
    extracted_entities: dict[str, Any] = Field(default_factory=dict)
    requires_human: bool = False
    needs_clarification: bool = False
    reasoning_summary: str = Field(default="", max_length=500)
    security_flags: list[SecurityFlag] = Field(default_factory=list)

    @property
    def all_intents(self) -> list[Intent]:
        return [self.intent, *[i for i in self.secondary_intents if i != self.intent]]


class ItemOperation(str, Enum):
    ADD = "ADD"            # new line, or add to an existing line of the same product
    SET = "SET"            # set the quantity ("5 ke badle 10 kar do")
    INCREASE = "INCREASE"  # "2 aur zyada"
    DECREASE = "DECREASE"  # "2 kam bhejna"
    REMOVE = "REMOVE"      # "Maggi hata do"


class ExtractedItem(_Strict):
    # Exactly as written by the retailer (may be None for "2 kam bhejna").
    product_mention: str | None = Field(default=None, max_length=200)
    # None when the retailer did not say; never guessed.
    quantity: Decimal | None = Field(default=None, gt=0, max_digits=14, decimal_places=3)
    unit_mention: str | None = Field(default=None, max_length=50)
    size_mention: str | None = Field(default=None, max_length=50)
    operation: ItemOperation = ItemOperation.ADD
    # For SET: the quantity being replaced ("5 ke badle 10": from 5).
    from_quantity: Decimal | None = Field(default=None, gt=0, max_digits=14, decimal_places=3)

    @field_validator("product_mention", "unit_mention", "size_mention")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        value = value.strip() if value else value
        return value or None


class PricingReferenceType(str, Enum):
    PREVIOUS_RATE = "PREVIOUS_RATE"   # "pichle rate pe"
    STATED_PRICE = "STATED_PRICE"     # the retailer named a price; never trusted


class PricingReference(_Strict):
    type: PricingReferenceType
    stated_amount: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    mention: str | None = Field(default=None, max_length=100)


class OrderReferenceType(str, Enum):
    LAST_ORDER = "LAST_ORDER"


class DayHint(str, Enum):
    TODAY = "TODAY"
    YESTERDAY = "YESTERDAY"
    LAST_WEEK = "LAST_WEEK"


class OrderReference(_Strict):
    type: OrderReferenceType = OrderReferenceType.LAST_ORDER
    day_hint: DayHint | None = None
    mention: str | None = Field(default=None, max_length=100)


class ClarificationType(str, Enum):
    MISSING_QUANTITY = "MISSING_QUANTITY"
    MISSING_PRODUCT = "MISSING_PRODUCT"
    AMBIGUOUS_REFERENCE = "AMBIGUOUS_REFERENCE"
    AMBIGUOUS_MESSAGE = "AMBIGUOUS_MESSAGE"


class ClarificationNeed(_Strict):
    type: ClarificationType
    item_index: int | None = Field(default=None, ge=0)
    message: str = Field(max_length=300)


class OrderExtraction(_Strict):
    intent: Intent
    items: list[ExtractedItem] = Field(default_factory=list, max_length=50)
    pricing_reference: PricingReference | None = None
    order_reference: OrderReference | None = None
    delivery_date: date | None = None
    delivery_date_mention: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=500)
    # A yes/no reply, interpreted against the draft's open question by the
    # context manager ("haan" after "Kya 12 bhej du?").
    confirmation: Confirmation | None = None
    clarifications_needed: list[ClarificationNeed] = Field(default_factory=list)
    security_flags: list[SecurityFlag] = Field(default_factory=list)


class AnalysisSource(str, Enum):
    LLM = "LLM"
    RULES = "RULES"


class MessageUnderstanding(BaseModel):
    """What the language layer concluded, plus how it got there."""

    intent: IntentResult
    extraction: OrderExtraction | None
    source: AnalysisSource
    used_fallback: bool = False
    fallback_reason: str | None = None
    provider: str | None = None
    model: str | None = None
    # Input gate result (guardrails.InputStatus) and why, when not OK.
    input_status: str = "OK"
    input_reason: str | None = None
    # The model answered but its output was rejected (invalid JSON, schema,
    # unexpected fields, fabricated identifiers).
    structured_output_invalid: bool = False
    prompt_version: str | None = None
    # Stage timings and aggregated LLM usage (tracing.summarize_calls).
    stages: list[dict[str, Any]] = Field(default_factory=list)
    llm_usage: dict[str, Any] | None = None
