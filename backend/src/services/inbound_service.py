"""
Automatic AI processing of inbound WhatsApp messages (after a webhook).

    process_inbound()   one stored message: transcribe a voice note if a
                        transcription provider is configured, then run the
                        existing AI pipeline (ai.pipeline.process_message)
                        with deliver_reply=True. The pipeline's own claim
                        makes this safe to call twice: a completed message is
                        replayed, never re-applied.
    process_pending()   recovery sweep for the worker: messages that arrived
                        through a provider (external_message_id set) and are
                        still RECEIVED, FAILED with attempts left, or stuck
                        in PROCESSING past the lease.

Nothing here runs inside the webhook request. Messages created through the
dashboard API (no external id) are never processed automatically.
"""

import logging
from datetime import timedelta
from uuid import UUID

from sqlalchemy import and_, or_
from sqlmodel import Session, select

from src.core.config import settings
from src.core.request_context import correlation_id_var, new_correlation_id
from src.integrations.messaging import TranscriptionProvider, TranscriptionUnavailable
from src.integrations.registry import get_transcription_provider
from src.models.ai_analysis import AIMessageAnalysis, AnalysisStatus
from src.models.base import utc_now
from src.models.message import Message, MessageDirection, MessageProcessingStatus, MessageType
from src.services import message_service
from src.services.ai import pipeline
from src.services.ai.analyzer import MessageAnalyzer
from src.services.ai.tracing import log_event
from src.services.exceptions import ConflictError

logger = logging.getLogger(__name__)
P = MessageProcessingStatus


def _transcript(message: Message, transcriber: TranscriptionProvider) -> str | None:
    if message.message_type != MessageType.AUDIO or not message.media_url:
        return None
    try:
        text = transcriber.transcribe(media_url=message.media_url,
                                      mime_type=(message.message_metadata or {}).get("mime_type"),
                                      language_hint="hi")
    except TranscriptionUnavailable as exc:
        log_event("voice_note_not_transcribed", distributor_id=message.distributor_id, message_id=message.id,
                  provider=transcriber.name, failure_reason=str(exc)[:200])
        return None  # the pipeline routes the audio message to a person
    return text.strip() or None


def process_inbound(
    session: Session,
    distributor_id: UUID,
    message_id: UUID,
    *,
    analyzer: MessageAnalyzer | None = None,
    transcriber: TranscriptionProvider | None = None,
) -> pipeline.ProcessResult | None:
    """Returns the result, or None if another run owns or already finished the message."""
    token = correlation_id_var.set(correlation_id_var.get() or new_correlation_id())
    try:
        message = message_service.get_message(session, distributor_id, message_id)
        if message.direction != MessageDirection.INBOUND:
            return None
        transcript = _transcript(message, transcriber or get_transcription_provider())
        session.rollback()  # no transaction stays open across analysis
        try:
            return pipeline.process_message(session, distributor_id, message_id, user=None, analyzer=analyzer,
                                            deliver_reply=True, transcript=transcript)
        except ConflictError as exc:
            if exc.code in ("ANALYSIS_IN_PROGRESS", "MESSAGE_ALREADY_PROCESSED", "ANALYSIS_SUPERSEDED"):
                return None
            raise
    finally:
        correlation_id_var.reset(token)


def process_inbound_safely(session: Session, distributor_id: UUID, message_id: UUID, **kwargs) -> None:
    """For background tasks and the worker: a failure is recorded by the pipeline and retried by the sweep."""
    try:
        process_inbound(session, distributor_id, message_id, **kwargs)
    except Exception:  # noqa: BLE001
        session.rollback()
        logger.exception("Automatic processing of message %s failed", message_id)


def pending_messages(session: Session, *, limit: int = 50) -> list[tuple[UUID, UUID]]:
    now = utc_now()
    stale = now - timedelta(seconds=settings.AI_PROCESSING_LEASE_SECONDS)
    rows = session.exec(
        select(Message.distributor_id, Message.id)
        .outerjoin(AIMessageAnalysis, AIMessageAnalysis.message_id == Message.id)
        .where(
            Message.direction == MessageDirection.INBOUND,
            Message.external_message_id.is_not(None),
            or_(
                Message.processing_status == P.RECEIVED,
                and_(Message.processing_status == P.FAILED,
                     AIMessageAnalysis.attempts < settings.AI_MAX_UNDERSTANDING_FAILURES),
                and_(Message.processing_status == P.PROCESSING,
                     AIMessageAnalysis.status == AnalysisStatus.IN_PROGRESS,
                     AIMessageAnalysis.started_at < stale),
            ),
        )
        .order_by(Message.created_at)
        .limit(limit)
    ).all()
    session.rollback()
    return [(d, m) for d, m in rows]


def process_pending(session: Session, *, limit: int = 50, **kwargs) -> int:
    pending = pending_messages(session, limit=limit)
    for distributor_id, message_id in pending:
        process_inbound_safely(session, distributor_id, message_id, **kwargs)
    return len(pending)
