"""
Background jobs: enqueue, claim, run, finalise, and manual recovery. Used by
src.workers.job_worker. Same concurrency model as the outbox
(services.outbox_service), whose backoff and error sanitising it reuses.

Lifecycle of a BackgroundJob:

    PENDING ──claim──> PROCESSING ──handler ok──────────────────> SUCCEEDED
       ^  │                │
       │  │                ├─error, attempts < max ──> PENDING (run_at = now + backoff)
       │  │                ├─error, attempts = max ──> FAILED   (dead letter)
       │  │                ├─PermanentJobError ──────> FAILED
       │  │                ├─DeferJob ───────────────> PENDING (run_at = deferred time,
       │  │                │                                    attempt not counted)
       │  │                └─lease expired (crash) ──> PENDING / FAILED
       │  └──cancel (user)──> CANCELLED
       └──retry (user)────── FAILED

Concurrency and crash safety:
  - claim_batch() locks due PENDING rows with FOR UPDATE SKIP LOCKED, marks
    them PROCESSING with a lease (locked_until, locked_by) and commits, so
    concurrent workers never claim the same job and no lock is held while
    handlers run. Attempts are counted at claim time: a job that crashes the
    worker still runs out of attempts.
  - The handler's effects and SUCCEEDED commit in one transaction, after
    re-checking that this worker still holds the lease. A worker whose lease
    expired (and whose job another worker reclaimed) rolls back instead, so
    a job's database effects happen exactly once.
  - External effects (WhatsApp) are not made here: notification jobs queue
    an OutboundDelivery, which the outbox worker sends idempotently.
"""

import logging
import time
from collections.abc import Collection
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.core.config import settings
from src.core.database import atomic
from src.core.request_context import (
    Actor,
    causation_id_var,
    correlation_id_var,
    current_correlation_id,
    new_correlation_id,
)
from src.jobs.registry import (
    DeferJob,
    JobContext,
    JobRegistry,
    PermanentJobError,
    default_job_registry,
)
from src.models.background_job import BackgroundJob, JobStatus
from src.models.base import utc_now
from src.services.ai.tracing import log_event
from src.services.audit_service import audit, to_jsonable
from src.services.exceptions import ConflictError, NotFoundError
from src.services.outbox_service import MAX_ERROR_LENGTH, backoff_delay, describe_error


logger = logging.getLogger(__name__)

J = JobStatus


class LeaseLost(Exception):
    """This worker no longer owns the job; its transaction is rolled back."""


# --- enqueue (inside the caller's transaction) ------------------------------------

def find_by_key(session: Session, distributor_id: UUID, idempotency_key: str) -> BackgroundJob | None:
    return session.exec(
        select(BackgroundJob).where(
            BackgroundJob.distributor_id == distributor_id,
            BackgroundJob.idempotency_key == idempotency_key,
        )
    ).first()


def enqueue(
    session: Session,
    distributor_id: UUID,
    job_type: str,
    payload: dict[str, Any],
    *,
    idempotency_key: str,
    run_at: datetime | None = None,
    max_attempts: int | None = None,
    correlation_id: str | None = None,
) -> BackgroundJob:
    """
    Schedule a job in the caller's transaction (nothing is committed here).
    A key already used by this tenant returns the existing job unchanged,
    whatever its status: scheduling is idempotent.
    """
    if run_at is not None and run_at.tzinfo is None:
        raise ValueError("run_at must be timezone-aware")
    existing = find_by_key(session, distributor_id, idempotency_key)
    if existing is not None:
        return existing
    now = utc_now()
    job = BackgroundJob(
        distributor_id=distributor_id,
        job_type=job_type,
        payload=to_jsonable(payload),
        run_at=run_at or now,
        max_attempts=max_attempts or settings.JOB_MAX_ATTEMPTS,
        idempotency_key=idempotency_key[:200],
        correlation_id=correlation_id or current_correlation_id() or new_correlation_id(),
        created_at=now,
        updated_at=now,
    )
    try:
        with session.begin_nested():
            session.add(job)
    except IntegrityError as exc:
        if "uq_background_job_idempotency" not in str(exc.orig):
            raise
        # A concurrent transaction scheduled the same key first.
        existing = find_by_key(session, distributor_id, idempotency_key)
        if existing is None:
            raise
        return existing
    return job


# --- worker steps -------------------------------------------------------------

def _release(job: BackgroundJob) -> None:
    job.locked_until = None
    job.locked_by = None


def _fail(job: BackgroundJob, error: str, now: datetime) -> None:
    _release(job)
    job.status = J.FAILED
    job.last_error = error[:MAX_ERROR_LENGTH]
    job.completed_at = now
    job.updated_at = now


