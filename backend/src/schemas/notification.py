"""Views of background jobs, notifications and notification settings."""

from datetime import datetime, time
from typing import Any
from uuid import UUID

from pydantic import ConfigDict, field_validator
from sqlmodel import Field, SQLModel

from src.models.background_job import BackgroundJob, JobStatus
from src.models.notification import (
    Notification,
    NotificationAudience,
    NotificationChannel,
    NotificationLanguage,
    NotificationStatus,
    NotificationType,
)
from src.models.outbound_delivery import DeliveryStatus, OutboundDelivery
from src.services.audit_service import sanitize


class JobRead(SQLModel):
    """No worker identity or raw provider data. last_error is a code plus a short, digit-masked message."""

    id: UUID
    job_type: str
    status: JobStatus
    payload: dict[str, Any]
    run_at: datetime
    attempt_count: int
    max_attempts: int
    idempotency_key: str
    last_error: str | None
    correlation_id: str
    locked_until: datetime | None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None

    @classmethod
    def of(cls, job: BackgroundJob) -> "JobRead":
        data = job.model_dump()
        data["payload"] = sanitize(job.payload)
        return cls.model_validate(data)


class ReminderRead(SQLModel):
    id: UUID
    reminder_type: str
    status: JobStatus
    run_at: datetime
    entity_type: str | None
    entity_id: str | None
    attempt_count: int
    created_at: datetime

    @classmethod
    def of(cls, job: BackgroundJob) -> "ReminderRead":
        entity_type, entity_id = next(
            ((key.removesuffix("_id"), str(job.payload[key])) for key in ("approval_id", "order_id", "conversation_id", "quotation_id")
             if job.payload.get(key)), (None, None))
        return cls(id=job.id, reminder_type=job.job_type, status=job.status, run_at=job.run_at,
                   entity_type=entity_type, entity_id=entity_id, attempt_count=job.attempt_count,
                   created_at=job.created_at)


class DeliveryRead(SQLModel):
    """WhatsApp delivery state. error_code only: never the provider's response."""

    status: DeliveryStatus
    provider: str
    attempts: int
    external_message_id: str | None
    provider_status: str | None
    error_code: str | None
    sent_at: datetime | None


class NotificationRead(SQLModel):
    id: UUID
    notification_type: NotificationType
    audience: NotificationAudience
    channel: NotificationChannel
    status: NotificationStatus
    language: NotificationLanguage
    retailer_id: UUID | None
    recipient_user_id: UUID | None
    entity_type: str | None
    entity_id: str | None
    title: str
    body: str | None
    skip_reason: str | None
    job_id: UUID | None
    read_at: datetime | None
    created_at: datetime
    delivery: DeliveryRead | None = None

    @classmethod
    def of(cls, notification: Notification, delivery: OutboundDelivery | None) -> "NotificationRead":
        data = notification.model_dump()
        if delivery is not None:
            data["delivery"] = DeliveryRead(
                status=delivery.status, provider=delivery.provider, attempts=delivery.attempts,
                external_message_id=delivery.external_message_id, provider_status=delivery.provider_status,
                error_code=(delivery.last_error or "").split(":", 1)[0] or None, sent_at=delivery.sent_at,
            )
        return cls.model_validate(data)


class NotificationSettingsRead(SQLModel):
    retailer_notifications_enabled: bool
    timezone: str
    quiet_hours_start: time | None
    quiet_hours_end: time | None
    default_language: NotificationLanguage
    approval_reminder_minutes: int | None
    processing_reminder_hours: int | None
    exception_followup_minutes: int | None
    payment_terms_days: int | None
    payment_reminder_days_before: int
    overdue_reminder_interval_days: int
    overdue_reminder_max: int
    quotation_followup_enabled: bool
    quotation_followup_delay_minutes: int | None
    quotation_validity_hours: int | None


class NotificationSettingsUpdate(SQLModel):
    """
    Omit a field to keep it. A reminder delay of null turns that reminder off,
    except quotation_followup_delay_minutes and quotation_validity_hours, where
    null means the server default (use quotation_followup_enabled to turn off).
    """

    model_config = ConfigDict(extra="forbid")

    retailer_notifications_enabled: bool | None = None
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    quiet_hours_start: time | None = None
    quiet_hours_end: time | None = None
    default_language: NotificationLanguage | None = None
    approval_reminder_minutes: int | None = Field(default=None, gt=0, le=60 * 24 * 7)
    processing_reminder_hours: int | None = Field(default=None, gt=0, le=24 * 30)
    exception_followup_minutes: int | None = Field(default=None, gt=0, le=60 * 24 * 7)
    payment_terms_days: int | None = Field(default=None, ge=0, le=365)
    payment_reminder_days_before: int | None = Field(default=None, ge=0, le=30)
    overdue_reminder_interval_days: int | None = Field(default=None, gt=0, le=90)
    overdue_reminder_max: int | None = Field(default=None, ge=0, le=12)
    quotation_followup_enabled: bool | None = None
    quotation_followup_delay_minutes: int | None = Field(default=None, gt=0, le=60 * 24 * 30)
    quotation_validity_hours: int | None = Field(default=None, gt=0, le=24 * 90)

    @field_validator("retailer_notifications_enabled", "timezone", "default_language",
                     "payment_reminder_days_before", "overdue_reminder_interval_days", "overdue_reminder_max",
                     "quotation_followup_enabled")
    @classmethod
    def reject_explicit_null(cls, value):
        if value is None:
            raise ValueError("cannot be null")
        return value
