"""
Processing one inbound retailer message, end to end.

Three phases, so no LLM call ever runs inside a database transaction:

  1. claim    (short transaction) lock the message, check tenant and type,
              create or re-claim its ai_message_analyses row, mark the
              message PROCESSING, read this conversation's draft summary;
  2. analyse  (no transaction)    sanitise, classify, extract (LLM or rules);
  3. apply    (short transaction) lock conversation and draft, apply the
              extraction, validate, decide, store draft revision, analysis
              result, audit entry and events; mark the message PROCESSED.

Retry safety: the analysis row is unique per message. A completed one is
returned as is (nothing is re-applied); one in progress is refused until
its lease expires; a failed one is re-run. Phase 3 checks that the claim
it holds is still current, so a re-claimed run cannot apply twice.

The engine only builds drafts and replies. It never confirms orders,
reserves stock or posts ledger entries. With deliver_reply=True (messages
that arrived through a webhook) its reply is queued for sending in the same
transaction as the analysis (outbound_message_service). When it
cannot or must not handle a conversation it escalates it to a person
(NEEDS_HUMAN, see escalation) and stops acting on it.

Every run stores a trace on the analysis row (stage timings, LLM usage,
validation outcome, escalation) and logs one structured line per message
(tracing.log_event). Neither contains message text or prompts.
"""

import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.core.config import settings
from src.core.database import atomic
from src.core.request_context import AI_AGENT_ACTOR, current_correlation_id
from src.models.ai_analysis import AIMessageAnalysis, AnalysisStatus, EngineAction
from src.models.outbound_delivery import ReplyKind
from src.models.base import utc_now
from src.models.conversation import Conversation
from src.models.message import Message, MessageDirection, MessageProcessingStatus
from src.models.order_draft import DecisionOutcome, DraftChangeSource, OrderDraft
from src.models.user import User
from src.services import conversation_service, message_service, order_draft_service, outbound_message_service
from src.services.ai.analyzer import MessageAnalyzer, get_analyzer
from src.services.ai.context_manager import ContextManager
from src.services.ai.enquiry import answer_enquiry
from src.services.ai.escalation import EscalationReason, history_escalation, recent_analyses
from src.services.ai.guardrails import InputStatus, verify_reply
from src.services.ai.policy import Band, intent_band
from src.services.ai.product_resolver import ProductResolver
from src.services.ai.schemas import (
    HUMAN_INTENTS,
    ORDER_INTENTS,
    AnalysisSource,
    Intent,
    ItemOperation,
    MessageUnderstanding,
    OrderExtraction,
)
from src.services.ai.tracing import log_event
from src.services.audit_service import audit
from src.services.event_service import record_domain_event
from src.services.exceptions import ConflictError, InvalidInputError
from src.services.order_validation import last_ordered_prices


MAX_REPLY = 2000
ENQUIRY_INTENTS = (Intent.STOCK_ENQUIRY, Intent.PRICE_ENQUIRY, Intent.PRODUCT_ENQUIRY, Intent.ORDER_STATUS)
# Fallback reasons that mean the model could not be used for this message.
_DEGRADED = ("llm_failed",)

REPLY_UNCLEAR = "Maaf kijiye, samajh nahi aaya. Order ke liye product aur quantity likhein, jaise: 2 carton Maggi."
REPLY_WHAT_TO_SEND = "Kya bhejna hai? Product aur quantity likhein, jaise: 2 carton Maggi."
REPLY_NO_DRAFT = "Abhi koi chalu order nahi hai. Kya bhejna hai? Product aur quantity likhein."
REPLY_HANDOFF = "Aapka message hamari team ko bhej diya gaya hai. Woh jaldi aapse sampark karenge."
REPLY_DRAFT_CANCELLED = "Theek hai, ye order cancel kar diya gaya hai."
REPLY_CONFIRMED = "Dhanyavaad! Aapka order confirm karne ke liye team ko bhej diya gaya hai."
REPLY_CONFIRMED_APPROVAL = "Dhanyavaad! Aapka order approval ke liye bhej diya gaya hai. Approval ke baad confirm hoga."
FOLLOWUP_NOTE = "Aapke dusre sawal ka jawab hamari team degi."
REPLY_RULES_NOTE = "Price, credit limit aur stock ke niyam sirf distributor badal sakte hain."

P = MessageProcessingStatus


@dataclass
class ProcessResult:
    analysis: AIMessageAnalysis
    draft: OrderDraft | None
    replayed: bool


