from datetime import datetime, time
from enum import Enum
from uuid import UUID

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Time, UniqueConstraint
from sqlmodel import Field, SQLModel

from src.models.base import BaseModel, utc_now


class NotificationType(str, Enum):
    ORDER_CONFIRMED = "ORDER_CONFIRMED"
    ORDER_STATUS_UPDATED = "ORDER_STATUS_UPDATED"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    ORDER_REJECTED = "ORDER_REJECTED"
    STOCK_EXCEPTION = "STOCK_EXCEPTION"
    CREDIT_LIMIT_EXCEEDED = "CREDIT_LIMIT_EXCEEDED"
    PAYMENT_REMINDER = "PAYMENT_REMINDER"
    STAFF_HANDOFF_REQUIRED = "STAFF_HANDOFF_REQUIRED"
    QUOTATION_FOLLOWUP = "QUOTATION_FOLLOWUP"                # retailer
    QUOTATION_ACCEPTED = "QUOTATION_ACCEPTED"                # staff: the order waits for confirmation
    QUOTATION_NEEDS_ATTENTION = "QUOTATION_NEEDS_ATTENTION"  # staff: not delivered, or not convertible


class NotificationAudience(str, Enum):
    RETAILER = "RETAILER"   # WhatsApp, through the outbound message pipeline
    STAFF = "STAFF"         # in-app (users have no phone number on record)


class NotificationChannel(str, Enum):
    WHATSAPP = "WHATSAPP"
    IN_APP = "IN_APP"


class NotificationStatus(str, Enum):
    QUEUED = "QUEUED"        # WhatsApp: handed to OutboundDelivery; see delivery status
    DELIVERED = "DELIVERED"  # in-app: stored and visible to staff
    SKIPPED = "SKIPPED"      # not sent: opt-out, inactive retailer, disabled, resolved...


class NotificationLanguage(str, Enum):
    EN = "EN"
    HI = "HI"
    HINGLISH = "HINGLISH"


class Notification(BaseModel, table=True):
    """
    One notification decided by the NotificationService. A retailer
    notification links to the OutboundDelivery that carries its WhatsApp
    message (the message text lives in the conversation, not here); a staff
    notification stores its rendered text for the in-app inbox.
    """

    __tablename__ = "notifications"

    __table_args__ = (
        UniqueConstraint("distributor_id", "idempotency_key", name="uq_notification_idempotency"),
        Index("ix_notifications_distributor_created", "distributor_id", "created_at"),
        Index("ix_notifications_entity", "distributor_id", "entity_type", "entity_id"),
        CheckConstraint(
            "(audience = 'RETAILER') = (retailer_id IS NOT NULL)", name="ck_notification_retailer_audience",
        ),
        CheckConstraint(
            "status <> 'QUEUED' OR outbound_delivery_id IS NOT NULL", name="ck_notification_queued_has_delivery",
        ),
    )

    distributor_id: UUID = Field(foreign_key="distributors.id")
    notification_type: NotificationType
    audience: NotificationAudience
    channel: NotificationChannel
    status: NotificationStatus
    language: NotificationLanguage

    retailer_id: UUID | None = Field(default=None, foreign_key="retailers.id", index=True)
    # Staff notifications: None = every active user of the distributor.
    recipient_user_id: UUID | None = Field(default=None, foreign_key="users.id")
    entity_type: str | None = Field(default=None, max_length=50)
    entity_id: str | None = Field(default=None, max_length=100)

    title: str = Field(max_length=200)
    # In-app text for staff. None for WhatsApp (the text is the conversation message).
    body: str | None = Field(default=None, max_length=2000)
    skip_reason: str | None = Field(default=None, max_length=100)

    outbound_delivery_id: UUID | None = Field(default=None, foreign_key="outbound_deliveries.id")
    job_id: UUID | None = Field(default=None, foreign_key="background_jobs.id")
    idempotency_key: str = Field(max_length=200)
    read_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))


class NotificationSettings(SQLModel, table=True):
    """
    Per-tenant notification and reminder policy. A distributor without a row
    uses the defaults below. A reminder delay of None turns that reminder off;
    payment reminders need payment_terms_days (the ledger has no due dates).
    """

    __tablename__ = "notification_settings"

    __table_args__ = (
        CheckConstraint("approval_reminder_minutes IS NULL OR approval_reminder_minutes > 0",
                        name="ck_notification_settings_approval_reminder"),
        CheckConstraint("processing_reminder_hours IS NULL OR processing_reminder_hours > 0",
                        name="ck_notification_settings_processing_reminder"),
        CheckConstraint("exception_followup_minutes IS NULL OR exception_followup_minutes > 0",
                        name="ck_notification_settings_exception_followup"),
        CheckConstraint("payment_terms_days IS NULL OR payment_terms_days >= 0",
                        name="ck_notification_settings_payment_terms"),
        CheckConstraint("payment_reminder_days_before >= 0", name="ck_notification_settings_days_before"),
        CheckConstraint("overdue_reminder_interval_days > 0", name="ck_notification_settings_overdue_interval"),
        CheckConstraint("overdue_reminder_max >= 0", name="ck_notification_settings_overdue_max"),
        CheckConstraint("quotation_followup_delay_minutes IS NULL OR quotation_followup_delay_minutes > 0",
                        name="ck_notification_settings_quotation_followup"),
        CheckConstraint("quotation_validity_hours IS NULL OR quotation_validity_hours > 0",
                        name="ck_notification_settings_quotation_validity"),
    )

    distributor_id: UUID = Field(
        sa_column=Column(ForeignKey("distributors.id"), primary_key=True),
    )
    # Off: no WhatsApp notifications or reminders to retailers. Staff in-app
    # notifications are internal and always recorded.
    retailer_notifications_enabled: bool = Field(default=True)
    timezone: str = Field(default="Asia/Kolkata", max_length=64)
    # Retailer reminders are not sent between start and end (local time);
    # start > end spans midnight. Both None = no quiet hours.
    quiet_hours_start: time | None = Field(default=time(21, 0), sa_column=Column(Time))
    quiet_hours_end: time | None = Field(default=time(8, 0), sa_column=Column(Time))
    default_language: NotificationLanguage = Field(default=NotificationLanguage.HINGLISH)

    approval_reminder_minutes: int | None = Field(default=60)
    processing_reminder_hours: int | None = Field(default=24)
    exception_followup_minutes: int | None = Field(default=120)
    payment_terms_days: int | None = Field(default=None)
    payment_reminder_days_before: int = Field(default=1)
    overdue_reminder_interval_days: int = Field(default=3)
    overdue_reminder_max: int = Field(default=3)

    # Quotations. The delay and validity default to the QUOTATION_* environment
    # settings when None; quotation_followup_enabled=False turns follow-ups off.
    quotation_followup_enabled: bool = Field(default=True, sa_column_kwargs={"server_default": "true"})
    quotation_followup_delay_minutes: int | None = Field(default=None)
    quotation_validity_hours: int | None = Field(default=None)

    created_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True), nullable=False)
    updated_at: datetime = Field(default_factory=utc_now, sa_type=DateTime(timezone=True), nullable=False)
