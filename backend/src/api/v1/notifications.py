"""
Background jobs, notifications, reminders and notification settings, all
scoped to the caller's distributor.

  /jobs                    jobs:manage (OWNER): list, get, retry FAILED, cancel PENDING
  /reminders               notifications:read (OWNER, STAFF): scheduled reminders
  /notifications           notifications:read: list, get (with WhatsApp delivery status),
                           mark a staff notification read
  /notification-settings   GET notifications:read; PUT notifications:manage (OWNER)

Responses never include credentials, worker identities, raw provider
payloads or provider error bodies.
"""

from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy import or_
from sqlmodel import Session, select

from src.core.database import get_session
from src.core.permissions import P
from src.core.request_context import Actor
from src.core.security import require_permissions
from src.models.background_job import BackgroundJob, JobStatus
from src.models.notification import (
    Notification,
    NotificationAudience,
    NotificationStatus,
    NotificationType,
)
from src.models.user import User
from src.schemas.notification import (
    JobRead,
    NotificationRead,
    NotificationSettingsRead,
    NotificationSettingsUpdate,
    ReminderRead,
)
from src.services import job_service, notification_service
from src.services.exceptions import NotFoundError
from src.services.notification_jobs import REMINDER_JOB_TYPES


jobs_router = APIRouter(prefix="/jobs", tags=["Background jobs"])
reminders_router = APIRouter(prefix="/reminders", tags=["Notifications"])
notifications_router = APIRouter(prefix="/notifications", tags=["Notifications"])
settings_router = APIRouter(prefix="/notification-settings", tags=["Notifications"])


# --- jobs -----------------------------------------------------------------------------

@jobs_router.get("/", response_model=list[JobRead])
def list_jobs(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    status_filter: JobStatus | None = Query(default=None, alias="status"),
    job_type: str | None = Query(default=None, max_length=100),
    correlation_id: str | None = Query(default=None, max_length=100),
    created_after: datetime | None = Query(default=None),
    created_before: datetime | None = Query(default=None),
    owner: User = Depends(require_permissions(P.JOBS_MANAGE)),
    session: Session = Depends(get_session),
):
    """Newest first. Filter status=FAILED for the dead-letter queue."""
    statement = select(BackgroundJob).where(BackgroundJob.distributor_id == owner.distributor_id)
    for column, value in {BackgroundJob.status: status_filter, BackgroundJob.job_type: job_type,
                          BackgroundJob.correlation_id: correlation_id}.items():
        if value is not None:
            statement = statement.where(column == value)
    if created_after is not None:
        statement = statement.where(BackgroundJob.created_at >= created_after)
    if created_before is not None:
        statement = statement.where(BackgroundJob.created_at < created_before)
    statement = statement.order_by(BackgroundJob.created_at.desc(), BackgroundJob.id.desc()).offset(skip).limit(limit)
    return [JobRead.of(job) for job in session.exec(statement).all()]


@jobs_router.get("/{job_id}", response_model=JobRead)
def get_job(
    job_id: UUID,
    owner: User = Depends(require_permissions(P.JOBS_MANAGE)),
    session: Session = Depends(get_session),
):
    return JobRead.of(job_service.get_job(session, owner.distributor_id, job_id))


@jobs_router.post("/{job_id}/retry", response_model=JobRead)
def retry_job(
    job_id: UUID,
    owner: User = Depends(require_permissions(P.JOBS_MANAGE)),
    session: Session = Depends(get_session),
):
    """Re-queue a FAILED job with a fresh attempt budget. Audited."""
    return JobRead.of(job_service.retry_job(session, owner.distributor_id, job_id, actor=Actor.user(owner)))


@jobs_router.post("/{job_id}/cancel", response_model=JobRead)
def cancel_job(
    job_id: UUID,
    owner: User = Depends(require_permissions(P.JOBS_MANAGE)),
    session: Session = Depends(get_session),
):
    """Cancel a PENDING job (e.g. a scheduled reminder). Audited."""
    return JobRead.of(job_service.cancel_job(session, owner.distributor_id, job_id, actor=Actor.user(owner)))


# --- reminders ----------------------------------------------------------------------------

