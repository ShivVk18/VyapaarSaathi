"""
The n8n workflow's side of the sales flow: SAVE -> ACTION -> FOLLOW-UP.

With AUTOMATION_MODE=n8n the AI engine still checks and prices a quotation,
but holds it (hold_in_tx) instead of queueing it. n8n is told that it is
ready and then asks for each step through /api/v1/automation:

  sales.quotation.ready ──outbox──> automation.start_workflow job ──> n8n webhook
  n8n ──> save_contact, send_quotation, next_step, send_follow_up

n8n decides only when a step runs. Whether it may run is decided here, under
the same locks as everything else. If n8n does not ask in time, the job
automation.send_fallback sends the quotation, and the follow-up's own job
runs AUTOMATION_FOLLOWUP_FALLBACK_MINUTES after it was due.

Lock order: conversation -> order draft -> quotation -> follow-up.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
from sqlmodel import Session, select

from src.core.config import settings
from src.core.database import atomic
from src.core.request_context import SYSTEM_ACTOR
from src.integrations.messaging import ProviderError
from src.jobs.registry import DeferJob, JobContext, PermanentJobError, RetryableJobError, default_job_registry
from src.models.ai_analysis import AIMessageAnalysis
from src.models.background_job import BackgroundJob
from src.models.base import utc_now
from src.models.message import MessageSenderType
from src.models.notification import NotificationAudience, NotificationType
from src.models.outbound_delivery import DeliveryStatus, OutboundDelivery
from src.models.quotation import FollowUpStatus, QuotationFollowUp, QuotationStatus, SalesInquiry, SalesQuotation
from src.services import conversation_service, job_service, notification_jobs, quotation_jobs, quotation_service
from src.services.audit_service import audit
from src.services.event_service import record_domain_event
from src.services.exceptions import ConflictError, UpstreamError


READY_EVENT = "sales.quotation.ready"
START = "automation.start_workflow"
SEND_FALLBACK = "automation.send_fallback"
WEBHOOK_HEADER = "X-VyapaarSaathi-Key"

Q = QuotationStatus
MIN_WAIT = timedelta(seconds=5)
RECEIPT_WAIT = timedelta(seconds=15)
MAX_WAIT = timedelta(minutes=5)
# The outbox worker schedules the follow-up moments after the quotation is SENT.
SCHEDULING_GRACE = timedelta(minutes=1)


@dataclass(frozen=True)
class Step:
    result: str
    reason: str | None = None
    check_again_at: datetime | None = None


def _soon(at: datetime) -> datetime:
    return max(at, utc_now() + MIN_WAIT)


# --- handing a quotation to the workflow (caller's transaction) --------------------------

def hold_in_tx(session: Session, quotation: SalesQuotation, *, message_id: UUID) -> bool:
    """
    Leave the quotation for n8n to send, with the fallback that sends it if
    n8n does not. False if it was already handed over: send it directly.
    """
    d = quotation.distributor_id
    if quotation_jobs.workflow_job(session, d, quotation.id) is not None:
        return False
    job_service.enqueue(
        session, d, SEND_FALLBACK, {"quotation_id": quotation.id, "message_id": message_id},
        idempotency_key=f"automation-send:{quotation.id}",
        run_at=utc_now() + timedelta(seconds=settings.AUTOMATION_SEND_FALLBACK_SECONDS))
    record_domain_event(session, d, READY_EVENT, "quotation", quotation.id, {
        "quotation_id": quotation.id, "quotation_number": quotation.quotation_number})
    return True


def is_held(session: Session, quotation: SalesQuotation) -> bool:
    """Handed to the workflow and not queued yet, so the retailer cannot have seen it."""
    return quotation.status == Q.DRAFT and quotation.outbound_delivery_id is None \
        and quotation_jobs.workflow_job(session, quotation.distributor_id, quotation.id) is not None


def schedule_start(session: Session, distributor_id: UUID, quotation_id: UUID | str, *, event_id: UUID,
                   occurred_at: datetime) -> BackgroundJob:
    return job_service.enqueue(
        session, distributor_id, START,
        {"quotation_id": str(quotation_id), "event_id": event_id, "occurred_at": occurred_at},
        idempotency_key=f"automation-start:{quotation_id}")


def _handed_over(session: Session, distributor_id: UUID, quotation_id: UUID) -> BackgroundJob:
    quotation_service.get_quotation(session, distributor_id, quotation_id)  # 404 for another tenant
    job = quotation_jobs.workflow_job(session, distributor_id, quotation_id)
    if job is None:
        raise ConflictError("QUOTATION_NOT_IN_WORKFLOW", "This quotation is not handled by the workflow")
    return job


# --- SAVE ------------------------------------------------------------------------------------

def save_contact(session: Session, distributor_id: UUID,
                 quotation_id: UUID) -> tuple[Step, str | None, bool, SalesInquiry | None]:
    """Save the retailer's current sales state in the CMS now. Returns (step, provider, created, inquiry)."""
    _handed_over(session, distributor_id, quotation_id)
    quotation = quotation_service.get_quotation(session, distributor_id, quotation_id)
    inquiry = session.get(SalesInquiry, quotation.inquiry_id) if quotation.inquiry_id else None
    provider = quotation_jobs.get_crm_provider()
    if provider is None:
        return Step("SKIPPED", "CRM_NOT_CONFIGURED"), None, False, inquiry
    try:
        with atomic(session):
            synced = quotation_jobs.sync_contact(session, distributor_id, quotation.retailer_id, provider)
    except ProviderError as exc:
        raise UpstreamError(exc.code, "The CMS could not be updated") from None
    except PermanentJobError as exc:
        return Step("SKIPPED", exc.code), provider.name, False, inquiry
    return Step("SAVED"), provider.name, bool(synced["created"]), inquiry


