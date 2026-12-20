"""
Event handlers of the sales workflow. Like every outbox handler they run
once per event (receipt) and in their own transaction.

  sales.*                          save the retailer's state in the CMS (crm.sync_contact job)
  sales.quotation.created          schedule its expiry
  sales.quotation.ready            start the n8n workflow (only with AUTOMATION_MODE=n8n)
  message.delivery_finished        quotation DRAFT -> SENT, or tell staff it did not go out;
                                   follow-up SENT / FAILED
  sales.quotation.sent             schedule the follow-up
  sales.quotation.accepted         create the order (RECEIVED: staff still confirm it)
  sales.quotation.converted_to_order   tell staff an order waits for confirmation
"""

from datetime import datetime, timedelta
from uuid import UUID

from sqlmodel import Session, select

from src.core.config import settings
from src.events.registry import EventEnvelope, default_registry
from src.integrations.registry import get_crm_provider
from src.models.base import utc_now
from src.models.notification import NotificationAudience, NotificationType
from src.models.outbound_delivery import DeliveryStatus, OutboundDelivery, ReplyKind
from src.models.quotation import FollowUpStatus, QuotationFollowUp, QuotationStatus, SalesQuotation
from src.services import automation_service, job_service, notification_jobs, quotation_jobs, quotation_service
from src.services.exceptions import ConflictError
from src.services.outbound_message_service import FINISHED_EVENT


def _tell_staff(session: Session, quotation: SalesQuotation, kind: NotificationType, *, key: str,
                reason: str | None = None) -> None:
    notification_jobs.schedule_notification(
        session, quotation.distributor_id, key=f"{kind.value}:{key}", notification_type=kind,
        audience=NotificationAudience.STAFF, entity_type="quotation", entity_id=quotation.id, reason_code=reason)


@default_registry.register
class CrmSyncScheduler:
    name = "crm_contact_sync_scheduler"
    event_types = ("sales.inquiry.received", "sales.quotation.created", "sales.quotation.sent",
                   "sales.quotation.accepted", "sales.quotation.rejected", "sales.quotation.expired",
                   "sales.quotation.followup_due", "sales.quotation.converted_to_order")

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        if get_crm_provider() is None:
            return {"skipped": "no CRM provider configured"}
        payload, run_at = {"retailer_id": str(event.payload["retailer_id"])}, None
        if self._saved_by_workflow(session, event):
            # n8n saves the contact first. This job is the fallback, and must
            # not keep the job worker busy while the workflow is starting.
            run_at = utc_now() + timedelta(seconds=settings.AUTOMATION_SEND_FALLBACK_SECONDS)
            payload["unless_synced_since"] = event.occurred_at.isoformat()
        job = job_service.enqueue(session, event.distributor_id, quotation_jobs.CRM_SYNC, payload,
                                  idempotency_key=f"crm-sync:{event.id}", run_at=run_at)
        return {"scheduled": str(job.id)}

    @staticmethod
    def _saved_by_workflow(session: Session, event: EventEnvelope) -> bool:
        if event.event_type not in ("sales.inquiry.received", "sales.quotation.created") \
                or not settings.workflow_runs_for(event.distributor_id):
            return False
        quotation_id = event.payload.get("quotation_id")
        if quotation_id is None and event.payload.get("draft_id"):
            quotation_id = session.exec(select(SalesQuotation.id).where(
                SalesQuotation.draft_id == UUID(str(event.payload["draft_id"])),
                SalesQuotation.distributor_id == event.distributor_id)
                .order_by(SalesQuotation.created_at.desc()).limit(1)).first()
        return quotation_id is not None and quotation_jobs.workflow_job(
            session, event.distributor_id, quotation_id) is not None


@default_registry.register
class QuotationWorkflowStarter:
    name = "quotation_workflow_starter"
    event_types = (automation_service.READY_EVENT,)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        job = automation_service.schedule_start(session, event.distributor_id, event.payload["quotation_id"],
                                                event_id=event.id, occurred_at=event.occurred_at)
        return {"scheduled": str(job.id)}


