"""
NotificationService: decides whether and how to notify, renders the text,
and hands it to a channel. Called from background jobs
(services.notification_jobs), never from a business transaction.

  Retailer (WhatsApp)  stored as an OUTBOUND conversation message plus an
                       OutboundDelivery (outbound_message_service), which the
                       outbox worker sends through the configured
                       MessagingProvider (Kipps.AI adapter or none). Delivery
                       status and provider message id live on that delivery.
  Staff (in-app)       stored here with its text for the dashboard inbox.
                       Users have no phone number on record, and there is no
                       email/SMS integration.

Each notification has an idempotency key, unique per tenant: running the same
job twice (or two jobs for one event) creates one notification and queues one
message. Retailer opt-out, an inactive retailer or retailer notifications
being switched off record a SKIPPED notification instead. Quiet hours defer
reminders (DeferJob) to the end of the quiet period, in the distributor's
timezone.

Logs carry ids, types and statuses only: never message text or phone numbers.
"""

from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from src.core.config import WhatsAppTemplate
from src.core.config import settings as app_settings
from src.core.database import atomic
from src.core.request_context import Actor
from src.jobs.registry import DeferJob, PermanentJobError
from src.models.base import utc_now
from src.models.conversation import ConversationChannel
from src.models.distributor import Distributor
from src.models.message import MessageSenderType
from src.models.notification import (
    Notification,
    NotificationAudience,
    NotificationChannel,
    NotificationLanguage,
    NotificationSettings,
    NotificationStatus,
    NotificationType,
)
from src.models.outbound_delivery import DeliveryStatus, OutboundDelivery, ReplyKind
from src.models.retailer import Retailer
from src.notifications import templates
from src.services import conversation_service, outbound_message_service
from src.services.ai.tracing import log_event
from src.services.audit_service import audit, changes, snapshot
from src.services.exceptions import InvalidInputError, NotFoundError


N = NotificationStatus
SETTINGS_FIELDS = (
    "retailer_notifications_enabled", "timezone", "quiet_hours_start", "quiet_hours_end", "default_language",
    "approval_reminder_minutes", "processing_reminder_hours", "exception_followup_minutes",
    "payment_terms_days", "payment_reminder_days_before", "overdue_reminder_interval_days",
    "overdue_reminder_max", "quotation_followup_enabled", "quotation_followup_delay_minutes",
    "quotation_validity_hours",
)
# Local time at which date-based reminders (payments) are sent.
REMINDER_LOCAL_TIME = time(10, 0)


# --- tenant settings ------------------------------------------------------------

def get_settings(session: Session, distributor_id: UUID) -> NotificationSettings:
    """The tenant's settings, or the defaults (unsaved) if it has none."""
    stored = session.get(NotificationSettings, distributor_id)
    return stored if stored is not None else NotificationSettings(distributor_id=distributor_id)


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise InvalidInputError("INVALID_TIMEZONE", f"Unknown timezone {name!r}") from exc