# --- ACTION ----------------------------------------------------------------------------------

def _send_in_tx(session: Session, distributor_id: UUID, quotation_id: UUID, message_id: UUID) -> Step:
    d = distributor_id
    conversation_id = quotation_service.get_quotation(session, d, quotation_id).conversation_id
    conversation = conversation_service.get_conversation(session, d, conversation_id, lock=True)
    quotation, draft = quotation_service._lock_with_draft(session, d, quotation_id)
    # A failed delivery is not repeated here: staff were told and can send it again.
    if quotation.outbound_delivery_id is not None or quotation.status == Q.SENT:
        return Step("ALREADY_QUEUED")
    if quotation.status == Q.EXPIRED:
        superseded = quotation.status_reason == quotation_service.SUPERSEDED
        return Step("SKIPPED", "SUPERSEDED" if superseded else "EXPIRED")
    if quotation.status != Q.DRAFT:
        return Step("SKIPPED", "ALREADY_ANSWERED")
    if draft is None or draft.version != quotation.draft_version:
        return Step("SKIPPED", "SUPERSEDED")
    if quotation_service.is_expired(quotation):
        return Step("SKIPPED", "EXPIRED")
    if not conversation_service.ai_may_respond(conversation):
        quotation.status_reason, quotation.updated_at = "WITH_STAFF", utc_now()
        session.add(quotation)
        notification_jobs.schedule_notification(
            session, d, key=f"{NotificationType.QUOTATION_NEEDS_ATTENTION.value}:automation:{quotation.id}",
            notification_type=NotificationType.QUOTATION_NEEDS_ATTENTION, audience=NotificationAudience.STAFF,
            entity_type="quotation", entity_id=quotation.id, reason_code="WITH_STAFF")
        return Step("SKIPPED", "WITH_STAFF")

    # Exactly the reply the engine prepared and checked, under the key it would have used.
    text = session.exec(select(AIMessageAnalysis.suggested_reply).where(
        AIMessageAnalysis.message_id == message_id, AIMessageAnalysis.distributor_id == d)).first()
    quotation_service.queue_in_tx(
        session, quotation, conversation, text=text or quotation_service.text_of(session, quotation),
        idempotency_key=f"ai-reply:{message_id}", sender_type=MessageSenderType.AI_AGENT)
    audit(session, SYSTEM_ACTOR, d, "quotation.send_requested", "quotation", quotation.id,
          new_values={"delivery_id": quotation.outbound_delivery_id, "via": "automation"})
    return Step("QUEUED")


def send_quotation(session: Session, distributor_id: UUID, quotation_id: UUID) -> Step:
    """Queue the held quotation. Repeating it, or racing the fallback, sends nothing twice."""
    message_id = UUID(str(_handed_over(session, distributor_id, quotation_id).payload["message_id"]))
    with atomic(session):
        step = _send_in_tx(session, distributor_id, quotation_id, message_id)
    if step.result == "SKIPPED":
        return step
    return Step(step.result, None, utc_now() + RECEIPT_WAIT)


# --- FOLLOW-UP -------------------------------------------------------------------------------

def _follow_up(session: Session, quotation: SalesQuotation) -> QuotationFollowUp | None:
    return session.exec(select(QuotationFollowUp).where(
        QuotationFollowUp.quotation_id == quotation.id, QuotationFollowUp.sequence == 1)).first()


def next_step(session: Session, distributor_id: UUID, quotation_id: UUID) -> tuple[Step, SalesQuotation]:
    """What the workflow should do now: WAIT (until check_again_at), FOLLOW_UP or DONE. Changes nothing."""
    _handed_over(session, distributor_id, quotation_id)
    quotation = quotation_service.get_quotation(session, distributor_id, quotation_id)
    return _next_step(session, quotation, utc_now()), quotation


