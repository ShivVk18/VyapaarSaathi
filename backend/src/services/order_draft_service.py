"""
Order drafts: storage, re-evaluation, user edits and confirmation.

Every change goes through _store(): the lines are re-validated against
the database, the decision recomputed, `version` incremented and an
immutable revision appended. A retailer's "yes" is tied to one version,
so any later change needs a fresh yes.

Confirmation never re-implements order logic. It calls, in order:
  order_service.create_order   (idempotency key "ai-draft:<id>:v<version>")
  order_service.confirm_order  (stock reservation + ledger, under locks)
  or approval_service.request_approval when the credit limit is exceeded.
A retried confirmation reuses the same order instead of creating another.
"""

from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlmodel import Session, select

from src.core.database import atomic
from src.core.request_context import SYSTEM_ACTOR, Actor
from src.models.base import utc_now
from src.models.conversation import Conversation
from src.models.order import Order, OrderStatus
from src.models.order_draft import (
    DecisionOutcome,
    DraftChangeSource,
    DraftStatus,
    OrderDraft,
    OrderDraftRevision,
)
from src.models.quotation import InquiryStatus, QuotationStatus
from src.models.user import User
from src.services import approval_service, order_service, quotation_service, sales_inquiry_service
from src.services.ai.context_manager import AnswerError, ContextManager, DraftLine
from src.services.ai.decision_engine import Decision, OrderDecisionService, check_decision, handoff_decision
from src.services.ai.tracing import log_event
from src.services.ai.product_resolver import ProductResolver
from src.services.audit_service import audit
from src.services.event_service import record_domain_event
from src.services.exceptions import ConflictError, InvalidInputError, NotFoundError, ServiceError
from src.services.order_validation import (
    STOCK_ISSUES,
    IssueCode,
    Severity,
    LineInput,
    ValidationReport,
    stock_alternatives,
    validate_order,
)


CONFIRMABLE = frozenset({DecisionOutcome.READY_FOR_CONFIRMATION, DecisionOutcome.CREDIT_LIMIT_EXCEEDED})
PLACED = frozenset({DraftStatus.CONFIRMED, DraftStatus.PENDING_APPROVAL})


# --- reading ------------------------------------------------------------------

def get_draft(session: Session, distributor_id: UUID, draft_id: UUID, *, lock: bool = False) -> OrderDraft:
    statement = select(OrderDraft).where(OrderDraft.id == draft_id, OrderDraft.distributor_id == distributor_id)
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    draft = session.exec(statement).first()
    if draft is None:
        raise NotFoundError("DRAFT_NOT_FOUND", "Order draft not found")
    return draft


def active_draft(session: Session, distributor_id: UUID, conversation_id: UUID, *, lock: bool = False) -> OrderDraft | None:
    statement = select(OrderDraft).where(
        OrderDraft.distributor_id == distributor_id,
        OrderDraft.conversation_id == conversation_id,
        OrderDraft.status == DraftStatus.ACTIVE,
    )
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return session.exec(statement).first()


def lines_of(draft: OrderDraft) -> list[DraftLine]:
    return [DraftLine.model_validate(line) for line in draft.lines]


def revisions(session: Session, distributor_id: UUID, draft_id: UUID) -> list[OrderDraftRevision]:
    get_draft(session, distributor_id, draft_id)
    return list(session.exec(
        select(OrderDraftRevision)
        .where(OrderDraftRevision.draft_id == draft_id, OrderDraftRevision.distributor_id == distributor_id)
        .order_by(OrderDraftRevision.version)
    ).all())


def summary_lines(draft: OrderDraft | None) -> list[str]:
    """Short text of the draft for the LLM (this conversation's draft only)."""
    if draft is None:
        return []
    return [
        f"{l.get('product_name') or l.get('product_mention')}: {l.get('quantity') or '?'} {l.get('unit_mention') or l.get('product_unit') or ''}".strip()
        for l in draft.lines
    ]


# --- evaluation ---------------------------------------------------------------