@dataclass
class _Claim:
    analysis_id: UUID
    attempts: int
    conversation_id: UUID
    text: str
    draft_summary: list[str]
    message_type: str = "TEXT"


@dataclass
class _Outcome:
    action: EngineAction
    draft: OrderDraft | None = None
    decision: DecisionOutcome | None = None
    reply: str | None = None
    human_reason: str | None = None
    notes: list[str] = field(default_factory=list)
    # Immediate escalation to a person (conversation -> NEEDS_HUMAN).
    escalation: EscalationReason | None = None
    # This message was not understood (input, confidence or degraded model).
    understanding_failure: bool = False
    # Database amounts an enquiry reply may contain (reply guard).
    amounts: set[Decimal] = field(default_factory=set)


# --- phase 1 ------------------------------------------------------------------

def _claim(session: Session, distributor_id: UUID, message_id: UUID, now: datetime,
           transcript: str | None = None) -> _Claim | AIMessageAnalysis:
    with atomic(session):
        message = message_service.get_message(session, distributor_id, message_id, lock=True)
        if message.direction != MessageDirection.INBOUND:
            raise InvalidInputError("MESSAGE_NOT_PROCESSABLE", "Only inbound messages from a retailer can be processed")
        # Empty text and non-text messages are processed too: the input gate
        # asks the retailer to rephrase or hands the message to a person.
        analysis = session.exec(
            select(AIMessageAnalysis)
            .where(AIMessageAnalysis.message_id == message.id, AIMessageAnalysis.distributor_id == distributor_id)
            .with_for_update().execution_options(populate_existing=True)
        ).first()
        if analysis is not None and analysis.status == AnalysisStatus.COMPLETED:
            return analysis
        if analysis is not None and analysis.status == AnalysisStatus.IN_PROGRESS and \
                analysis.started_at > now - timedelta(seconds=settings.AI_PROCESSING_LEASE_SECONDS):
            raise ConflictError("ANALYSIS_IN_PROGRESS", "This message is already being processed; retry later",
                                analysis_id=str(analysis.id))
        if analysis is None:
            if message.processing_status == P.PROCESSED:
                raise ConflictError("MESSAGE_ALREADY_PROCESSED", "This message was already processed")
            analysis = AIMessageAnalysis(
                distributor_id=distributor_id, conversation_id=message.conversation_id, message_id=message.id,
                correlation_id=current_correlation_id(), started_at=now,
            )
        else:  # failed, or a stale claim from a crashed run
            analysis.status, analysis.attempts = AnalysisStatus.IN_PROGRESS, analysis.attempts + 1
            analysis.started_at, analysis.completed_at, analysis.error = now, None, None
            analysis.correlation_id = current_correlation_id() or analysis.correlation_id
        session.add(analysis)

        if message.processing_status in (P.RECEIVED, P.FAILED):
            message.processing_status, message.processed_at, message.processing_error = P.PROCESSING, None, None
            session.add(message)

        draft = order_draft_service.active_draft(session, distributor_id, message.conversation_id)
        session.flush()
        if transcript is not None:
            # A voice note's transcript is analysed as text; the stored audio message is unchanged.
            return _Claim(analysis.id, analysis.attempts, message.conversation_id, transcript,
                          order_draft_service.summary_lines(draft), "TEXT")
        return _Claim(analysis.id, analysis.attempts, message.conversation_id, message.content or "",
                      order_draft_service.summary_lines(draft), message.message_type.value)


def _fail(session: Session, distributor_id: UUID, message_id: UUID, analysis_id: UUID, error: str) -> None:
    """Record a failed attempt. The message stays stored; repeated failures go to a person."""
    session.rollback()
    with atomic(session):
        analysis = session.get(AIMessageAnalysis, analysis_id)
        conversation = (conversation_service.get_conversation(session, distributor_id, analysis.conversation_id, lock=True)
                        if analysis is not None else None)
        analysis = session.get(AIMessageAnalysis, analysis_id, with_for_update=True, populate_existing=True)
        if analysis is not None and analysis.status == AnalysisStatus.IN_PROGRESS:
            analysis.status, analysis.completed_at, analysis.error = AnalysisStatus.FAILED, utc_now(), error[:500]
            if conversation is not None and analysis.attempts >= settings.AI_MAX_UNDERSTANDING_FAILURES:
                if conversation_service.escalate_to_human(
                        session, conversation, reason=f"{EscalationReason.PROCESSING_FAILURES.value}: {error[:200]}",
                        details={"message_id": message_id, "attempts": analysis.attempts}):
                    analysis.escalation_reason = EscalationReason.PROCESSING_FAILURES.value
            session.add(analysis)
        message = message_service.get_message(session, distributor_id, message_id, lock=True)
        if message.processing_status == P.PROCESSING:
            message.processing_status, message.processed_at = P.FAILED, utc_now()
            message.processing_error = error[:500]
            session.add(message)
    log_event("ai_message_failed", distributor_id=distributor_id, message_id=message_id,
              analysis_id=analysis_id, correlation_id=current_correlation_id(), failure_reason=error[:200])