def _next_step(session: Session, quotation: SalesQuotation, now: datetime) -> Step:
    if quotation.status not in (Q.DRAFT, Q.SENT):
        return Step("DONE", f"QUOTATION_{quotation.status.value}")
    if quotation_service.is_expired(quotation, now):
        return Step("DONE", "QUOTATION_EXPIRED")
    if quotation.status == Q.DRAFT:
        delivery = session.get(OutboundDelivery, quotation.outbound_delivery_id) \
            if quotation.outbound_delivery_id else None
        if delivery is None:
            return Step("DONE", "NOT_SENT")
        if delivery.status not in (DeliveryStatus.PENDING, DeliveryStatus.SENT):
            return Step("DONE", f"DELIVERY_{delivery.status.value}")
        # Ask less often the longer the provider takes.
        return Step("WAIT", "DELIVERY_PENDING", now + min(max(now - delivery.created_at, RECEIPT_WAIT), MAX_WAIT))

    follow_up = _follow_up(session, quotation)
    if follow_up is None:
        if now - quotation.sent_at < SCHEDULING_GRACE:
            return Step("WAIT", "FOLLOW_UP_NOT_SCHEDULED", now + RECEIPT_WAIT)
        return Step("DONE", "NO_FOLLOW_UP")
    if follow_up.status != FollowUpStatus.SCHEDULED:
        return Step("DONE", follow_up.skip_reason or f"FOLLOW_UP_{follow_up.status.value}")
    if follow_up.due_at > now:
        return Step("WAIT", "FOLLOW_UP_NOT_DUE", _soon(follow_up.due_at))
    return Step("FOLLOW_UP")


def send_follow_up(session: Session, distributor_id: UUID, quotation_id: UUID) -> Step:
    """Send the follow-up if it is due and still appropriate (quotation_jobs.send_follow_up decides)."""
    _handed_over(session, distributor_id, quotation_id)
    follow_up = _follow_up(session, quotation_service.get_quotation(session, distributor_id, quotation_id))
    if follow_up is None:
        return Step("SKIPPED", "NO_FOLLOW_UP")
    if follow_up.status == FollowUpStatus.SCHEDULED and follow_up.due_at > utc_now():
        return Step("DEFERRED", "FOLLOW_UP_NOT_DUE", _soon(follow_up.due_at))
    already = follow_up.status in (FollowUpStatus.QUEUED, FollowUpStatus.SENT)
    try:
        with atomic(session):
            follow_up = quotation_jobs.send_follow_up(session, distributor_id, quotation_id)
            status, reason = follow_up.status, follow_up.skip_reason
    except DeferJob as exc:
        return Step("DEFERRED", exc.reason, _soon(exc.run_at))
    if status in (FollowUpStatus.QUEUED, FollowUpStatus.SENT):
        return Step("ALREADY_QUEUED" if already else "QUEUED")
    return Step("SKIPPED", reason or f"FOLLOW_UP_{status.value}")


# --- jobs --------------------------------------------------------------------------------------

def _client() -> httpx.Client:
    return httpx.Client(timeout=settings.N8N_TIMEOUT_SECONDS)


@default_job_registry.register
class StartWorkflowJob:
    """Tell n8n that a quotation is ready. The body carries ids only; n8n reads the rest from the API."""

    job_type = START

    def handle(self, session: Session, job: JobContext) -> dict[str, Any]:
        d = job.distributor_id
        if not settings.workflow_runs_for(d):
            return {"outcome": "skipped:WORKFLOW_OFF"}
        quotation = quotation_service.get_quotation(session, d, UUID(str(job.payload["quotation_id"])))
        if quotation.status not in (Q.DRAFT, Q.SENT):
            return {"outcome": f"skipped:QUOTATION_{quotation.status.value}"}
        body = {"event_id": job.payload["event_id"], "event_type": READY_EVENT, "quotation_id": str(quotation.id),
                "occurred_at": job.payload["occurred_at"]}
        try:
            with _client() as client:
                response = client.post(settings.N8N_WEBHOOK_URL, json=body, headers={
                    WEBHOOK_HEADER: settings.N8N_WEBHOOK_SECRET.get_secret_value()})
        except httpx.HTTPError as exc:
            raise RetryableJobError(f"N8N_UNREACHABLE: {type(exc).__name__}") from None
        if response.status_code in (401, 403):
            raise PermanentJobError("N8N_AUTH_FAILED", "n8n rejected N8N_WEBHOOK_SECRET")
        if not response.is_success:  # 404: the workflow is not active (yet)
            raise RetryableJobError(f"N8N_ERROR: n8n returned {response.status_code}")
        return {"outcome": "started"}


@default_job_registry.register
class SendFallbackJob:
    """n8n did not send a held quotation in time (or did: then this finds nothing to do)."""

    job_type = SEND_FALLBACK

    def handle(self, session: Session, job: JobContext) -> dict[str, Any]:
        step = _send_in_tx(session, job.distributor_id, UUID(str(job.payload["quotation_id"])),
                           UUID(str(job.payload["message_id"])))
        return {"outcome": step.result + (f":{step.reason}" if step.reason else "")}
