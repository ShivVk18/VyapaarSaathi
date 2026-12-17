from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.models.ai_analysis import EngineAction
from src.models.order_draft import DecisionOutcome, DraftStatus
from src.models.order import OrderStatus
from src.services.ai.product_resolver import ProductResolution
from src.services.ai.schemas import AnalysisSource, IntentResult, OrderExtraction


def _quantity(**kwargs):
    return Field(gt=0, max_digits=14, decimal_places=3, **kwargs)


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- requests -----------------------------------------------------------------

class ProcessMessageRequest(_In):
    message_id: UUID


class ExtractOrderRequest(_In):
    text: str = Field(min_length=1, max_length=4000)


class MentionIn(_In):
    product_mention: str = Field(min_length=1, max_length=200)
    unit_mention: str | None = Field(default=None, max_length=50)
    size_mention: str | None = Field(default=None, max_length=50)


class ResolveProductsRequest(_In):
    mentions: list[MentionIn] = Field(min_length=1, max_length=50)


class ValidateItemIn(_In):
    product_id: UUID
    quantity: Decimal = _quantity()
    unit_mention: str | None = Field(default=None, max_length=50)


class ValidateOrderRequest(_In):
    retailer_id: UUID
    items: list[ValidateItemIn] = Field(min_length=1, max_length=100)
    previous_rate_requested: bool = False


class DraftOperation(_In):
    op: Literal["add", "set_quantity", "set_product", "remove"]
    line_id: str | None = Field(default=None, max_length=32)
    product_id: UUID | None = None
    quantity: Decimal | None = _quantity(default=None)
    unit_mention: str | None = Field(default=None, max_length=50)

    @model_validator(mode="after")
    def _shape(self):
        needs = {"add": ("product_id",), "set_quantity": ("line_id", "quantity"),
                 "set_product": ("line_id", "product_id"), "remove": ("line_id",)}[self.op]
        missing = [f for f in needs if getattr(self, f) is None]
        if missing:
            raise ValueError(f"'{self.op}' requires {', '.join(missing)}")
        return self


class DraftPatchRequest(_In):
    expected_version: int = Field(ge=1)
    operations: list[DraftOperation] = Field(default_factory=list, max_length=100)
    notes: str | None = Field(default=None, max_length=500)


class ClarificationAnswer(_In):
    clarification_id: str = Field(min_length=1, max_length=200)
    product_id: UUID | None = None
    quantity: Decimal | None = _quantity(default=None)
    accept: bool | None = None

    @model_validator(mode="after")
    def _one_answer(self):
        if self.product_id is None and self.quantity is None and self.accept is None:
            raise ValueError("give product_id, quantity or accept")
        return self


class DraftClarifyRequest(_In):
    expected_version: int = Field(ge=1)
    answers: list[ClarificationAnswer] = Field(min_length=1, max_length=50)


class DraftConfirmRequest(_In):
    expected_version: int = Field(ge=1)
    # The retailer confirmed by phone or in person rather than by message.
    retailer_confirmed_out_of_band: bool = False


# --- responses ----------------------------------------------------------------

class ExtractOrderResponse(BaseModel):
    intent: IntentResult
    extraction: OrderExtraction | None
    source: AnalysisSource
    used_fallback: bool
    fallback_reason: str | None


class ResolveProductsResponse(BaseModel):
    results: list[ProductResolution]


class IssueOut(BaseModel):
    code: str
    severity: str
    message: str
    line_id: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class ValidatedLineOut(BaseModel):
    line_id: str
    product_id: UUID | None
    product_name: str | None
    product_unit: str | None
    quantity: Decimal | None
    unit_price: Decimal | None
    price_source: str | None
    subtotal: Decimal | None
    available_quantity: Decimal | None
    issues: list[IssueOut]


class ValidateOrderResponse(BaseModel):
    decision: DecisionOutcome
    lines: list[ValidatedLineOut]
    issues: list[IssueOut]
    clarifications: list[dict[str, Any]]
    warnings: list[dict[str, Any]]
    total_amount: Decimal | None
    credit_limit_exceeded: bool
    suggested_reply: str | None


class DraftLineOut(BaseModel):
    line_id: str
    product_mention: str | None = None
    unit_mention: str | None = None
    size_mention: str | None = None
    quantity: Decimal | None = None
    product_id: UUID | None = None
    product_name: str | None = None
    product_unit: str | None = None
    match_confidence: float | None = None
    matching_method: str | None = None
    unresolved_reason: str | None = None
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    unit_price: Decimal | None = None
    price_source: str | None = None
    subtotal: Decimal | None = None
    source: str
    repeat_of_order_id: UUID | None = None


class DraftRevisionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    version: int
    change_source: str
    message_id: UUID | None
    actor_user_id: UUID | None
    changes: list[dict[str, Any]]
    decision: DecisionOutcome | None
    total_amount: Decimal | None
    created_at: datetime


class DraftOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    conversation_id: UUID
    retailer_id: UUID
    source_message_id: UUID | None
    status: DraftStatus
    decision: DecisionOutcome | None
    version: int
    lines: list[DraftLineOut]
    clarifications: list[dict[str, Any]]
    warnings: list[dict[str, Any]]
    acknowledged_issues: list[str]
    total_amount: Decimal | None
    pricing_reference: dict[str, Any] | None
    delivery_date: date | None
    notes: str | None
    retailer_confirmed_version: int | None
    order_id: UUID | None
    created_at: datetime
    updated_at: datetime
    revisions: list[DraftRevisionOut] | None = None


class ProcessMessageResponse(BaseModel):
    analysis_id: UUID
    message_id: UUID
    replayed: bool
    intent: dict[str, Any] | None
    extraction: dict[str, Any] | None
    source: str | None
    provider: str | None
    model: str | None
    used_fallback: bool
    fallback_reason: str | None
    action: EngineAction | None
    decision: DecisionOutcome | None
    suggested_reply: str | None
    security_flags: list[str]
    draft_version: int | None
    draft: DraftOut | None
    correlation_id: str | None
    # Set when the engine handed the conversation to a person (NEEDS_HUMAN).
    escalation_reason: str | None = None
    input_status: str | None = None
    prompt_version: str | None = None
    latency_ms: int | None = None


class ConfirmDraftResponse(BaseModel):
    draft: DraftOut
    order_id: UUID
    order_number: str
    order_status: OrderStatus
    replayed: bool
