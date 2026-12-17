"""
Event handlers that turn domain events into notification and reminder jobs.
They only write rows (jobs, and the payment.due event) in the handler's
transaction, which commits with its receipt: a redelivered event schedules
nothing new (job idempotency keys are derived from the event id). Nothing
is sent here, and nothing is sent inside the business transaction that
recorded the event.

  order.confirmed                 retailer ORDER_CONFIRMED; staff processing reminder;
                                  payment.due when the tenant has payment terms
  order.status_changed            retailer ORDER_STATUS_UPDATED (PROCESSING, DISPATCHED, DELIVERED)
  order.cancelled                 retailer ORDER_STATUS_UPDATED, if it had been confirmed
  order.rejected                  retailer ORDER_REJECTED
  approval.requested              staff APPROVAL_REQUIRED / CREDIT_LIMIT_EXCEEDED; approval reminder
  conversation.escalated_to_human staff STAFF_HANDOFF_REQUIRED; follow-up reminder
  inventory.stock_exception       staff STOCK_EXCEPTION (once per draft)
  payment.due                     retailer payment reminders (due soon, then overdue)
"""

from datetime import date, timedelta
from decimal import Decimal

from sqlmodel import Session

from src.events.registry import EventEnvelope, default_registry
from src.models.notification import NotificationAudience as A
from src.models.notification import NotificationType as T
from src.models.order import OrderStatus
from src.services import notification_jobs, notification_service
from src.services.event_service import record_domain_event


RETAILER_STATUS_UPDATES = frozenset({OrderStatus.PROCESSING.value, OrderStatus.DISPATCHED.value,
                                     OrderStatus.DELIVERED.value})
CONFIRMED_OR_LATER = frozenset({OrderStatus.CONFIRMED.value, OrderStatus.PROCESSING.value,
                                OrderStatus.DISPATCHED.value, OrderStatus.DELIVERED.value})


def _scheduled(*jobs) -> dict:
    return {"scheduled": [str(job.id) for job in jobs if job is not None]}


@default_registry.register
class OrderConfirmedNotifier:
    name = "order_confirmed_notifier"
    event_types = ("order.confirmed",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p, d = event.payload, event.distributor_id
        return _scheduled(
            notification_jobs.schedule_notification(
                session, d, key=f"ORDER_CONFIRMED:{event.id}", notification_type=T.ORDER_CONFIRMED,
                audience=A.RETAILER, entity_type="order", entity_id=p["order_id"], retailer_id=p["retailer_id"]),
            notification_jobs.schedule_processing_reminder(session, d, p["order_id"], event.occurred_at),
        )


@default_registry.register
class PaymentDueRecorder:
    """
    The ledger has no due dates, so the due date is the confirmation date (in
    the tenant's timezone) plus the tenant's payment terms. Records a
    payment.due fact; it does not touch the ledger.
    """

    name = "payment_due_recorder"
    event_types = ("order.confirmed",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p, d = event.payload, event.distributor_id
        settings = notification_service.get_settings(session, d)
        amount = Decimal(str(p.get("total_amount") or "0"))
        if settings.payment_terms_days is None or amount <= 0:
            return {"payment_due": None}
        due = notification_service.local_date(settings, event.occurred_at) + timedelta(
            days=settings.payment_terms_days)
        record_domain_event(session, d, "payment.due", "order", p["order_id"], {
            "order_id": p["order_id"], "order_number": p.get("order_number"), "retailer_id": p["retailer_id"],
            "amount": amount, "due_date": due.isoformat(),
        })
        return {"payment_due": due.isoformat()}


@default_registry.register
class PaymentDueScheduler:
    name = "payment_due_reminder_scheduler"
    event_types = ("payment.due",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p = event.payload
        return _scheduled(notification_jobs.schedule_payment_reminder(
            session, event.distributor_id, p["order_id"], date.fromisoformat(p["due_date"])))


@default_registry.register
class OrderStatusChangedNotifier:
    name = "order_status_changed_notifier"
    event_types = ("order.status_changed", "order.cancelled")

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p = event.payload
        status = str(p.get("status"))
        if event.event_type == "order.cancelled":
            if str(p.get("previous_status")) not in CONFIRMED_OR_LATER:
                return {"skipped": "never confirmed"}  # e.g. an AI draft order that was rolled back
        elif status not in RETAILER_STATUS_UPDATES:
            return {"skipped": f"no retailer update for {status}"}
        return _scheduled(notification_jobs.schedule_notification(
            session, event.distributor_id, key=f"ORDER_STATUS_UPDATED:{event.id}",
            notification_type=T.ORDER_STATUS_UPDATED, audience=A.RETAILER, entity_type="order",
            entity_id=p["order_id"], retailer_id=p["retailer_id"], order_status=status))


@default_registry.register
class OrderRejectedNotifier:
    name = "order_rejected_notifier"
    event_types = ("order.rejected",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p = event.payload
        return _scheduled(notification_jobs.schedule_notification(
            session, event.distributor_id, key=f"ORDER_REJECTED:{event.id}", notification_type=T.ORDER_REJECTED,
            audience=A.RETAILER, entity_type="order", entity_id=p["order_id"], retailer_id=p["retailer_id"]))


@default_registry.register
class ApprovalRequestedNotifier:
    name = "approval_requested_notifier"
    event_types = ("approval.requested",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p, d = event.payload, event.distributor_id
        kind = T.CREDIT_LIMIT_EXCEEDED if p.get("reason_code") == "CREDIT_LIMIT_EXCEEDED" else T.APPROVAL_REQUIRED
        return _scheduled(
            notification_jobs.schedule_notification(
                session, d, key=f"{kind.value}:{event.id}", notification_type=kind, audience=A.STAFF,
                entity_type="approval", entity_id=p["approval_id"]),
            notification_jobs.schedule_approval_reminder(session, d, p["approval_id"], event.occurred_at),
        )


@default_registry.register
class EscalationNotifier:
    name = "staff_handoff_notifier"
    event_types = ("conversation.escalated_to_human",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p, d = event.payload, event.distributor_id
        return _scheduled(
            notification_jobs.schedule_notification(
                session, d, key=f"STAFF_HANDOFF_REQUIRED:{event.id}", notification_type=T.STAFF_HANDOFF_REQUIRED,
                audience=A.STAFF, entity_type="conversation", entity_id=p["conversation_id"],
                reason_code=str(p.get("escalation_reason") or p.get("reason") or "")[:100]),
            notification_jobs.schedule_exception_followup(session, d, p["conversation_id"], event.id,
                                                          event.occurred_at),
        )


@default_registry.register
class StockExceptionNotifier:
    name = "stock_exception_notifier"
    event_types = ("inventory.stock_exception",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p = event.payload
        scope = p.get("draft_id") or p.get("message_id") or event.id
        return _scheduled(notification_jobs.schedule_notification(
            session, event.distributor_id, key=f"STOCK_EXCEPTION:{scope}", notification_type=T.STOCK_EXCEPTION,
            audience=A.STAFF, entity_type="conversation", entity_id=p["conversation_id"]))