# --- phase 3 ------------------------------------------------------------------

def _join(*parts: str | None) -> str | None:
    text = "\n\n".join(p for p in parts if p)
    return text[:MAX_REPLY] if text else None


def _has_new_lines(extraction: OrderExtraction) -> bool:
    return extraction.order_reference is not None or any(
        i.product_mention and i.operation in (ItemOperation.ADD, ItemOperation.SET, ItemOperation.INCREASE)
        for i in extraction.items
    )


def _decide(session: Session, conversation: Conversation, message: Message, draft: OrderDraft | None,
            u: MessageUnderstanding) -> _Outcome:
    intent = u.intent
    primary = intent.intent
    extraction = u.extraction or OrderExtraction(intent=primary)

    if not conversation_service.ai_may_respond(conversation):
        return _Outcome(EngineAction.NO_ACTION, draft, notes=[f"conversation is {conversation.status.value}; AI does not act"])

    def escalate(reason: EscalationReason, note: str) -> _Outcome:
        return _Outcome(EngineAction.HUMAN_HANDOFF, draft, DecisionOutcome.HUMAN_HANDOFF, REPLY_HANDOFF,
                        human_reason=note, escalation=reason)

    # Input gate (guardrails.validate_input).
    if u.input_status == InputStatus.UNSUPPORTED_TYPE.value:
        return escalate(EscalationReason.UNSUPPORTED_MESSAGE, u.input_reason or "unsupported message type")
    if u.input_status != InputStatus.OK.value:
        return _Outcome(EngineAction.CLARIFICATION_REQUESTED, draft, draft.decision if draft else None,
                        REPLY_UNCLEAR, notes=[f"input {u.input_status}: {u.input_reason}"],
                        understanding_failure=True)

    if intent.extracted_entities.get("dispute"):
        return escalate(EscalationReason.ORDER_DISPUTE, "retailer disputes an order or charge")
    if intent.extracted_entities.get("inconsistent_with_rules"):
        return escalate(EscalationReason.INCONSISTENT_MODEL,
                        "model contradicts rule evidence: " + str(intent.extracted_entities["inconsistent_with_rules"]))

    human_followup = any(i in HUMAN_INTENTS for i in intent.secondary_intents)

    if primary == Intent.CANCEL_ORDER:
        if draft is not None:
            order_draft_service.cancel_draft(session, draft, source=DraftChangeSource.MESSAGE, actor=AI_AGENT_ACTOR,
                                             reason="retailer cancelled", message_id=message.id)
            return _Outcome(EngineAction.DRAFT_CANCELLED, draft, draft.decision, REPLY_DRAFT_CANCELLED)
        # Cancelling a placed order is a business action for staff.
        return escalate(EscalationReason.CANCEL_PLACED_ORDER, "cancel request with no draft")

    if primary in HUMAN_INTENTS:
        return escalate(EscalationReason.HUMAN_INTENT, f"intent {primary.value}")

    band = intent_band(intent.confidence)
    degraded = u.used_fallback and (u.fallback_reason or "").startswith(_DEGRADED)
    # A reply to an open draft ("haan", "20", "250g wala") is interpreted against it.
    answering = draft is not None and primary in (*ORDER_INTENTS, Intent.UNKNOWN) and (
        extraction.confirmation is not None or bool(extraction.items) or bool(draft.clarifications))
    if not answering:
        if primary in ENQUIRY_INTENTS:
            answer = answer_enquiry(session, conversation, u)
            if answer is None:
                return _Outcome(EngineAction.NO_ACTION, draft, notes=[f"{primary.value} left for staff"])
            action = EngineAction.CLARIFICATION_REQUESTED if answer.clarification else EngineAction.ENQUIRY_ANSWERED
            return _Outcome(action, draft, draft.decision if draft else None, answer.reply,
                            notes=[f"{primary.value} answered from the database"], amounts=answer.amounts)
        if degraded and primary == Intent.UNKNOWN:
            # The model is unavailable and the rules cannot tell: a person reviews the stored message.
            return escalate(EscalationReason.LLM_UNAVAILABLE, f"model unavailable ({u.fallback_reason})")
        if primary not in ORDER_INTENTS or band == Band.LOW:
            return _Outcome(EngineAction.CLARIFICATION_REQUESTED, draft, draft.decision if draft else None,
                            REPLY_UNCLEAR, notes=[f"intent {primary.value}, confidence band {band.value}"],
                            understanding_failure=True)
        if band == Band.MEDIUM and not _has_new_lines(extraction) and not extraction.items:
            return _Outcome(EngineAction.CLARIFICATION_REQUESTED, draft, draft.decision if draft else None,
                            REPLY_WHAT_TO_SEND, notes=["medium confidence without order content"])

    ctx = ContextManager(session, conversation.distributor_id, conversation.retailer_id,
                         ProductResolver(session, conversation.distributor_id))
    is_new = False
    if draft is None:
        if not _has_new_lines(extraction):
            reply = REPLY_NO_DRAFT if extraction.items or extraction.confirmation else REPLY_WHAT_TO_SEND
            return _Outcome(EngineAction.CLARIFICATION_REQUESTED, None, None, reply)
        only_repeat = extraction.order_reference is not None and not any(i.product_mention for i in extraction.items)
        if only_repeat:
            order, candidates = ctx.find_reference_order(extraction.order_reference.day_hint)
            if order is None:
                reply = ("Kaunsa order repeat karna hai? " + ", ".join(o.order_number for o in candidates[:5])
                         if candidates else "Pichla order nahi mila. Kripya batayein kya bhejna hai.")
                return _Outcome(EngineAction.CLARIFICATION_REQUESTED, None, None, reply)
        draft = order_draft_service.new_draft(session, conversation, message_id=message.id)
        is_new = True

    result = ctx.apply(lines=order_draft_service.lines_of(draft), clarifications=draft.clarifications,
                       decision=draft.decision, extraction=extraction, raw_text=message.content or "")

    if extraction.pricing_reference is not None:
        draft.pricing_reference = extraction.pricing_reference.model_dump(mode="json")
        result.changes.append({"op": "PRICING_REFERENCE", "type": extraction.pricing_reference.type.value})
    if extraction.delivery_date is not None and extraction.delivery_date != draft.delivery_date:
        draft.delivery_date = extraction.delivery_date
        result.changes.append({"op": "DELIVERY_DATE", "date": extraction.delivery_date.isoformat()})
    if result.acknowledged:
        draft.acknowledged_issues = sorted({*draft.acknowledged_issues, *result.acknowledged})
    followup = FOLLOWUP_NOTE if human_followup else None

    if result.cancel_draft:
        order_draft_service.cancel_draft(session, draft, source=DraftChangeSource.MESSAGE, actor=AI_AGENT_ACTOR,
                                         reason="retailer declined", message_id=message.id)
        return _Outcome(EngineAction.DRAFT_CANCELLED, draft, draft.decision, _join(REPLY_DRAFT_CANCELLED, followup))

    if result.retailer_confirmed and not result.changed:
        draft.retailer_confirmed_version = draft.version
        draft.retailer_confirmed_message_id = message.id
        draft.updated_at = utc_now()
        session.add(draft)
        reply = REPLY_CONFIRMED_APPROVAL if draft.decision == DecisionOutcome.CREDIT_LIMIT_EXCEEDED else REPLY_CONFIRMED
        return _Outcome(EngineAction.RETAILER_CONFIRMED, draft, draft.decision, _join(reply, followup))

    if result.changed or is_new:
        decision = order_draft_service.store(
            session, draft, result.lines, source=DraftChangeSource.MESSAGE, changes=result.changes,
            message_id=message.id, new_version=not is_new,
        )
        if decision.check_failures:
            return _Outcome(EngineAction.HUMAN_HANDOFF, draft, DecisionOutcome.HUMAN_HANDOFF, REPLY_HANDOFF,
                            human_reason="decision check failed: " + "; ".join(decision.check_failures),
                            escalation=EscalationReason.DECISION_CHECK_FAILED)
        action = (EngineAction.DRAFT_UPDATED if decision.outcome in order_draft_service.CONFIRMABLE
                  else EngineAction.CLARIFICATION_REQUESTED)
        return _Outcome(action, draft, decision.outcome, _join(*result.questions, decision.reply, followup),
                        human_reason="secondary intent needs staff" if human_followup else None)

    # Nothing could be applied: repeat what is still open.
    pending = draft.clarifications[0]["question"] if draft.clarifications else None
    return _Outcome(EngineAction.CLARIFICATION_REQUESTED, draft, draft.decision,
                    _join(*(result.questions or [pending or REPLY_UNCLEAR]), followup))