def evaluate(
    session: Session,
    distributor_id: UUID,
    retailer_id: UUID,
    lines: list[DraftLine],
    *,
    pricing_reference: dict[str, Any] | None,
    acknowledged: set[str] | list[str],
    human_reason: str | None = None,
) -> tuple[ValidationReport, Decision]:
    reference = pricing_reference or {}
    stated = reference.get("stated_amount") if reference.get("type") == "STATED_PRICE" else None
    report = validate_order(
        session, distributor_id, retailer_id,
        [LineInput(line_id=l.line_id, product_id=l.product_id, quantity=l.quantity, unit_mention=l.unit_mention,
                   product_mention=l.product_mention, unresolved_reason=l.unresolved_reason) for l in lines],
        # Repeats are checked against the rates the retailer paid last time.
        previous_rate_requested=reference.get("type") == "PREVIOUS_RATE" or any(l.source == "REPEAT" for l in lines),
        stated_price=Decimal(str(stated)) if stated is not None else None,
        acknowledged=set(acknowledged),
    )
    from src.services.outbound_message_service import sends_templates_only
    if sends_templates_only():
        # The "send it again?" question cannot reach the retailer as a template.
        # The draft ends in a quotation the retailer still has to accept, so a
        # repeat of a recent order is only noted.
        for issue in report.all_issues:
            if issue.code == IssueCode.DUPLICATE_ORDER:
                issue.severity = Severity.WARNING
    alternatives = {
        r.line_id: stock_alternatives(session, distributor_id, r, r.quantity)
        for r in report.lines
        if r.quantity is not None and any(i.code in STOCK_ISSUES for i in r.issues)
    }
    decision = OrderDecisionService().decide(
        report, [l.dump() for l in lines], alternatives=alternatives, human_reason=human_reason,
    )
    problems = check_decision(report, decision)
    if problems:
        # Never act on a decision that contradicts its own validation.
        log_event("decision_check_failed", distributor_id=distributor_id, outcome=decision.outcome.value,
                  problems=problems)
        decision = handoff_decision(decision.warnings)
        decision.check_failures = problems
    # Price previews on the lines come only from validation (database prices).
    by_id = {r.line_id: r for r in report.lines}
    for line in lines:
        r = by_id.get(line.line_id)
        line.unit_price, line.price_source, line.subtotal = (
            (r.unit_price, r.price_source, r.subtotal) if r else (None, None, None))
    return report, decision


def store(
    session: Session,
    draft: OrderDraft,
    lines: list[DraftLine],
    *,
    source: DraftChangeSource,
    changes: list[dict[str, Any]],
    message_id: UUID | None = None,
    actor_user_id: UUID | None = None,
    human_reason: str | None = None,
    new_version: bool = True,
) -> Decision:
    """Re-evaluate and persist the draft with a new version and revision (caller commits)."""
    report, decision = evaluate(
        session, draft.distributor_id, draft.retailer_id, lines,
        pricing_reference=draft.pricing_reference, acknowledged=draft.acknowledged_issues,
        human_reason=human_reason,
    )
    draft.lines = [l.dump() for l in lines]
    draft.clarifications = [c.as_dict() for c in decision.clarifications]
    draft.warnings = decision.warnings
    draft.total_amount = report.total_amount
    draft.decision = decision.outcome
    if new_version:
        draft.version += 1
        draft.retailer_confirmed_version = None
        draft.retailer_confirmed_message_id = None
        if draft.quote_requested:
            # The quotation described the previous version.
            quotation_service.close_for_draft_in_tx(
                session, draft, status=QuotationStatus.EXPIRED, reason=quotation_service.SUPERSEDED,
                actor=SYSTEM_ACTOR)
    draft.updated_at = utc_now()
    session.add(draft)
    session.flush()
    session.add(OrderDraftRevision(
        distributor_id=draft.distributor_id, draft_id=draft.id, version=draft.version,
        change_source=source, message_id=message_id, actor_user_id=actor_user_id,
        changes=changes, lines=draft.lines, decision=draft.decision, total_amount=draft.total_amount,
    ))
    return decision


def new_draft(session: Session, conversation: Conversation, *, message_id: UUID | None) -> OrderDraft:
    draft = OrderDraft(
        distributor_id=conversation.distributor_id, retailer_id=conversation.retailer_id,
        conversation_id=conversation.id, source_message_id=message_id, version=1,
    )
    session.add(draft)
    session.flush()
    return draft


def _ensure_editable(draft: OrderDraft, expected_version: int | None) -> None:
    if draft.status != DraftStatus.ACTIVE:
        raise ConflictError("DRAFT_NOT_EDITABLE", f"Draft is {draft.status.value}", current_status=draft.status.value)
    if expected_version is not None and expected_version != draft.version:
        raise ConflictError("DRAFT_VERSION_CONFLICT", "The draft changed since it was read; reload it",
                            current_version=draft.version)


def _context(session: Session, draft: OrderDraft) -> ContextManager:
    return ContextManager(session, draft.distributor_id, draft.retailer_id,
                          ProductResolver(session, draft.distributor_id))


# --- user edits ---------------------------------------------------------------