def _retry_or_fail(job: BackgroundJob, error: str, now: datetime) -> None:
    if job.attempt_count >= job.max_attempts:
        _fail(job, error, now)
        return
    _release(job)
    job.status = J.PENDING
    job.last_error = error[:MAX_ERROR_LENGTH]
    job.run_at = now + backoff_delay(
        job.attempt_count, base=settings.JOB_BACKOFF_BASE_SECONDS, cap=settings.JOB_BACKOFF_MAX_SECONDS
    )
    job.updated_at = now


def claim_batch(
    session: Session,
    worker_id: str,
    *,
    limit: int,
    now: datetime | None = None,
    job_types: Collection[str] | None = None,
    lease_seconds: int | None = None,
) -> list[UUID]:
    """Claim up to `limit` due jobs (optionally only some job types)."""
    now = now or utc_now()
    lease = settings.JOB_LEASE_SECONDS if lease_seconds is None else lease_seconds
    statement = select(BackgroundJob).where(BackgroundJob.status == J.PENDING, BackgroundJob.run_at <= now)
    if job_types is not None:
        statement = statement.where(BackgroundJob.job_type.in_(list(job_types)))
    with atomic(session):
        jobs = session.exec(
            statement.order_by(BackgroundJob.run_at, BackgroundJob.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).all()
        for job in jobs:
            job.status = J.PROCESSING
            job.locked_until = now + timedelta(seconds=lease)
            job.locked_by = worker_id
            job.attempt_count += 1
            job.updated_at = now
            session.add(job)
        claimed = [job.id for job in jobs]
    return claimed


def recover_expired(session: Session, *, now: datetime | None = None) -> int:
    """Return PROCESSING jobs whose lease ran out (crashed worker) to the queue, or fail them."""
    now = now or utc_now()
    with atomic(session):
        stale = session.exec(
            select(BackgroundJob)
            .where(BackgroundJob.status == J.PROCESSING, BackgroundJob.locked_until < now)
            .with_for_update(skip_locked=True)
        ).all()
        for job in stale:
            log_event("background_job_lease_expired", job_id=job.id, job_type=job.job_type,
                      distributor_id=job.distributor_id, correlation_id=job.correlation_id,
                      attempt=job.attempt_count, worker=job.locked_by)
            _retry_or_fail(job, f"LEASE_EXPIRED: worker {job.locked_by} did not finish in time", now)
            session.add(job)
        count = len(stale)
    return count


def release_claims(session: Session, job_ids: Collection[UUID], worker_id: str) -> int:
    """
    Graceful shutdown: give back claimed jobs this worker has not started,
    without counting the attempt, so another worker can run them at once.
    """
    if not job_ids:
        return 0
    now = utc_now()
    with atomic(session):
        jobs = session.exec(
            select(BackgroundJob)
            .where(BackgroundJob.id.in_(list(job_ids)), BackgroundJob.status == J.PROCESSING,
                   BackgroundJob.locked_by == worker_id)
            .with_for_update()
        ).all()
        for job in jobs:
            _release(job)
            job.status = J.PENDING
            job.attempt_count = max(job.attempt_count - 1, 0)
            job.updated_at = now
            session.add(job)
        count = len(jobs)
    return count


def _owned(session: Session, job_id: UUID, worker_id: str, *, lock: bool = False) -> BackgroundJob | None:
    statement = select(BackgroundJob).where(
        BackgroundJob.id == job_id, BackgroundJob.status == J.PROCESSING, BackgroundJob.locked_by == worker_id
    )
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    return session.exec(statement).first()


def _context(job: BackgroundJob) -> JobContext:
    return JobContext(
        id=job.id, distributor_id=job.distributor_id, job_type=job.job_type, payload=dict(job.payload),
        attempt=job.attempt_count, max_attempts=job.max_attempts, idempotency_key=job.idempotency_key,
        correlation_id=job.correlation_id, run_at=job.run_at,
    )


def _finish_failure(session: Session, job_id: UUID, worker_id: str, *, error: str,
                    permanent: bool = False, defer_until: datetime | None = None) -> JobStatus | None:
    now = utc_now()
    with atomic(session):
        job = _owned(session, job_id, worker_id, lock=True)
        if job is None:
            logger.warning("Job %s: lease lost before recording its failure", job_id)
            return None
        if defer_until is not None:
            _release(job)
            job.status = J.PENDING
            job.attempt_count = max(job.attempt_count - 1, 0)  # deferral is not a failed attempt
            job.run_at = max(defer_until, now)
            job.updated_at = now
        elif permanent:
            _fail(job, error, now)
        else:
            _retry_or_fail(job, error, now)
        session.add(job)
        status = job.status
    return status


def run_claimed(
    session: Session,
    job_id: UUID,
    worker_id: str,
    *,
    registry: JobRegistry = default_job_registry,
) -> JobStatus | None:
    """Run one claimed job and record the outcome. Returns its new status (None if not ours)."""
    job = _owned(session, job_id, worker_id)
    ctx = _context(job) if job is not None else None
    session.rollback()  # end the read; the handler runs in its own transaction
    if ctx is None:
        return None

    started = time.monotonic()
    log = dict(job_id=ctx.id, job_type=ctx.job_type, distributor_id=ctx.distributor_id,
               correlation_id=ctx.correlation_id, attempt=ctx.attempt, max_attempts=ctx.max_attempts)

    def outcome(status: JobStatus | None, **extra: Any) -> JobStatus | None:
        log_event("background_job", **log, status=status.value if status else "LEASE_LOST",
                  duration_ms=int((time.monotonic() - started) * 1000), **extra)
        return status

    handler = registry.get(ctx.job_type)
    if handler is None:
        return outcome(_finish_failure(session, ctx.id, worker_id, permanent=True,
                                       error=f"UNKNOWN_JOB_TYPE: no handler for {ctx.job_type}"),
                       error_code="UNKNOWN_JOB_TYPE")

    # Anything the handler records inherits the job's correlation id.
    correlation_token = correlation_id_var.set(ctx.correlation_id)
    causation_token = causation_id_var.set(None)
    try:
        with atomic(session):
            result = handler.handle(session, ctx)
            job = _owned(session, ctx.id, worker_id, lock=True)
            if job is None:
                raise LeaseLost(str(ctx.id))
            now = utc_now()
            _release(job)
            job.status, job.completed_at, job.updated_at, job.last_error = J.SUCCEEDED, now, now, None
            session.add(job)
    except LeaseLost:
        logger.warning("Job %s: lease lost while running; its effects were rolled back", ctx.id)
        return outcome(None)
    except DeferJob as exc:
        return outcome(_finish_failure(session, ctx.id, worker_id, error="", defer_until=exc.run_at),
                       deferred_until=exc.run_at.isoformat(), reason=exc.reason)
    except PermanentJobError as exc:
        error = describe_error(exc)
        return outcome(_finish_failure(session, ctx.id, worker_id, error=error, permanent=True),
                       error_code=exc.code)
    except Exception as exc:  # noqa: BLE001 - recorded on the job and retried
        logger.exception("Job %s (%s) failed", ctx.id, ctx.job_type)
        return outcome(_finish_failure(session, ctx.id, worker_id, error=describe_error(exc)),
                       error_code=type(exc).__name__)
    finally:
        correlation_id_var.reset(correlation_token)
        causation_id_var.reset(causation_token)
    return outcome(J.SUCCEEDED, result=(result or {}).get("outcome") if isinstance(result, dict) else None)


# --- manual recovery (API) --------------------------------------------------------

def get_job(session: Session, distributor_id: UUID, job_id: UUID, *, lock: bool = False) -> BackgroundJob:
    statement = select(BackgroundJob).where(
        BackgroundJob.id == job_id, BackgroundJob.distributor_id == distributor_id
    )
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    job = session.exec(statement).first()
    if job is None:
        raise NotFoundError("JOB_NOT_FOUND", "Job not found")
    return job


def retry_job(session: Session, distributor_id: UUID, job_id: UUID, *, actor: Actor) -> BackgroundJob:
    """Re-queue a FAILED job with a fresh attempt budget. Audited."""
    with atomic(session):
        job = get_job(session, distributor_id, job_id, lock=True)
        if job.status != J.FAILED:
            raise ConflictError("JOB_NOT_FAILED", f"Only FAILED jobs can be retried, not {job.status.value}",
                                current_status=job.status.value)
        previous_attempts = job.attempt_count
        now = utc_now()
        job.status, job.attempt_count, job.run_at = J.PENDING, 0, now
        job.completed_at, job.updated_at = None, now
        session.add(job)
        audit(session, actor, distributor_id, "job.retried", "background_job", job.id,
              old_values={"status": J.FAILED, "attempt_count": previous_attempts},
              new_values={"status": J.PENDING, "attempt_count": 0}, description=job.last_error)
    session.refresh(job)
    return job


def cancel_job(session: Session, distributor_id: UUID, job_id: UUID, *, actor: Actor) -> BackgroundJob:
    """Cancel a PENDING job (it has not started; a running job cannot be cancelled). Audited."""
    with atomic(session):
        job = get_job(session, distributor_id, job_id, lock=True)
        if job.status != J.PENDING:
            raise ConflictError("JOB_NOT_PENDING", f"Only PENDING jobs can be cancelled, not {job.status.value}",
                                current_status=job.status.value)
        now = utc_now()
        job.status, job.completed_at, job.updated_at = J.CANCELLED, now, now
        session.add(job)
        audit(session, actor, distributor_id, "job.cancelled", "background_job", job.id,
              old_values={"status": J.PENDING}, new_values={"status": J.CANCELLED},
              description=job.job_type)
    session.refresh(job)
    return job