_RULE_FLAGS = {"PRICE_OVERRIDE_ATTEMPT", "BUSINESS_RULE_OVERRIDE_ATTEMPT", "PROMPT_INJECTION_SUSPECTED",
               "MODEL_DETECTED_INSTRUCTION"}


def _allowed_amounts(session: Session, draft: OrderDraft | None) -> set[Decimal]:
    """
    Amounts a reply may mention, all read from the database: the draft's
    prices, subtotals and total, and the retailer's last paid prices for
    its products (shown when a rate changed since the last order).
    """
    if draft is None:
        return set()
    amounts = {Decimal(str(draft.total_amount))} if draft.total_amount is not None else set()
    product_ids = []
    for line in draft.lines or []:
        for key in ("unit_price", "subtotal"):
            if line.get(key) is not None:
                amounts.add(Decimal(str(line[key])))
        if line.get("product_id"):
            product_ids.append(UUID(str(line["product_id"])))
    amounts |= set(last_ordered_prices(session, draft.distributor_id, draft.retailer_id, product_ids).values())
    return amounts


def _reply_kind(outcome: _Outcome, intent: Intent) -> ReplyKind:
    if outcome.escalation is not None or outcome.action == EngineAction.HUMAN_HANDOFF:
        return ReplyKind.HANDOFF_NOTICE
    if outcome.action == EngineAction.ENQUIRY_ANSWERED:
        return {Intent.STOCK_ENQUIRY: ReplyKind.STOCK, Intent.PRICE_ENQUIRY: ReplyKind.PRICING,
                Intent.PRODUCT_ENQUIRY: ReplyKind.PRICING}.get(intent, ReplyKind.TEXT)
    if outcome.decision in (DecisionOutcome.OUT_OF_STOCK, DecisionOutcome.ALTERNATIVE_AVAILABLE):
        return ReplyKind.STOCK
    if outcome.action == EngineAction.CLARIFICATION_REQUESTED:
        return ReplyKind.FALLBACK if outcome.understanding_failure else ReplyKind.CLARIFICATION
    if outcome.action == EngineAction.DRAFT_UPDATED:
        return ReplyKind.ORDER_SUMMARY
    if outcome.action == EngineAction.RETAILER_CONFIRMED:
        return ReplyKind.ORDER_CONFIRMATION
    return ReplyKind.TEXT


