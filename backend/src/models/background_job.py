from datetime import datetime
from enum import Enum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, Column, DateTime, Index, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from src.models.base import utc_now


class JobStatus(str, Enum):
    PENDING = "PENDING"        # waiting for run_at
    PROCESSING = "PROCESSING"  # claimed by a worker until locked_until
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"          # attempts exhausted or permanent error (dead letter)
    CANCELLED = "CANCELLED"    # cancelled by a user before it ran


FINISHED_JOB_STATUSES = (JobStatus.SUCCEEDED, JobStatus.FAILED, JobStatus.CANCELLED)


class BackgroundJob(SQLModel, table=True):
    """
    A scheduled, tenant-scoped unit of work (send a notification, run a
    reminder). Unlike an outbox event, which records that something happened,
    a job is a command with a run time: it can be scheduled in the future,
    cancelled and retried. Drained by src.workers.job_worker.

    `idempotency_key` is unique per tenant: enqueueing the same key twice
    returns the first job, so a redelivered event schedules nothing new.
    The payload holds references (ids, types), never message text.
    """

    __tablename__ = "background_jobs"

    __table_args__ = (
        UniqueConstraint("distributor_id", "idempotency_key", name="uq_background_job_idempotency"),
        # The worker's claim query: due PENDING rows, earliest first.
        Index("ix_background_jobs_due", "run_at", postgresql_where=text("status = 'PENDING'")),
        Index("ix_background_jobs_processing_lease", "locked_until",
              postgresql_where=text("status = 'PROCESSING'")),
        Index("ix_background_jobs_distributor_created", "distributor_id", "created_at"),
        Index("ix_background_jobs_distributor_status_run_at", "distributor_id", "status", "run_at"),
        CheckConstraint("attempt_count >= 0", name="ck_background_job_attempts_nonnegative"),
        CheckConstraint("max_attempts >= 1", name="ck_background_job_max_attempts_positive"),
        CheckConstraint("attempt_count <= max_attempts", name="ck_background_job_attempts_within_max"),
        CheckConstraint(
            "(status = 'PROCESSING') = (locked_until IS NOT NULL AND locked_by IS NOT NULL)",
            name="ck_background_job_lock_matches_status",
        ),
        CheckConstraint(
            "(status IN ('SUCCEEDED', 'FAILED', 'CANCELLED')) = (completed_at IS NOT NULL)",
            name="ck_background_job_completed_at",
        ),
    )

    id: UUID = Field(default_factory=uuid4, primary_key=True)
    distributor_id: UUID = Field(foreign_key="distributors.id")

    job_type: str = Field(max_length=100, index=True)
    status: JobStatus = Field(default=JobStatus.PENDING)
    payload: dict[str, Any] = Field(default_factory=dict, sa_column=Column(JSONB, nullable=False))

    run_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True), nullable=False)
    attempt_count: int = Field(default=0)
    max_attempts: int = Field(default=5)
    idempotency_key: str = Field(max_length=200)

    locked_until: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    # Claim token of the worker holding the lease.
    locked_by: str | None = Field(default=None, max_length=100)
    last_error: str | None = Field(default=None, max_length=1000)
    correlation_id: str = Field(max_length=100, index=True)

    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True), nullable=False)
    updated_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True), nullable=False)
    completed_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
