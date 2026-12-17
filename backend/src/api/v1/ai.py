"""
AI order-processing endpoints. Logic lives in services; these routes only
authenticate, authorise and translate. The tenant always comes from the
authenticated user; ids in bodies are references checked against it.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlmodel import Session, select

from src.core.database import get_session
from src.core.permissions import P
from src.core.security import get_current_active_user, require_permissions
from src.models.ai_analysis import AIMessageAnalysis
from src.models.order_draft import DraftStatus, OrderDraft
from src.models.retailer import Retailer
from src.models.user import User
from src.schemas.ai import (
    ConfirmDraftResponse,
    DraftClarifyRequest,
    DraftConfirmRequest,
    DraftOut,
    DraftPatchRequest,
    DraftRevisionOut,
    ExtractOrderRequest,
    ExtractOrderResponse,
    IssueOut,
    ProcessMessageRequest,
    ProcessMessageResponse,
    ResolveProductsRequest,
    ResolveProductsResponse,
    ValidatedLineOut,
    ValidateOrderRequest,
    ValidateOrderResponse,
)
from src.services import order_draft_service
from src.services.ai import pipeline
from src.services.ai.analyzer import MessageAnalyzer, get_analyzer
from src.services.ai.decision_engine import OrderDecisionService
from src.services.ai.product_resolver import ProductResolver
from src.services.exceptions import InvalidInputError
from src.services.order_validation import STOCK_ISSUES, Issue, LineInput, stock_alternatives, validate_order


router = APIRouter(prefix="/ai", tags=["AI order processing"])


def get_message_analyzer() -> MessageAnalyzer:
    """Dependency so tests can supply an analyzer with a mocked LLM."""
    return get_analyzer()


def _issue(i: Issue) -> IssueOut:
    return IssueOut(code=i.code.value, severity=i.severity.value, message=i.message, line_id=i.line_id,
                    details=i.details)


def _draft_out(session: Session, draft: OrderDraft, *, with_revisions: bool = False) -> DraftOut:
    out = DraftOut.model_validate(draft)
    if with_revisions:
        out.revisions = [DraftRevisionOut.model_validate(r)
                         for r in order_draft_service.revisions(session, draft.distributor_id, draft.id)]
    return out


def _process_out(session: Session, result: pipeline.ProcessResult) -> ProcessMessageResponse:
    a: AIMessageAnalysis = result.analysis
    return ProcessMessageResponse(
        analysis_id=a.id, message_id=a.message_id, replayed=result.replayed, intent=a.intent,
        extraction=a.extraction, source=a.source, provider=a.provider, model=a.model,
        used_fallback=a.used_fallback, fallback_reason=a.fallback_reason, action=a.action, decision=a.decision,
        suggested_reply=a.suggested_reply, security_flags=a.security_flags, draft_version=a.draft_version,
        draft=_draft_out(session, result.draft) if result.draft else None, correlation_id=a.correlation_id,
        escalation_reason=a.escalation_reason, input_status=a.input_status, prompt_version=a.prompt_version,
        latency_ms=a.latency_ms,
    )


@router.post("/process-message", response_model=ProcessMessageResponse,
             dependencies=[Depends(require_permissions(P.ORDERS_WRITE, P.CONVERSATIONS_PARTICIPATE))])
def process_message(
    body: ProcessMessageRequest,
    user: User = Depends(get_current_active_user),
    analyzer: MessageAnalyzer = Depends(get_message_analyzer),
    session: Session = Depends(get_session),
):
    """
    Analyse a stored inbound message and update the conversation's order
    draft. Safe to retry: a processed message returns its stored result.
    Never confirms orders; `suggested_reply` is not sent anywhere.
    """
    result = pipeline.process_message(session, user.distributor_id, body.message_id, user=user, analyzer=analyzer)
    return _process_out(session, result)


@router.post("/extract-order", response_model=ExtractOrderResponse,
             dependencies=[Depends(require_permissions(P.ORDERS_READ))])
def extract_order(body: ExtractOrderRequest, analyzer: MessageAnalyzer = Depends(get_message_analyzer)):
    """Stateless: classify and extract a text. Reads and stores nothing."""
    u = analyzer.understand(body.text)
    return ExtractOrderResponse(intent=u.intent, extraction=u.extraction, source=u.source,
                                used_fallback=u.used_fallback, fallback_reason=u.fallback_reason)


@router.post("/resolve-products", response_model=ResolveProductsResponse,
             dependencies=[Depends(require_permissions(P.CATALOG_READ))])
def resolve_products(
    body: ResolveProductsRequest,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    resolver = ProductResolver(session, user.distributor_id)
    return ResolveProductsResponse(results=[
        resolver.resolve(m.product_mention, size=m.size_mention, unit=m.unit_mention) for m in body.mentions
    ])


@router.post("/validate-order", response_model=ValidateOrderResponse,
             dependencies=[Depends(require_permissions(P.ORDERS_READ, P.PRICING_READ, P.INVENTORY_READ))])
def validate(
    body: ValidateOrderRequest,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """Preview: validates and prices without changing or locking anything."""
    distributor_id = user.distributor_id
    if not session.exec(select(Retailer.id).where(Retailer.id == body.retailer_id,
                                                  Retailer.distributor_id == distributor_id)).first():
        raise InvalidInputError("RETAILER_NOT_FOUND", "Retailer not found")
    lines = [LineInput(line_id=str(n), product_id=i.product_id, quantity=i.quantity, unit_mention=i.unit_mention)
             for n, i in enumerate(body.items, 1)]
    report = validate_order(session, distributor_id, body.retailer_id, lines,
                            previous_rate_requested=body.previous_rate_requested)
    alternatives = {r.line_id: stock_alternatives(session, distributor_id, r, r.quantity)
                    for r in report.lines if r.quantity and any(i.code in STOCK_ISSUES for i in r.issues)}
    decision = OrderDecisionService().decide(
        report, [{"line_id": r.line_id, "product_name": r.product_name} for r in report.lines],
        alternatives=alternatives)
    return ValidateOrderResponse(
        decision=decision.outcome,
        lines=[ValidatedLineOut(
            line_id=r.line_id, product_id=r.product_id, product_name=r.product_name, product_unit=r.product_unit,
            quantity=r.quantity, unit_price=r.unit_price, price_source=r.price_source, subtotal=r.subtotal,
            available_quantity=r.available_quantity, issues=[_issue(i) for i in r.issues],
        ) for r in report.lines],
        issues=[_issue(i) for i in report.issues],
        clarifications=[c.as_dict() for c in decision.clarifications],
        warnings=decision.warnings,
        total_amount=report.total_amount,
        credit_limit_exceeded=report.credit_limit_exceeded,
        suggested_reply=decision.reply,
    )


@router.get("/order-drafts", response_model=list[DraftOut],
            dependencies=[Depends(require_permissions(P.ORDERS_READ))])
def list_drafts(
    conversation_id: UUID | None = Query(default=None),
    retailer_id: UUID | None = Query(default=None),
    status: DraftStatus | None = Query(default=None),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """Drafts of the caller's tenant, newest first, so a conversation view
    can show the order the AI is building without guessing draft ids."""
    stmt = select(OrderDraft).where(OrderDraft.distributor_id == user.distributor_id)
    if conversation_id:
        stmt = stmt.where(OrderDraft.conversation_id == conversation_id)
    if retailer_id:
        stmt = stmt.where(OrderDraft.retailer_id == retailer_id)
    if status:
        stmt = stmt.where(OrderDraft.status == status)
    stmt = stmt.order_by(OrderDraft.created_at.desc(), OrderDraft.id).offset(skip).limit(limit)
    return [_draft_out(session, d) for d in session.exec(stmt).all()]


@router.get("/order-drafts/{draft_id}", response_model=DraftOut,
            dependencies=[Depends(require_permissions(P.ORDERS_READ))])
def get_draft(
    draft_id: UUID,
    include_revisions: bool = Query(default=False),
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    draft = order_draft_service.get_draft(session, user.distributor_id, draft_id)
    return _draft_out(session, draft, with_revisions=include_revisions)


@router.patch("/order-drafts/{draft_id}", response_model=DraftOut,
              dependencies=[Depends(require_permissions(P.ORDERS_WRITE))])
def patch_draft(
    draft_id: UUID,
    body: DraftPatchRequest,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    draft = order_draft_service.patch_draft(
        session, user.distributor_id, draft_id, user=user, expected_version=body.expected_version,
        operations=[op.model_dump() for op in body.operations],
        notes=body.notes, notes_set="notes" in body.model_fields_set,
    )
    return _draft_out(session, draft)


@router.post("/order-drafts/{draft_id}/clarify", response_model=DraftOut,
             dependencies=[Depends(require_permissions(P.ORDERS_WRITE))])
def clarify_draft(
    draft_id: UUID,
    body: DraftClarifyRequest,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    draft = order_draft_service.clarify_draft(
        session, user.distributor_id, draft_id, user=user, expected_version=body.expected_version,
        answers=[a.model_dump() for a in body.answers],
    )
    return _draft_out(session, draft)


@router.post("/order-drafts/{draft_id}/confirm", response_model=ConfirmDraftResponse,
             dependencies=[Depends(require_permissions(P.ORDERS_WRITE))])
def confirm_draft(
    draft_id: UUID,
    body: DraftConfirmRequest,
    user: User = Depends(get_current_active_user),
    session: Session = Depends(get_session),
):
    """
    Place the order through the existing order service (stock reservation,
    ledger, approvals). Requires the retailer's confirmation of this draft
    version. Retrying returns the same order.
    """
    draft, order, replayed = order_draft_service.confirm_draft(
        session, user.distributor_id, draft_id, user=user, expected_version=body.expected_version,
        retailer_confirmed_out_of_band=body.retailer_confirmed_out_of_band,
    )
    return ConfirmDraftResponse(draft=_draft_out(session, draft), order_id=order.id,
                                order_number=order.order_number, order_status=order.status, replayed=replayed)