@reminders_router.get("/", response_model=list[ReminderRead])
def list_reminders(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    status_filter: JobStatus | None = Query(default=JobStatus.PENDING, alias="status"),
    reminder_type: str | None = Query(default=None, max_length=100),
    user: User = Depends(require_permissions(P.NOTIFICATIONS_READ)),
    session: Session = Depends(get_session),
):
    """Scheduled reminders, soonest first (PENDING by default)."""
    if reminder_type is not None and reminder_type not in REMINDER_JOB_TYPES:
        return []
    types = [reminder_type] if reminder_type else list(REMINDER_JOB_TYPES)
    statement = select(BackgroundJob).where(
        BackgroundJob.distributor_id == user.distributor_id, BackgroundJob.job_type.in_(types)
    )
    if status_filter is not None:
        statement = statement.where(BackgroundJob.status == status_filter)
    statement = statement.order_by(BackgroundJob.run_at, BackgroundJob.id).offset(skip).limit(limit)
    return [ReminderRead.of(job) for job in session.exec(statement).all()]


# --- notifications ----------------------------------------------------------------------

@notifications_router.get("/", response_model=list[NotificationRead])
def list_notifications(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    notification_type: NotificationType | None = Query(default=None),
    audience: NotificationAudience | None = Query(default=None),
    status_filter: NotificationStatus | None = Query(default=None, alias="status"),
    retailer_id: UUID | None = Query(default=None),
    entity_type: str | None = Query(default=None, max_length=50),
    entity_id: str | None = Query(default=None, max_length=100),
    unread: bool | None = Query(default=None, description="staff notifications not yet read"),
    user: User = Depends(require_permissions(P.NOTIFICATIONS_READ)),
    session: Session = Depends(get_session),
):
    """Newest first. Staff notifications addressed to another user are not listed."""
    statement = select(Notification).where(
        Notification.distributor_id == user.distributor_id,
        or_(Notification.recipient_user_id.is_(None), Notification.recipient_user_id == user.id),
    )
    for column, value in {Notification.notification_type: notification_type, Notification.audience: audience,
                          Notification.status: status_filter, Notification.retailer_id: retailer_id,
                          Notification.entity_type: entity_type, Notification.entity_id: entity_id}.items():
        if value is not None:
            statement = statement.where(column == value)
    if unread is not None:
        statement = statement.where(Notification.audience == NotificationAudience.STAFF)
        statement = statement.where(Notification.read_at.is_(None) if unread else Notification.read_at.is_not(None))
    statement = statement.order_by(Notification.created_at.desc(), Notification.id.desc()).offset(skip).limit(limit)
    rows = list(session.exec(statement).all())
    deliveries = notification_service.deliveries_for(session, rows)
    return [NotificationRead.of(n, deliveries.get(n.outbound_delivery_id)) for n in rows]


def _visible(session: Session, user: User, notification_id: UUID) -> Notification:
    notification = notification_service.get_notification(session, user.distributor_id, notification_id)
    if notification.recipient_user_id not in (None, user.id):
        raise NotFoundError("NOTIFICATION_NOT_FOUND", "Notification not found")
    return notification


@notifications_router.get("/{notification_id}", response_model=NotificationRead)
def get_notification(
    notification_id: UUID,
    user: User = Depends(require_permissions(P.NOTIFICATIONS_READ)),
    session: Session = Depends(get_session),
):
    notification = _visible(session, user, notification_id)
    deliveries = notification_service.deliveries_for(session, [notification])
    return NotificationRead.of(notification, deliveries.get(notification.outbound_delivery_id))


@notifications_router.post("/{notification_id}/read", response_model=NotificationRead)
def mark_notification_read(
    notification_id: UUID,
    user: User = Depends(require_permissions(P.NOTIFICATIONS_READ)),
    session: Session = Depends(get_session),
):
    notification = notification_service.mark_read(session, user.distributor_id, notification_id, user_id=user.id)
    return NotificationRead.of(notification, None)


# --- settings -------------------------------------------------------------------------------

@settings_router.get("/", response_model=NotificationSettingsRead)
def get_notification_settings(
    user: User = Depends(require_permissions(P.NOTIFICATIONS_READ)),
    session: Session = Depends(get_session),
):
    return notification_service.get_settings(session, user.distributor_id)


@settings_router.put("/", response_model=NotificationSettingsRead)
def update_notification_settings(
    settings_in: NotificationSettingsUpdate,
    owner: User = Depends(require_permissions(P.NOTIFICATIONS_MANAGE)),
    session: Session = Depends(get_session),
):
    """Partial update; audited. Applies to reminders scheduled from now on and to due reminders as they run."""
    return notification_service.update_settings(
        session, owner.distributor_id, settings_in.model_dump(exclude_unset=True), actor=Actor.user(owner)
    )
