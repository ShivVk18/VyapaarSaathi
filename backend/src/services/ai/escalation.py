"""
When the AI engine stops and hands a conversation to a person.

Immediate escalation (decided per message in the pipeline):
  HUMAN_INTENT            complaint, missing delivery, payment question, asks for a person
  ORDER_DISPUTE           "maine ye order nahi diya", "not my order", over-charged
  UNSUPPORTED_MESSAGE     image, voice note, document
  INCONSISTENT_MODEL      the model contradicts strong rule evidence (order vs complaint ...)
  LLM_UNAVAILABLE         provider down / output rejected and the rules cannot understand it
  DECISION_CHECK_FAILED   a decision contradicted its own validation report
  CANCEL_PLACED_ORDER     cancellation with no draft: affects a placed order

From recent history of the same conversation (this module):
  STALLED_CLARIFICATION   AI_MAX_STALLED_CLARIFICATIONS questions in a row with no progress
                          (ambiguous product, unclear quantity, unanswered option)
  UNDERSTANDING_FAILURES  AI_MAX_UNDERSTANDING_FAILURES messages in a row not understood
                          (empty/malformed, low confidence, degraded)
  REPEATED_SECURITY_FLAGS AI_MAX_SECURITY_FLAGS flagged messages within 24 hours
  PROCESSING_FAILURES     the same message failed processing repeatedly

Credit-limit excess is not an escalation of the conversation: confirmation
routes the order to the existing approval workflow, where a person decides.

Escalating moves the conversation ACTIVE -> NEEDS_HUMAN (conversation
event, audit entry, domain event). The original message is untouched and
linked from the analysis record. The AI acts only on ACTIVE conversations,
so it cannot override what staff decide afterwards.
"""

from datetime import datetime, timedelta
from enum import Enum
from typing import Any
from uuid import UUID

from sqlmodel import Session, col, select

from src.core.config import settings
from src.models.ai_analysis import AIMessageAnalysis, AnalysisStatus
from src.services.ai.guardrails import ATTACK_FLAGS


class EscalationReason(str, Enum):
    HUMAN_INTENT = "HUMAN_INTENT"
    ORDER_DISPUTE = "ORDER_DISPUTE"
    UNSUPPORTED_MESSAGE = "UNSUPPORTED_MESSAGE"
    INCONSISTENT_MODEL = "INCONSISTENT_MODEL"
    LLM_UNAVAILABLE = "LLM_UNAVAILABLE"
    DECISION_CHECK_FAILED = "DECISION_CHECK_FAILED"
    CANCEL_PLACED_ORDER = "CANCEL_PLACED_ORDER"
    STALLED_CLARIFICATION = "STALLED_CLARIFICATION"
    UNDERSTANDING_FAILURES = "UNDERSTANDING_FAILURES"
    REPEATED_SECURITY_FLAGS = "REPEATED_SECURITY_FLAGS"
    PROCESSING_FAILURES = "PROCESSING_FAILURES"


_HISTORY = 20


def recent_analyses(session: Session, distributor_id: UUID, conversation_id: UUID,
                    exclude_id: UUID | None) -> list[AIMessageAnalysis]:
    """Completed analyses of this conversation, newest first."""
    query = (
        select(AIMessageAnalysis)
        .where(AIMessageAnalysis.distributor_id == distributor_id,
               AIMessageAnalysis.conversation_id == conversation_id,
               AIMessageAnalysis.status == AnalysisStatus.COMPLETED)
        .order_by(col(AIMessageAnalysis.started_at).desc())
        .limit(_HISTORY)
    )
    if exclude_id is not None:
        query = query.where(AIMessageAnalysis.id != exclude_id)
    return list(session.exec(query).all())


def _streak(history: list[AIMessageAnalysis], key: str) -> int:
    count = 0
    for analysis in history:
        # A human took over and returned the conversation in between: start again.
        if (analysis.trace or {}).get("escalated"):
            break
        if (analysis.trace or {}).get(key):
            count += 1
        else:
            break
    return count


def history_escalation(
    history: list[AIMessageAnalysis],
    *,
    stalled: bool,
    understanding_failure: bool,
    flags: list[str],
    now: datetime,
) -> tuple[EscalationReason, dict[str, Any]] | None:
    """Escalation triggered by this message together with recent ones."""
    if understanding_failure:
        streak = 1 + _streak(history, "understanding_failure")
        if streak >= settings.AI_MAX_UNDERSTANDING_FAILURES:
            return EscalationReason.UNDERSTANDING_FAILURES, {"consecutive": streak}
    if stalled:
        streak = 1 + _streak(history, "stalled")
        if streak >= settings.AI_MAX_STALLED_CLARIFICATIONS:
            return EscalationReason.STALLED_CLARIFICATION, {"consecutive": streak}
    if set(flags) & ATTACK_FLAGS:
        since = now - timedelta(hours=24)
        earlier = 0
        for a in history:
            if (a.trace or {}).get("escalated") or a.started_at < since:
                break
            earlier += bool(set(a.security_flags or []) & ATTACK_FLAGS)
        if earlier + 1 >= settings.AI_MAX_SECURITY_FLAGS:
            return EscalationReason.REPEATED_SECURITY_FLAGS, {"flagged_messages_24h": earlier + 1}
    return None