@default_registry.register
class QuotationExpiryScheduler:
    name = "quotation_expiry_scheduler"
    event_types = ("sales.quotation.created",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p = event.payload
        job = quotation_jobs.schedule_expiry(session, event.distributor_id, p["quotation_id"],
                                             datetime.fromisoformat(str(p["valid_until"])))
        return {"scheduled": str(job.id)}


@default_registry.register
class QuotationDeliveryTracker:
    name = "quotation_delivery_tracker"
    event_types = (FINISHED_EVENT,)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        p, d = event.payload, event.distributor_id
        status = DeliveryStatus(p["status"])
        delivery = session.get(OutboundDelivery, UUID(str(p["delivery_id"])))
        if p["kind"] == ReplyKind.QUOTATION_FOLLOWUP.value:
            return self._follow_up(session, delivery, status)
        quotation = session.exec(
            select(SalesQuotation)
            .where(SalesQuotation.outbound_delivery_id == delivery.id, SalesQuotation.distributor_id == d)
            .with_for_update()).first()
        if quotation is None:
            return {"skipped": "superseded by another delivery"}
        if status == DeliveryStatus.SENT:
            quotation_service.mark_sent_in_tx(session, quotation)
        elif quotation.status == QuotationStatus.DRAFT:
            quotation.status_reason = f"DELIVERY_{status.value}"
            quotation.updated_at = utc_now()
            session.add(quotation)
            _tell_staff(session, quotation, NotificationType.QUOTATION_NEEDS_ATTENTION, key=str(event.id),
                        reason=quotation.status_reason)
        return {"quotation_status": quotation.status.value, "delivery": status.value}

    @staticmethod
    def _follow_up(session: Session, delivery: OutboundDelivery, status: DeliveryStatus) -> dict:
        follow_up = session.exec(select(QuotationFollowUp).where(
            QuotationFollowUp.outbound_delivery_id == delivery.id).with_for_update()).first()
        if follow_up is None or follow_up.status != FollowUpStatus.QUEUED:
            return {"skipped": "follow-up not waiting for a receipt"}
        if status == DeliveryStatus.SENT:
            follow_up.status, follow_up.sent_at = FollowUpStatus.SENT, delivery.sent_at or utc_now()
        else:
            follow_up.status = FollowUpStatus.FAILED
        follow_up.updated_at = utc_now()
        session.add(follow_up)
        return {"followup": follow_up.status.value}


@default_registry.register
class QuotationFollowUpScheduler:
    name = "quotation_followup_scheduler"
    event_types = ("sales.quotation.sent",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        quotation = quotation_service.get_quotation(session, event.distributor_id,
                                                    UUID(str(event.payload["quotation_id"])), lock=True)
        follow_up = quotation_jobs.schedule_follow_up(session, quotation)
        return {"followup": str(follow_up.id)} if follow_up else {"skipped": "disabled, answered or too close to expiry"}


@default_registry.register
class AcceptedQuotationConverter:
    """
    Places the order the retailer agreed to. It is created RECEIVED: stock is
    reserved and credit charged only when staff confirm it. If the order
    cannot be placed (stock was sold meanwhile) the quotation stays ACCEPTED
    and staff are told.
    """

    name = "accepted_quotation_converter"
    event_types = ("sales.quotation.accepted",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        quotation, draft = quotation_service._lock_with_draft(
            session, event.distributor_id, UUID(str(event.payload["quotation_id"])))
        if quotation.status != QuotationStatus.ACCEPTED:
            return {"skipped": quotation.status.value}
        if quotation_service.is_expired(quotation):
            quotation_service.expire_in_tx(session, quotation)
            _tell_staff(session, quotation, NotificationType.QUOTATION_NEEDS_ATTENTION, key=str(event.id),
                        reason="EXPIRED_AFTER_ACCEPTANCE")
            return {"skipped": "expired"}
        try:
            conversion = quotation_service.convert_in_tx(session, quotation, draft, actor=quotation_service.SYSTEM_ACTOR)
        except ConflictError as exc:  # raised before anything was written
            quotation.status_reason = exc.code
            quotation.updated_at = utc_now()
            session.add(quotation)
            _tell_staff(session, quotation, NotificationType.QUOTATION_NEEDS_ATTENTION, key=str(event.id), reason=exc.code)
            return {"not_converted": exc.code}
        return {"order_id": str(conversion.order.id)}


@default_registry.register
class QuotationConvertedNotifier:
    name = "quotation_converted_notifier"
    event_types = ("sales.quotation.converted_to_order",)

    def handle(self, session: Session, event: EventEnvelope) -> dict:
        quotation = quotation_service.get_quotation(session, event.distributor_id,
                                                    UUID(str(event.payload["quotation_id"])))
        _tell_staff(session, quotation, NotificationType.QUOTATION_ACCEPTED, key=str(event.id))
        return {"notified": True}