def patch_draft(
    session: Session,
    distributor_id: UUID,
    draft_id: UUID,
    *,
    user: User,
    expected_version: int,
    operations: list[dict[str, Any]],
    notes: str | None = None,
    notes_set: bool = False,
) -> OrderDraft:
    with atomic(session):
        draft = get_draft(session, distributor_id, draft_id, lock=True)
        _ensure_editable(draft, expected_version)
        ctx = _context(session, draft)
        lines = lines_of(draft)
        changes: list[dict[str, Any]] = []
        for op in operations:
            kind = op["op"]
            line = next((l for l in lines if l.line_id == op.get("line_id")), None)
            if kind != "add" and line is None:
                raise InvalidInputError("LINE_NOT_FOUND", "Draft line not found", line_id=op.get("line_id"))
            try:
                if kind == "add":
                    new = DraftLine(quantity=op.get("quantity"), unit_mention=op.get("unit_mention"), source="USER")
                    ctx.set_product(new, op["product_id"])
                    if any(l.product_id == new.product_id for l in lines):
                        raise ConflictError("LINE_EXISTS", "Product is already on the draft; change its quantity instead")
                    new.product_mention = new.product_name
                    lines.append(new)
                    changes.append({"op": "ADD", "line_id": new.line_id, "product_id": str(new.product_id),
                                    "quantity": str(new.quantity) if new.quantity is not None else None})
                elif kind == "set_quantity":
                    before, line.quantity = line.quantity, op["quantity"]
                    if op.get("unit_mention") is not None:
                        line.unit_mention = op["unit_mention"]
                    changes.append({"op": "SET", "line_id": line.line_id, "from": str(before) if before is not None else None,
                                    "to": str(line.quantity)})
                elif kind == "set_product":
                    before = line.product_id
                    ctx.set_product(line, op["product_id"])
                    changes.append({"op": "SET_PRODUCT", "line_id": line.line_id,
                                    "from": str(before) if before else None, "to": str(line.product_id)})
                elif kind == "remove":
                    lines.remove(line)
                    changes.append({"op": "REMOVE", "line_id": line.line_id})
            except AnswerError as exc:
                raise InvalidInputError(str(exc), "Product not found or inactive",
                                        product_id=str(op.get("product_id"))) from None
        if notes_set:
            changes.append({"op": "NOTES"})
            draft.notes = notes
        store(session, draft, lines, source=DraftChangeSource.USER, changes=changes, actor_user_id=user.id)
        audit(session, Actor.user(user), distributor_id, "order_draft.updated", "order_draft", draft.id,
              new_values={"version": draft.version, "changes": changes, "decision": draft.decision})
    session.refresh(draft)
    return draft


def clarify_draft(
    session: Session,
    distributor_id: UUID,
    draft_id: UUID,
    *,
    user: User,
    expected_version: int,
    answers: list[dict[str, Any]],
) -> OrderDraft:
    """Answer the draft's open questions on the retailer's behalf (e.g. after a phone call)."""
    with atomic(session):
        draft = get_draft(session, distributor_id, draft_id, lock=True)
        _ensure_editable(draft, expected_version)
        ctx = _context(session, draft)
        lines = lines_of(draft)
        open_questions = {c["id"]: c for c in draft.clarifications}
        changes: list[dict[str, Any]] = []
        acknowledged = set(draft.acknowledged_issues)
        cancel = False
        for answer in answers:
            clarification = open_questions.get(answer["clarification_id"])
            if clarification is None:
                raise InvalidInputError("CLARIFICATION_NOT_FOUND", "No such open question on this draft version",
                                        clarification_id=answer["clarification_id"])
            try:
                change, ack, cancels = ctx.apply_answer(
                    lines, clarification, product_id=answer.get("product_id"),
                    quantity=answer.get("quantity"), accept=answer.get("accept"),
                )
            except AnswerError as exc:
                raise InvalidInputError(str(exc), "The answer does not fit this question",
                                        clarification_id=answer["clarification_id"]) from None
            if change:
                changes.append(change)
            if ack:
                acknowledged.add(ack)
            cancel = cancel or cancels
        draft.acknowledged_issues = sorted(acknowledged)
        if cancel:
            _cancel(session, draft, source=DraftChangeSource.USER, actor=Actor.user(user), reason="declined by user")
        else:
            store(session, draft, lines, source=DraftChangeSource.USER, changes=changes, actor_user_id=user.id)
        audit(session, Actor.user(user), distributor_id, "order_draft.clarified", "order_draft", draft.id,
              new_values={"version": draft.version, "changes": changes, "decision": draft.decision})
    session.refresh(draft)
    return draft