def _apply(session: Session, distributor_id: UUID, message_id: UUID, claim: _Claim,
           u: MessageUnderstanding, user: User | None, deliver_reply: bool = False) -> ProcessResult:
    started = time.monotonic()
    with atomic(session):
        # Serialises processing per conversation (draft creation and edits).
        conversation = conversation_service.get_conversation(session, distributor_id, claim.conversation_id, lock=True)
        analysis = session.get(AIMessageAnalysis, claim.analysis_id, with_for_update=True, populate_existing=True)
        if analysis is None or analysis.status != AnalysisStatus.IN_PROGRESS or analysis.attempts != claim.attempts:
            raise ConflictError("ANALYSIS_SUPERSEDED", "This processing attempt was superseded by another")
        message = message_service.get_message(session, distributor_id, message_id, lock=True)
        draft = order_draft_service.active_draft(session, distributor_id, conversation.id, lock=True)
        before = (draft.id, draft.version) if draft else None

        outcome = _decide(session, conversation, message, draft, u)
        flags = [f.value for f in u.intent.security_flags]
        now = utc_now()

        # Progress: the draft was created, changed, confirmed or cancelled.
        after = (outcome.draft.id, outcome.draft.version) if outcome.draft else None
        progressed = after != before or outcome.action in (
            EngineAction.RETAILER_CONFIRMED, EngineAction.DRAFT_CANCELLED, EngineAction.DRAFT_UPDATED)
        stalled = outcome.action == EngineAction.CLARIFICATION_REQUESTED and not progressed

        escalation_details: dict[str, Any] = {}
        if outcome.escalation is None and conversation_service.ai_may_respond(conversation) \
                and outcome.action != EngineAction.NO_ACTION:
            history = recent_analyses(session, distributor_id, conversation.id, exclude_id=analysis.id)
            triggered = history_escalation(history, stalled=stalled,
                                           understanding_failure=outcome.understanding_failure, flags=flags, now=now)
            if triggered:
                reason, escalation_details = triggered
                outcome.escalation, outcome.action = reason, EngineAction.HUMAN_HANDOFF
                outcome.decision, outcome.reply = DecisionOutcome.HUMAN_HANDOFF, REPLY_HANDOFF
                outcome.human_reason = f"{reason.value}: {escalation_details}"
        escalated = False
        if outcome.escalation is not None:
            escalated = conversation_service.escalate_to_human(
                session, conversation, reason=f"{outcome.escalation.value}: {outcome.human_reason or ''}",
                details={"message_id": message.id, "analysis_id": analysis.id,
                         "escalation_reason": outcome.escalation.value, **escalation_details})

        if flags and set(flags) & _RULE_FLAGS and outcome.action in (
                EngineAction.DRAFT_UPDATED, EngineAction.CLARIFICATION_REQUESTED):
            outcome.reply = _join(outcome.reply, REPLY_RULES_NOTE)
        reply, reply_problems = verify_reply(
            outcome.reply, allowed_amounts=_allowed_amounts(session, outcome.draft) | outcome.amounts)
        if reply_problems:
            outcome.notes.append("reply replaced: " + ", ".join(reply_problems))
        outcome.reply = reply

        latency_ms = int((time.monotonic() - started) * 1000) + sum(st.get("duration_ms", 0) for st in u.stages)
        usage = u.llm_usage or {}
        trace: dict[str, Any] = {
            "stages": [*u.stages, {"stage": "apply", "duration_ms": int((time.monotonic() - started) * 1000),
                                   "outcome": outcome.action.value}],
            "confidence_band": intent_band(u.intent.confidence).value,
            "stalled": stalled,
            "understanding_failure": outcome.understanding_failure,
            "escalated": escalated,
            "structured_output_invalid": u.structured_output_invalid,
            "validation": {"decision": outcome.decision.value if outcome.decision else None,
                           "draft_version": outcome.draft.version if outcome.draft else None},
            "reply_guard": reply_problems,
            "llm": {k: v for k, v in usage.items() if k != "calls"},
            "llm_calls": usage.get("calls", []),
        }

        analysis.intent = u.intent.model_dump(mode="json")
        analysis.extraction = u.extraction.model_dump(mode="json") if u.extraction else None
        analysis.source, analysis.provider, analysis.model = u.source.value, u.provider, u.model
        analysis.used_fallback, analysis.fallback_reason = u.used_fallback, (u.fallback_reason or None)
        analysis.action, analysis.decision = outcome.action, outcome.decision
        analysis.draft_id = outcome.draft.id if outcome.draft else None
        analysis.draft_version = outcome.draft.version if outcome.draft else None
        analysis.suggested_reply = outcome.reply
        analysis.security_flags = flags
        analysis.prompt_version, analysis.model_version = u.prompt_version, usage.get("model_version")
        analysis.latency_ms, analysis.input_status = latency_ms, u.input_status
        analysis.escalation_reason = outcome.escalation.value if outcome.escalation else None
        if deliver_reply and outcome.reply:
            delivery = outbound_message_service.queue_reply(
                session, conversation, text=outcome.reply, kind=_reply_kind(outcome, u.intent.intent),
                idempotency_key=f"ai-reply:{message.id}")
            trace["reply_delivery"] = {"delivery_id": str(delivery.id), "kind": delivery.kind.value} if delivery else None
        analysis.trace = trace
        analysis.status, analysis.completed_at = AnalysisStatus.COMPLETED, now
        session.add(analysis)

        if message.processing_status == P.PROCESSING:
            message.processing_status, message.processed_at = P.PROCESSED, now
            session.add(message)

        facts: dict[str, Any] = {
            "message_id": message.id, "conversation_id": conversation.id, "retailer_id": conversation.retailer_id,
            "intent": u.intent.intent, "confidence": u.intent.confidence, "action": outcome.action,
            "decision": outcome.decision, "draft_id": analysis.draft_id, "draft_version": analysis.draft_version,
            "source": u.source, "provider": u.provider, "model": u.model, "used_fallback": u.used_fallback,
            "security_flags": flags, "requested_by_user_id": user.id if user else None, "prompt_version": u.prompt_version,
            "escalation_reason": analysis.escalation_reason,
        }
        audit(session, AI_AGENT_ACTOR, distributor_id, "ai.message_processed", "ai_message_analysis", analysis.id,
              new_values=facts, description="; ".join(outcome.notes) or None)
        if outcome.human_reason:
            record_domain_event(session, distributor_id, "ai.human_handoff_recommended", "conversation",
                                conversation.id, {**facts, "reason": outcome.human_reason})
        if outcome.decision in (DecisionOutcome.OUT_OF_STOCK, DecisionOutcome.ALTERNATIVE_AVAILABLE):
            # Staff notification (STOCK_EXCEPTION); one per draft, see notification handlers.
            record_domain_event(session, distributor_id, "inventory.stock_exception", "conversation",
                                conversation.id, {"conversation_id": conversation.id,
                                                  "retailer_id": conversation.retailer_id,
                                                  "message_id": message.id, "draft_id": analysis.draft_id,
                                                  "decision": outcome.decision})
        if flags:
            record_domain_event(session, distributor_id, "ai.security_flagged", "ai_message_analysis",
                                analysis.id, {"message_id": message.id, "flags": flags})
    log_event(
        "ai_message_processed", correlation_id=analysis.correlation_id, distributor_id=distributor_id,
        conversation_id=conversation.id, message_id=message_id, analysis_id=analysis.id,
        provider=u.provider, model=u.model, model_version=analysis.model_version, prompt_version=u.prompt_version,
        stage="complete", duration_ms=latency_ms, input_status=u.input_status, intent=u.intent.intent.value,
        source=u.source.value, used_fallback=u.used_fallback, fallback_reason=u.fallback_reason,
        validation_outcome=analysis.decision.value if analysis.decision else None, action=analysis.action.value,
        retry_count=usage.get("llm_retries", 0), invalid_outputs=usage.get("llm_invalid_outputs", 0),
        escalation_reason=analysis.escalation_reason, security_flags=flags,
    )
    session.refresh(analysis)
    draft = outcome.draft
    if draft is not None:
        session.refresh(draft)
    return ProcessResult(analysis, draft, replayed=False)