def update_settings(session: Session, distributor_id: UUID, updates: dict[str, Any], *,
                    actor: Actor) -> NotificationSettings:
    if "timezone" in updates and updates["timezone"] is not None:
        zone(updates["timezone"])
    with atomic(session):
        # Insert the defaults first (a concurrent first save is a no-op), then
        # update. Updating rather than inserting also keeps an explicit None
        # (reminder turned off): on INSERT the ORM would apply the column default.
        session.execute(
            pg_insert(NotificationSettings)
            .values(**NotificationSettings(distributor_id=distributor_id).model_dump())
            .on_conflict_do_nothing(index_elements=["distributor_id"])
        )
        row = session.exec(
            select(NotificationSettings)
            .where(NotificationSettings.distributor_id == distributor_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one()
        before = snapshot(row, SETTINGS_FIELDS)
        row.sqlmodel_update(updates)
        row.updated_at = utc_now()
        session.add(row)
        old_values, new_values = changes(before, snapshot(row, SETTINGS_FIELDS))
        if new_values:
            audit(session, actor, distributor_id, "notification_settings.updated", "notification_settings",
                  distributor_id, old_values=old_values, new_values=new_values)
    session.refresh(row)
    return row


def quiet_hours_end(settings: NotificationSettings, now: datetime) -> datetime | None:
    """If `now` falls in the tenant's quiet hours, when they end (UTC); else None."""
    start, end = settings.quiet_hours_start, settings.quiet_hours_end
    if start is None or end is None or start == end:
        return None
    tz = zone(settings.timezone)
    local = now.astimezone(tz)
    t = local.time()
    if start < end:
        inside = start <= t < end
        end_day = local.date()
    else:  # spans midnight, e.g. 21:00-08:00
        inside = t >= start or t < end
        end_day = local.date() + timedelta(days=1) if t >= start else local.date()
    if not inside:
        return None
    return datetime.combine(end_day, end, tzinfo=tz).astimezone(now.tzinfo)


def local_date(settings: NotificationSettings, moment: datetime) -> date:
    return moment.astimezone(zone(settings.timezone)).date()


def local_moment(settings: NotificationSettings, day: date, at: time = REMINDER_LOCAL_TIME) -> datetime:
    """`day` at `at` in the tenant's timezone, as an aware datetime."""
    return datetime.combine(day, at, tzinfo=zone(settings.timezone))


# --- sending ----------------------------------------------------------------------

def find_by_key(session: Session, distributor_id: UUID, idempotency_key: str) -> Notification | None:
    return session.exec(
        select(Notification).where(
            Notification.distributor_id == distributor_id, Notification.idempotency_key == idempotency_key
        )
    ).first()


def _store(session: Session, notification: Notification) -> Notification:
    try:
        with session.begin_nested():
            session.add(notification)
    except IntegrityError as exc:
        if "uq_notification_idempotency" not in str(exc.orig):
            raise
        existing = find_by_key(session, notification.distributor_id, notification.idempotency_key)
        if existing is None:
            raise
        return existing
    log_event("notification", notification_id=notification.id, distributor_id=notification.distributor_id,
              notification_type=notification.notification_type.value, audience=notification.audience.value,
              channel=notification.channel.value, status=notification.status.value,
              skip_reason=notification.skip_reason, entity_type=notification.entity_type,
              entity_id=notification.entity_id, job_id=notification.job_id,
              outbound_delivery_id=notification.outbound_delivery_id)
    return notification


def _business_name(session: Session, distributor_id: UUID) -> str:
    distributor = session.get(Distributor, distributor_id)
    return (distributor.business_name or distributor.name) if distributor else ""


def message_language(retailer: Retailer, settings: NotificationSettings) -> NotificationLanguage:
    return retailer.preferred_language or settings.default_language


def notify_retailer(
    session: Session,
    distributor_id: UUID,
    *,
    retailer_id: UUID,
    notification_type: NotificationType,
    context: dict[str, Any],
    idempotency_key: str,
    variant: str = templates.DEFAULT,
    entity_type: str | None = None,
    entity_id: UUID | str | None = None,
    job_id: UUID | None = None,
    respect_quiet_hours: bool = False,
    now: datetime | None = None,
    kind: ReplyKind = ReplyKind.NOTIFICATION,
    template: WhatsAppTemplate | None = None,
    template_parameters: list[str] | None = None,
) -> Notification:
    """
    Queue a WhatsApp notification to a retailer (caller's transaction).
    Context may carry "order_status"; it is rendered as a localised label.
    `template` is the approved template for providers that send nothing else;
    the retailer's language decides which one.
    """
    existing = find_by_key(session, distributor_id, idempotency_key)
    if existing is not None:
        return existing
    now = now or utc_now()
    settings = get_settings(session, distributor_id)
    retailer = session.exec(
        select(Retailer).where(Retailer.id == retailer_id, Retailer.distributor_id == distributor_id)
    ).first()
    if retailer is None:
        raise PermanentJobError("RETAILER_NOT_FOUND", "retailer does not belong to this distributor")
    language = message_language(retailer, settings)

    def record(status: NotificationStatus, **fields: Any) -> Notification:
        return _store(session, Notification(
            distributor_id=distributor_id, notification_type=notification_type,
            audience=NotificationAudience.RETAILER, channel=NotificationChannel.WHATSAPP, status=status,
            language=language, retailer_id=retailer.id, entity_type=entity_type,
            entity_id=str(entity_id) if entity_id is not None else None,
            title=templates.title(notification_type, variant), idempotency_key=idempotency_key,
            job_id=job_id, **fields,
        ))

    skip_reason = (
        "RETAILER_NOTIFICATIONS_DISABLED" if not settings.retailer_notifications_enabled
        else "RETAILER_INACTIVE" if not retailer.is_active
        else "RETAILER_OPTED_OUT" if retailer.notifications_opt_out
        else None
    )
    if skip_reason:
        return record(N.SKIPPED, skip_reason=skip_reason)

    if respect_quiet_hours:
        until = quiet_hours_end(settings, now)
        if until is not None:
            raise DeferJob(until, "QUIET_HOURS")

    values = {"business_name": _business_name(session, distributor_id), "retailer_name": retailer.name,
              **context}
    if values.get("order_status"):
        values["status"] = templates.status_label(values["order_status"], language)
    text = templates.render(notification_type, language, values, variant)

    conversation = conversation_service.get_or_create_open_conversation(
        session, distributor_id, retailer.id, ConversationChannel.WHATSAPP
    )
    delivery = outbound_message_service.queue_reply(
        session, conversation, text=text, kind=kind,
        idempotency_key=f"notification:{idempotency_key}"[:200], sender_type=MessageSenderType.SYSTEM,
        template_name=app_settings.whatsapp_template(template, language.value) if template else None,
        template_parameters=template_parameters,
    )
    return record(N.QUEUED, outbound_delivery_id=delivery.id)


def notify_staff(
    session: Session,
    distributor_id: UUID,
    *,
    notification_type: NotificationType,
    context: dict[str, Any],
    idempotency_key: str,
    variant: str = templates.DEFAULT,
    entity_type: str | None = None,
    entity_id: UUID | str | None = None,
    job_id: UUID | None = None,
    recipient_user_id: UUID | None = None,
) -> Notification:
    """Store an in-app notification for the distributor's staff (caller's transaction)."""
    existing = find_by_key(session, distributor_id, idempotency_key)
    if existing is not None:
        return existing
    settings = get_settings(session, distributor_id)
    language = settings.default_language
    text = templates.render(notification_type, language, context, variant)
    return _store(session, Notification(
        distributor_id=distributor_id, notification_type=notification_type, audience=NotificationAudience.STAFF,
        channel=NotificationChannel.IN_APP, status=N.DELIVERED, language=language,
        recipient_user_id=recipient_user_id, entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        title=templates.title(notification_type, variant), body=text[:2000],
        idempotency_key=idempotency_key, job_id=job_id,
    ))


# --- reading (API) ------------------------------------------------------------------

def get_notification(session: Session, distributor_id: UUID, notification_id: UUID) -> Notification:
    notification = session.exec(
        select(Notification).where(Notification.id == notification_id,
                                   Notification.distributor_id == distributor_id)
    ).first()
    if notification is None:
        raise NotFoundError("NOTIFICATION_NOT_FOUND", "Notification not found")
    return notification


def mark_read(session: Session, distributor_id: UUID, notification_id: UUID, *, user_id: UUID) -> Notification:
    with atomic(session):
        notification = get_notification(session, distributor_id, notification_id)
        if notification.audience != NotificationAudience.STAFF:
            raise InvalidInputError("NOT_AN_IN_APP_NOTIFICATION", "Only staff notifications can be marked read")
        if notification.recipient_user_id not in (None, user_id):
            raise NotFoundError("NOTIFICATION_NOT_FOUND", "Notification not found")
        if notification.read_at is None:
            notification.read_at = notification.updated_at = utc_now()
            session.add(notification)
    session.refresh(notification)
    return notification


def deliveries_for(session: Session, notifications: list[Notification]) -> dict[UUID, OutboundDelivery]:
    ids = [n.outbound_delivery_id for n in notifications if n.outbound_delivery_id]
    if not ids:
        return {}
    rows = session.exec(select(OutboundDelivery).where(OutboundDelivery.id.in_(ids))).all()
    return {row.id: row for row in rows}


# --- provider delivery receipts ----------------------------------------------------------

def record_provider_status(
    session: Session,
    distributor_id: UUID,
    *,
    provider: str,
    external_message_id: str,
    provider_status: str,
) -> OutboundDelivery | None:
    """
    Interface for delivery-status webhooks (delivered, read, failed...).
    Kipps.AI documents no such webhook, so nothing calls this yet; a future
    provider route would verify its signature and then call it. It only
    annotates provider_status on a SENT delivery: a receipt never re-sends a
    message or changes business records. Unknown message ids return None.
    """
    with atomic(session):
        delivery = session.exec(
            select(OutboundDelivery).where(
                OutboundDelivery.distributor_id == distributor_id,
                OutboundDelivery.provider == provider,
                OutboundDelivery.external_message_id == external_message_id,
            ).with_for_update()
        ).first()
        if delivery is None or delivery.status != DeliveryStatus.SENT:
            return None
        delivery.provider_status = provider_status[:50]
        delivery.updated_at = utc_now()
        session.add(delivery)
    session.refresh(delivery)
    return delivery


__all__ = [
    "NotificationLanguage",
    "get_settings", "update_settings", "quiet_hours_end", "local_date", "local_moment",
    "notify_retailer", "notify_staff", "get_notification", "mark_read", "deliveries_for",
    "record_provider_status",
]