def _cancel(session: Session, draft: OrderDraft, *, source: DraftChangeSource, actor: Actor,
            reason: str, message_id: UUID | None = None, superseded: bool = False) -> None:
    """`superseded`: replaced by a new request, as opposed to declined."""
    if draft.quote_requested:
        quotation_service.close_for_draft_in_tx(
            session, draft, status=QuotationStatus.EXPIRED if superseded else QuotationStatus.REJECTED,
            reason=quotation_service.SUPERSEDED if superseded else reason, actor=actor)
    sales_inquiry_service.set_status_for_draft(session, draft.id, InquiryStatus.CLOSED)
    draft.status = DraftStatus.CANCELLED
    draft.version += 1
    draft.clarifications = []
    draft.retailer_confirmed_version = None
    draft.updated_at = utc_now()
    session.add(draft)
    session.add(OrderDraftRevision(
        distributor_id=draft.distributor_id, draft_id=draft.id, version=draft.version, change_source=source,
        message_id=message_id, actor_user_id=actor.user_id, changes=[{"op": "CANCEL", "reason": reason}],
        lines=draft.lines, decision=draft.decision, total_amount=draft.total_amount,
    ))
    audit(session, actor, draft.distributor_id, "order_draft.cancelled", "order_draft", draft.id,
          new_values={"reason": reason, "version": draft.version})


cancel_draft = _cancel


# --- confirmation -------------------------------------------------------------

def _finish(session: Session, distributor_id: UUID, draft_id: UUID, order: Order, user: User) -> OrderDraft:
    with atomic(session):
        draft = get_draft(session, distributor_id, draft_id, lock=True)
        if draft.status in PLACED:
            return draft
        placed = DraftStatus.PENDING_APPROVAL if order.status == OrderStatus.PENDING_APPROVAL else DraftStatus.CONFIRMED
        draft.status, draft.order_id = placed, order.id
        if placed == DraftStatus.PENDING_APPROVAL:
            draft.decision = DecisionOutcome.PENDING_APPROVAL
        sales_inquiry_service.set_status_for_draft(session, draft.id, InquiryStatus.CONVERTED)
        draft.version += 1
        draft.updated_at = utc_now()
        session.add(draft)
        session.add(OrderDraftRevision(
            distributor_id=distributor_id, draft_id=draft.id, version=draft.version,
            change_source=DraftChangeSource.SYSTEM, actor_user_id=user.id,
            changes=[{"op": placed.value, "order_id": str(order.id), "order_number": order.order_number}],
            lines=draft.lines, decision=draft.decision, total_amount=draft.total_amount,
        ))
        audit(session, Actor.user(user), distributor_id, "order_draft.confirmed", "order_draft", draft.id,
              new_values={"order_id": order.id, "order_number": order.order_number, "status": placed})
        record_domain_event(session, distributor_id, "order_draft.placed", "order_draft", draft.id, {
            "draft_id": draft.id, "order_id": order.id, "order_number": order.order_number,
            "retailer_id": draft.retailer_id, "status": placed,
        })
    session.refresh(draft)
    return draft


def _confirm_or_request_approval(session: Session, distributor_id: UUID, order: Order, user: User, *,
                                 needs_approval: bool, source: str) -> None:
    """Confirm a RECEIVED order, or route it to approval when it exceeds the credit limit."""
    if not needs_approval:
        try:
            order_service.confirm_order(session, distributor_id, order.id, actor=Actor.user(user))
            return
        except ConflictError as exc:
            if exc.code != "CREDIT_LIMIT_EXCEEDED":
                raise
            # The balance moved since validation: route to approval instead.
    approval_service.request_approval(session, distributor_id, order_id=order.id, user=user,
                                      reason=f"Credit limit exceeded ({source})",
                                      reason_code="CREDIT_LIMIT_EXCEEDED")


def _confirm_quoted(session: Session, distributor_id: UUID, draft_id: UUID, order: Order,
                    user: User) -> tuple[OrderDraft, Order, bool]:
    """
    Second step for a draft whose quotation became an order: staff confirm the
    order. If that fails (stock was sold meanwhile) the order stays RECEIVED.
    """
    _confirm_or_request_approval(session, distributor_id, order, user, needs_approval=False,
                                 source=f"quotation, order draft {draft_id}")
    session.refresh(order)
    with atomic(session):
        draft = get_draft(session, distributor_id, draft_id, lock=True)
        if order.status == OrderStatus.PENDING_APPROVAL:
            draft.status, draft.decision = DraftStatus.PENDING_APPROVAL, DecisionOutcome.PENDING_APPROVAL
            draft.updated_at = utc_now()
            session.add(draft)
    session.refresh(draft)
    return draft, order, False