def process_message(
    session: Session,
    distributor_id: UUID,
    message_id: UUID,
    *,
    user: User | None,
    analyzer: MessageAnalyzer | None = None,
    now: datetime | None = None,
    deliver_reply: bool = False,
    transcript: str | None = None,
) -> ProcessResult:
    """
    `user` is the staff member who asked (API), or None when the message is
    processed automatically after a webhook. `deliver_reply` queues the reply
    for the retailer; `transcript` replaces a voice note's empty text.
    """
    claim = _claim(session, distributor_id, message_id, now or utc_now(), transcript)
    if isinstance(claim, AIMessageAnalysis):
        draft = order_draft_service.get_draft(session, distributor_id, claim.draft_id) if claim.draft_id else None
        return ProcessResult(claim, draft, replayed=True)

    analyzer = analyzer or get_analyzer()
    try:
        understanding = analyzer.understand(claim.text, draft_lines=claim.draft_summary, now=now,
                                            message_type=claim.message_type)
    except Exception as exc:  # unexpected (provider errors already fall back to rules)
        _fail(session, distributor_id, message_id, claim.analysis_id, f"analysis failed: {type(exc).__name__}")
        raise

    for attempt in (1, 2):
        try:
            return _apply(session, distributor_id, message_id, claim, understanding, user, deliver_reply)
        except IntegrityError as exc:
            # A concurrent run created the conversation's draft first: apply to it.
            if attempt == 1 and "uq_order_draft_active_per_conversation" in str(exc.orig):
                continue
            _fail(session, distributor_id, message_id, claim.analysis_id, "database conflict")
            raise
        except ConflictError as exc:
            if exc.code != "ANALYSIS_SUPERSEDED":
                _fail(session, distributor_id, message_id, claim.analysis_id, exc.code)
            raise
        except Exception as exc:
            _fail(session, distributor_id, message_id, claim.analysis_id, f"apply failed: {type(exc).__name__}")
            raise
    raise AssertionError("unreachable")
