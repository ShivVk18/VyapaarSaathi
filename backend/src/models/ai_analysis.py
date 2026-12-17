"""
One row per inbound message the AI engine analysed.

It makes /ai/process-message safe to retry (the message id is unique, so
a repeat returns the stored result instead of re-running the model or
re-applying changes) and records every AI decision with its correlation
id: what was understood, by which provider and model, whether the
rule-based fallback was used, what the backend decided and what reply it
suggested.
"""

from datetime import datetime
from enum import Enum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKeyConstraint, Index, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from src.models.base import utc_now
from src.models.order_draft import DecisionOutcome


class AnalysisStatus(str, Enum):
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class EngineAction(str, Enum):
    DRAFT_UPDATED = "DRAFT_UPDATED"
    CLARIFICATION_REQUESTED = "CLARIFICATION_REQUESTED"
    RETAILER_CONFIRMED = "RETAILER_CONFIRMED"
    DRAFT_CANCELLED = "DRAFT_CANCELLED"
    HUMAN_HANDOFF = "HUMAN_HANDOFF"
    NO_ACTION = "NO_ACTION"
    # A stock, price or product question answered from the database.
    ENQUIRY_ANSWERED = "ENQUIRY_ANSWERED"


class AIMessageAnalysis(SQLModel, table=True):
    __tablename__ = "ai_message_analyses"

    __table_args__ = (
        ForeignKeyConstraint(
            ["conversation_id", "distributor_id"],
            ["conversations.id", "conversations.distributor_id"],
            name="fk_ai_analysis_conversation_tenant",
        ),
        CheckConstraint(
            "(status = 'IN_PROGRESS') = (completed_at IS NULL)",
            name="ck_ai_analysis_completed_at",
        ),
        # Recent history of a conversation (escalation policy).
        Index("ix_ai_analysis_conversation_started", "conversation_id", "started_at"),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    distributor_id: UUID = Field(foreign_key="distributors.id", index=True)
    conversation_id: UUID = Field(index=True)
    message_id: UUID = Field(foreign_key="messages.id", unique=True)

    status: AnalysisStatus = Field(default=AnalysisStatus.IN_PROGRESS)
    attempts: int = Field(default=1)

    intent: dict[str, Any] | None = Field(default=None, sa_column=Column(JSONB, nullable=True))
    extraction: dict[str, Any] | None = Field(default=None, sa_column=Column(JSONB, nullable=True))
    source: str | None = Field(default=None, max_length=20)
    provider: str | None = Field(default=None, max_length=50)
    model: str | None = Field(default=None, max_length=100)
    used_fallback: bool = Field(default=False)
    fallback_reason: str | None = Field(default=None, max_length=200)

    action: EngineAction | None = Field(default=None)
    decision: DecisionOutcome | None = Field(default=None)
    draft_id: UUID | None = Field(default=None, foreign_key="order_drafts.id")
    draft_version: int | None = Field(default=None)
    suggested_reply: str | None = Field(default=None, max_length=2000)
    security_flags: list[str] = Field(
        default_factory=list, sa_column=Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    )
    error: str | None = Field(default=None, max_length=500)

    # Observability: which prompt/model produced this, how long it took,
    # the input gate result, why the conversation was escalated (if it was)
    # and a structured trace (stage timings, LLM calls/retries/tokens,
    # validation outcome). No message text, prompts or model answers.
    prompt_version: str | None = Field(default=None, max_length=50)
    model_version: str | None = Field(default=None, max_length=100)
    latency_ms: int | None = Field(default=None, ge=0)
    input_status: str | None = Field(default=None, max_length=30)
    escalation_reason: str | None = Field(default=None, max_length=200)
    trace: dict[str, Any] = Field(
        default_factory=dict, sa_column=Column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    )

    correlation_id: str | None = Field(default=None, max_length=100)
    started_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True), nullable=False)
    completed_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