def confirm_draft(
    session: Session,
    distributor_id: UUID,
    draft_id: UUID,
    *,
    user: User,
    expected_version: int,
    retailer_confirmed_out_of_band: bool = False,
) -> tuple[OrderDraft, Order, bool]:
    """
    Place the order for a draft. Returns (draft, order, replayed). A user
    performs this; the engine never confirms on its own.

    A draft with a live quotation is ordered through that quotation, at the
    quoted prices.
    """
    with atomic(session):
        draft = get_draft(session, distributor_id, draft_id, lock=True)
        quoted_order = None
        if draft.status in PLACED:
            order = session.get(Order, draft.order_id)
            if not (draft.quote_requested and order.status == OrderStatus.RECEIVED):
                return draft, order, True
            quoted_order = order
        else:
            _ensure_editable(draft, expected_version)
        quotation = (quotation_service.live_for_draft(session, draft)
                     if draft.quote_requested and quoted_order is None else None)
        quotation_id = quotation.id if quotation else None
    if quoted_order is not None:
        return _confirm_quoted(session, distributor_id, draft_id, quoted_order, user)
    if quotation_id is not None:
        conversion = quotation_service.convert_quotation(
            session, distributor_id, quotation_id, actor=Actor.user(user),
            retailer_confirmed_out_of_band=retailer_confirmed_out_of_band)
        return _confirm_quoted(session, distributor_id, draft_id, conversion.order, user)

    with atomic(session):
        draft = get_draft(session, distributor_id, draft_id, lock=True)
        _ensure_editable(draft, expected_version)
        if draft.retailer_confirmed_version != draft.version and not retailer_confirmed_out_of_band:
            raise ConflictError(
                "RETAILER_CONFIRMATION_REQUIRED",
                "The retailer has not confirmed this version of the draft",
                current_version=draft.version, retailer_confirmed_version=draft.retailer_confirmed_version,
            )
        # Fresh check right before placing: stock or prices may have moved.
        lines = lines_of(draft)
        report, decision = evaluate(session, distributor_id, draft.retailer_id, lines,
                                    pricing_reference=draft.pricing_reference,
                                    acknowledged=draft.acknowledged_issues)
        if decision.outcome not in CONFIRMABLE:
            store(session, draft, lines, source=DraftChangeSource.SYSTEM,
                  changes=[{"op": "REVALIDATED", "reason": "confirmation attempt"}], actor_user_id=user.id)
            failure = ConflictError("DRAFT_NOT_READY", "The draft cannot be confirmed as it stands",
                                    decision=decision.outcome.value,
                                    clarifications=[c.id for c in decision.clarifications])
        else:
            failure = None
            items = [(l.product_id, l.quantity) for l in lines]
            key = f"ai-draft:{draft.id}:v{draft.version}"
            needs_approval = decision.outcome == DecisionOutcome.CREDIT_LIMIT_EXCEEDED
            notes = draft.notes
            retailer_id = draft.retailer_id
    if failure:
        raise failure

    order, _created = order_service.create_order(
        session, distributor_id, retailer_id=retailer_id, items=items, notes=notes,
        idempotency_key=key, actor=Actor.user(user),
    )
    try:
        if order.status == OrderStatus.RECEIVED:
            _confirm_or_request_approval(session, distributor_id, order, user, needs_approval=needs_approval,
                                         source=f"AI order draft {draft_id}")
        elif order.status in (OrderStatus.CANCELLED, OrderStatus.REJECTED):
            raise ConflictError("ORDER_CLOSED", f"The order for this draft is {order.status.value}",
                                order_id=str(order.id))
    except ServiceError:
        # Do not leave an unconfirmed order behind; the draft stays ACTIVE.
        session.refresh(order)
        if order.status == OrderStatus.RECEIVED:
            order_service.cancel_order(session, distributor_id, order.id, reason="AI draft confirmation failed",
                                       actor=Actor.user(user))
            # A new version gives the next attempt a new idempotency key.
            with atomic(session):
                draft = get_draft(session, distributor_id, draft_id, lock=True)
                store(session, draft, lines_of(draft), source=DraftChangeSource.SYSTEM, actor_user_id=user.id,
                      changes=[{"op": "CONFIRMATION_FAILED", "cancelled_order_id": str(order.id)}])
        raise
    session.refresh(order)
    return _finish(session, distributor_id, draft_id, order, user), order, False
