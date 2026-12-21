"""
Notification and reminder jobs: scheduling (called from outbox event
handlers, inside their transaction) and the job handlers that run them.

Scheduling is separate from delivery:

  domain event ──outbox worker──> event handler ──enqueue──> BackgroundJob
  BackgroundJob ──job worker──> handler ──NotificationService──> Notification
       └─ retailer: OutboundDelivery ──outbox worker──> MessagingProvider

Job types
  notification.send            one notification, built from current DB state
  reminder.approval_pending    staff: an approval is still PENDING
  reminder.order_processing    staff: a CONFIRMED order has not moved on
  reminder.exception_followup  staff: a conversation is still NEEDS_HUMAN
  reminder.payment             retailer: payment due soon / overdue (chained)

Every handler re-reads the record when it runs and does nothing for
cancelled, rejected or resolved records, so a reminder scheduled days ago
cannot fire for something already handled. Reminders only notify: none of
them writes to the credit ledger, orders or approvals.
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlmodel import Session, select

from src.jobs.registry import JobContext, PermanentJobError, default_job_registry
from src.models.approval import Approval, ApprovalStatus
from src.models.background_job import BackgroundJob
from src.models.conversation import Conversation, ConversationStatus
from src.models.notification import NotificationAudience, NotificationType
from src.models.order import Order, OrderStatus
from src.models.quotation import SalesQuotation
from src.models.retailer import Retailer
from src.notifications import templates
from src.notifications.templates import TemplateError, format_inr
from src.services import (
    credit_service,
    job_service,
    notification_service,
    quotation_texts,
    whatsapp_channel_service,
)


NOTIFY = "notification.send"
APPROVAL_REMINDER = "reminder.approval_pending"
PROCESSING_REMINDER = "reminder.order_processing"
EXCEPTION_FOLLOWUP = "reminder.exception_followup"
PAYMENT_REMINDER = "reminder.payment"
QUOTATION_FOLLOWUP = "reminder.quotation_followup"  # handled in services.quotation_jobs
REMINDER_JOB_TYPES = (APPROVAL_REMINDER, PROCESSING_REMINDER, EXCEPTION_FOLLOWUP, PAYMENT_REMINDER,
                      QUOTATION_FOLLOWUP)

T = NotificationType
CLOSED_ORDER = frozenset({OrderStatus.CANCELLED, OrderStatus.REJECTED})


# --- scheduling (caller's transaction) ---------------------------------------------------

def schedule_notification(
    session: Session,
    distributor_id: UUID,
    *,
    key: str,
    notification_type: NotificationType,
    audience: NotificationAudience,
    entity_type: str,
    entity_id: UUID | str,
    retailer_id: UUID | str | None = None,
    variant: str = templates.DEFAULT,
    reason_code: str | None = None,
    order_status: str | None = None,
) -> BackgroundJob:
    if audience == NotificationAudience.RETAILER and retailer_id is None:
        raise ValueError("retailer notifications need a retailer_id")
    return job_service.enqueue(session, distributor_id, NOTIFY, {
        "notification_type": notification_type.value, "audience": audience.value, "variant": variant,
        "entity_type": entity_type, "entity_id": str(entity_id),
        "retailer_id": str(retailer_id) if retailer_id else None, "reason_code": reason_code,
        "order_status": order_status,
    }, idempotency_key=f"notify:{key}")


def schedule_approval_reminder(session: Session, distributor_id: UUID, approval_id: UUID,
                               requested_at: datetime) -> BackgroundJob | None:
    minutes = notification_service.get_settings(session, distributor_id).approval_reminder_minutes
    if not minutes:
        return None
    return job_service.enqueue(session, distributor_id, APPROVAL_REMINDER, {"approval_id": approval_id},
                               idempotency_key=f"reminder:approval:{approval_id}",
                               run_at=requested_at + timedelta(minutes=minutes))


def schedule_processing_reminder(session: Session, distributor_id: UUID, order_id: UUID,
                                 confirmed_at: datetime) -> BackgroundJob | None:
    hours = notification_service.get_settings(session, distributor_id).processing_reminder_hours
    if not hours:
        return None
    return job_service.enqueue(session, distributor_id, PROCESSING_REMINDER,
                               {"order_id": order_id, "confirmed_at": confirmed_at},
                               idempotency_key=f"reminder:processing:{order_id}",
                               run_at=confirmed_at + timedelta(hours=hours))


def schedule_exception_followup(session: Session, distributor_id: UUID, conversation_id: UUID,
                                escalation_id: UUID, escalated_at: datetime) -> BackgroundJob | None:
    minutes = notification_service.get_settings(session, distributor_id).exception_followup_minutes
    if not minutes:
        return None
    return job_service.enqueue(
        session, distributor_id, EXCEPTION_FOLLOWUP,
        {"conversation_id": conversation_id, "escalation_id": escalation_id},
        idempotency_key=f"reminder:exception:{conversation_id}:{escalation_id}",
        run_at=escalated_at + timedelta(minutes=minutes),
    )


def payment_reminder_time(settings, due_date: date, sequence: int) -> datetime:
    """Sequence 0: `days_before` the due date; n >= 1: n overdue intervals after it (local 10:00)."""
    if sequence == 0:
        day = due_date - timedelta(days=settings.payment_reminder_days_before)
    else:
        day = due_date + timedelta(days=settings.overdue_reminder_interval_days * sequence)
    return notification_service.local_moment(settings, day)


def schedule_payment_reminder(session: Session, distributor_id: UUID, order_id: UUID | str, due_date: date,
                              sequence: int = 0) -> BackgroundJob | None:
    settings = notification_service.get_settings(session, distributor_id)
    if settings.payment_terms_days is None or sequence > settings.overdue_reminder_max:
        return None
    return job_service.enqueue(
        session, distributor_id, PAYMENT_REMINDER,
        {"order_id": str(order_id), "due_date": due_date.isoformat(), "sequence": sequence},
        idempotency_key=f"reminder:payment:{order_id}:{sequence}",
        run_at=payment_reminder_time(settings, due_date, sequence),
    )


# --- context from current state -----------------------------------------------------------

def _uuid(value: Any, field: str) -> UUID:
    try:
        return UUID(str(value))
    except (TypeError, ValueError) as exc:
        raise PermanentJobError("INVALID_PAYLOAD", f"{field} is not a valid id") from exc


def _scoped(session: Session, model: type, distributor_id: UUID, record_id: Any, what: str):
    """Load a record of this tenant only; anything else is a permanent failure."""
    row = session.exec(
        select(model).where(model.id == _uuid(record_id, f"{what}_id"), model.distributor_id == distributor_id)
    ).first()
    if row is None:
        raise PermanentJobError(f"{what.upper()}_NOT_FOUND", f"{what} not found for this distributor")
    return row


def _retailer_name(session: Session, distributor_id: UUID, retailer_id: UUID) -> str:
    return _scoped(session, Retailer, distributor_id, retailer_id, "retailer").name


def _order_context(session: Session, distributor_id: UUID, order: Order) -> dict[str, Any]:
    return {"order_number": order.order_number, "amount": format_inr(order.total_amount),
            "order_status": order.status.value,
            "retailer_name": _retailer_name(session, distributor_id, order.retailer_id)}


def _reason_label(reason: str | None) -> str:
    """Only the reason code (e.g. HUMAN_INTENT), never free text from a message."""
    code = (reason or "").split(":", 1)[0].strip()
    return code.replace("_", " ").lower() or "needs attention"


def _skipped(reason: str) -> dict[str, Any]:
    return {"outcome": f"skipped:{reason}"}


def _sent(notification) -> dict[str, Any]:
    return {"outcome": f"notification:{notification.status.value}", "notification_id": str(notification.id)}


# --- job handlers ----------------------------------------------------------------------------

@default_job_registry.register
class SendNotificationJob:
    job_type = NOTIFY

    def handle(self, session: Session, job: JobContext) -> dict[str, Any]:
        p = job.payload
        try:
            notification_type = NotificationType(p["notification_type"])
            audience = NotificationAudience(p["audience"])
        except (KeyError, ValueError) as exc:
            raise PermanentJobError("INVALID_PAYLOAD", "unknown notification type or audience") from exc
        entity_type, entity_id = p.get("entity_type"), p.get("entity_id")
        variant = p.get("variant") or templates.DEFAULT
        d = job.distributor_id

        context: dict[str, Any]
        if entity_type == "order":
            order = _scoped(session, Order, d, entity_id, "order")
            if order.status in CLOSED_ORDER and notification_type == T.ORDER_CONFIRMED:
                return _skipped("ORDER_CLOSED")
            context = _order_context(session, d, order)
            if notification_type == T.ORDER_STATUS_UPDATED and p.get("order_status"):
                context["order_status"] = p["order_status"]
        elif entity_type == "approval":
            approval = _scoped(session, Approval, d, entity_id, "approval")
            if approval.status != ApprovalStatus.PENDING:
                return _skipped("APPROVAL_DECIDED")
            order = _scoped(session, Order, d, approval.order_id, "order")
            context = {**_order_context(session, d, order), "reason": (approval.reason or "-")[:200]}
        elif entity_type == "conversation":
            conversation = _scoped(session, Conversation, d, entity_id, "conversation")
            if notification_type == T.STAFF_HANDOFF_REQUIRED and conversation.status != ConversationStatus.NEEDS_HUMAN:
                return _skipped("CONVERSATION_RESOLVED")
            context = {"retailer_name": _retailer_name(session, d, conversation.retailer_id),
                       "reason": _reason_label(p.get("reason_code"))}
        elif entity_type == "quotation":
            quotation = _scoped(session, SalesQuotation, d, entity_id, "quotation")
            context = {"quotation_number": quotation.quotation_number, "amount": format_inr(quotation.total_amount),
                       "retailer_name": _retailer_name(session, d, quotation.retailer_id),
                       "reason": _reason_label(p.get("reason_code"))}
            if quotation.converted_order_id:
                context["order_number"] = _scoped(session, Order, d, quotation.converted_order_id, "order").order_number
        else:
            raise PermanentJobError("INVALID_PAYLOAD", f"unsupported entity type {entity_type!r}")

        common = dict(notification_type=notification_type, context=context, idempotency_key=job.idempotency_key,
                      variant=variant, entity_type=entity_type, entity_id=entity_id, job_id=job.id)
        try:
            if audience == NotificationAudience.RETAILER:
                if notification_type == T.ORDER_CONFIRMED:
                    # For providers that send approved templates only: {{1}} retailer name, {{2}} order number.
                    common.update(template="ORDER_CONFIRMED", template_parameters=quotation_texts.template_values(
                        context["retailer_name"][:100],
                        whatsapp_channel_service.with_sender(session, d, context["order_number"])))
                notification = notification_service.notify_retailer(
                    session, d, retailer_id=_uuid(p.get("retailer_id"), "retailer_id"), **common)
            else:
                notification = notification_service.notify_staff(session, d, **common)
        except TemplateError as exc:
            raise PermanentJobError("TEMPLATE_ERROR", str(exc)) from exc
        return _sent(notification)


@default_job_registry.register
class ApprovalReminderJob:
    job_type = APPROVAL_REMINDER

    def handle(self, session: Session, job: JobContext) -> dict[str, Any]:
        d = job.distributor_id
        if not notification_service.get_settings(session, d).approval_reminder_minutes:
            return _skipped("DISABLED")
        approval = _scoped(session, Approval, d, job.payload.get("approval_id"), "approval")
        if approval.status != ApprovalStatus.PENDING:
            return _skipped("APPROVAL_DECIDED")
        order = _scoped(session, Order, d, approval.order_id, "order")
        return _sent(notification_service.notify_staff(
            session, d, notification_type=T.APPROVAL_REQUIRED, variant=templates.REMINDER,
            context=_order_context(session, d, order), idempotency_key=job.idempotency_key,
            entity_type="approval", entity_id=approval.id, job_id=job.id,
        ))


@default_job_registry.register
class OrderProcessingReminderJob:
    job_type = PROCESSING_REMINDER

    def handle(self, session: Session, job: JobContext) -> dict[str, Any]:
        d = job.distributor_id
        settings = notification_service.get_settings(session, d)
        if not settings.processing_reminder_hours:
            return _skipped("DISABLED")
        order = _scoped(session, Order, d, job.payload.get("order_id"), "order")
        if order.status != OrderStatus.CONFIRMED:
            return _skipped(f"ORDER_{order.status.value}")
        try:
            confirmed_at = datetime.fromisoformat(str(job.payload.get("confirmed_at")))
        except ValueError:
            confirmed_at = order.updated_at
        context = {**_order_context(session, d, order),
                   "confirmed_on": notification_service.local_date(settings, confirmed_at).strftime("%d-%m-%Y")}
        return _sent(notification_service.notify_staff(
            session, d, notification_type=T.ORDER_STATUS_UPDATED, variant=templates.PROCESSING_OVERDUE,
            context=context, idempotency_key=job.idempotency_key, entity_type="order", entity_id=order.id,
            job_id=job.id,
        ))


@default_job_registry.register
class ExceptionFollowupJob:
    job_type = EXCEPTION_FOLLOWUP

    def handle(self, session: Session, job: JobContext) -> dict[str, Any]:
        d = job.distributor_id
        if not notification_service.get_settings(session, d).exception_followup_minutes:
            return _skipped("DISABLED")
        conversation = _scoped(session, Conversation, d, job.payload.get("conversation_id"), "conversation")
        if conversation.status != ConversationStatus.NEEDS_HUMAN:
            return _skipped("CONVERSATION_RESOLVED")
        return _sent(notification_service.notify_staff(
            session, d, notification_type=T.STAFF_HANDOFF_REQUIRED, variant=templates.REMINDER,
            context={"retailer_name": _retailer_name(session, d, conversation.retailer_id)},
            idempotency_key=job.idempotency_key, entity_type="conversation", entity_id=conversation.id,
            job_id=job.id,
        ))


@default_job_registry.register
class PaymentReminderJob:
    """
    Read-only on money: it compares the retailer's ledger balance with the
    order total to decide whether anything is still owed (the ledger does not
    allocate payments to orders) and never writes to the ledger.
    """

    job_type = PAYMENT_REMINDER

    def handle(self, session: Session, job: JobContext) -> dict[str, Any]:
        d, p = job.distributor_id, job.payload
        settings = notification_service.get_settings(session, d)
        if settings.payment_terms_days is None:
            return _skipped("DISABLED")
        order = _scoped(session, Order, d, p.get("order_id"), "order")
        if order.status in CLOSED_ORDER:
            return _skipped("ORDER_CLOSED")
        try:
            due_date = date.fromisoformat(str(p.get("due_date")))
            sequence = int(p.get("sequence", 0))
        except (TypeError, ValueError) as exc:
            raise PermanentJobError("INVALID_PAYLOAD", "bad due_date or sequence") from exc
        outstanding = credit_service.get_outstanding_balance(session, d, order.retailer_id)
        if outstanding <= Decimal("0"):
            return _skipped("NOTHING_OUTSTANDING")

        context = {"order_number": order.order_number, "amount": format_inr(min(order.total_amount, outstanding)),
                   "due_date": due_date.strftime("%d-%m-%Y")}
        try:
            notification = notification_service.notify_retailer(
                session, d, retailer_id=order.retailer_id, notification_type=T.PAYMENT_REMINDER,
                variant=templates.DUE_SOON if sequence == 0 else templates.OVERDUE, context=context,
                idempotency_key=job.idempotency_key, entity_type="order", entity_id=order.id, job_id=job.id,
                respect_quiet_hours=True, template="PAYMENT_REMINDER",
                template_parameters=quotation_texts.template_values(
                    _retailer_name(session, d, order.retailer_id)[:100],
                    whatsapp_channel_service.with_sender(session, d, context["order_number"]),
                    context["amount"], context["due_date"]),
            )
        except TemplateError as exc:
            raise PermanentJobError("TEMPLATE_ERROR", str(exc)) from exc
        schedule_payment_reminder(session, d, order.id, due_date, sequence + 1)
        return _sent(notification)
