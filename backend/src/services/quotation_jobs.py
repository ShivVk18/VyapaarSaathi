"""
Quotation and CMS background jobs.

  reminder.quotation_followup  one reminder for a quotation still waiting for an answer
  quotation.expire             close a quotation at the end of its validity
  crm.sync_contact             save the retailer's current sales state in the CMS (Kipps.AI)

Every job re-reads the current state, so a late, repeated or reordered job
cannot act on a quotation that was answered meanwhile.
"""

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlmodel import Session, select

from src.core.config import settings
from src.integrations.crm import CrmProvider, QuotationState, RetailerContact, SalesInterest
from src.integrations.messaging import ProviderError
from src.integrations.phone import InvalidPhoneNumber, normalize_phone
from src.integrations.registry import get_crm_provider
from src.jobs.registry import DeferJob, JobContext, PermanentJobError, RetryableJobError, default_job_registry
from src.models.background_job import BackgroundJob
from src.models.base import utc_now
from src.models.conversation import ConversationChannel, ConversationStatus
from src.models.notification import NotificationStatus, NotificationType
from src.models.order import Order
from src.models.outbound_delivery import ReplyKind
from src.models.quotation import (
    LIVE_QUOTATION,
    CrmContact,
    FollowUpStatus,
    QuotationFollowUp,
    QuotationStatus,
    SalesInquiry,
    SalesQuotation,
)
from src.models.retailer import Retailer
from src.notifications.templates import format_inr
from src.services import conversation_service, job_service, notification_service, quotation_service, quotation_texts
from src.services.ai.decision_engine import qty
from src.services.event_service import record_domain_event
from src.services.notification_jobs import QUOTATION_FOLLOWUP, _scoped, _skipped, _uuid


EXPIRE = "quotation.expire"
CRM_SYNC = "crm.sync_contact"

TAG_INQUIRY = "sales_inquiry"
STAGE_TAGS = {
    QuotationStatus.SENT: "quotation_sent",
    QuotationStatus.ACCEPTED: "quotation_accepted",
    QuotationStatus.REJECTED: "quotation_rejected",
    QuotationStatus.EXPIRED: "quotation_expired",
    QuotationStatus.CONVERTED: "order_converted",
}
MANAGED_TAGS = frozenset({TAG_INQUIRY, *STAGE_TAGS.values()})


# --- scheduling (caller's transaction) -----------------------------------------------

def workflow_job(session: Session, distributor_id: UUID, quotation_id: UUID | str) -> BackgroundJob | None:
    """The send fallback of a quotation handed to the n8n workflow (automation_service), else None."""
    return job_service.find_by_key(session, distributor_id, f"automation-send:{quotation_id}")


def follow_up_key(quotation_id: UUID | str) -> str:
    return f"reminder:quotation:{quotation_id}:1"


def schedule_expiry(session: Session, distributor_id: UUID, quotation_id: UUID | str, valid_until: datetime):
    return job_service.enqueue(session, distributor_id, EXPIRE, {"quotation_id": str(quotation_id)},
                               idempotency_key=f"quotation-expire:{quotation_id}", run_at=valid_until)


def schedule_follow_up(session: Session, quotation: SalesQuotation) -> QuotationFollowUp | None:
    """The one follow-up of a quotation that was just sent. The caller holds the quotation lock."""
    tenant = notification_service.get_settings(session, quotation.distributor_id)
    if not settings.QUOTATION_FOLLOWUP_ENABLED or not tenant.quotation_followup_enabled:
        return None
    if quotation.status != QuotationStatus.SENT:
        return None
    existing = session.exec(select(QuotationFollowUp).where(
        QuotationFollowUp.quotation_id == quotation.id, QuotationFollowUp.sequence == 1)).first()
    if existing is not None:
        return existing
    minutes = tenant.quotation_followup_delay_minutes or settings.QUOTATION_FOLLOWUP_DELAY_MINUTES
    due = (quotation.sent_at or utc_now()) + timedelta(minutes=minutes)
    if due >= quotation.valid_until:
        return None
    run_at = due
    if settings.workflow_runs_for(quotation.distributor_id) and workflow_job(
            session, quotation.distributor_id, quotation.id) is not None:
        # n8n asks for it when it is due; this job is then only the fallback.
        late = due + timedelta(minutes=settings.AUTOMATION_FOLLOWUP_FALLBACK_MINUTES)
        run_at = late if late < quotation.valid_until else due
    follow_up = QuotationFollowUp(distributor_id=quotation.distributor_id, quotation_id=quotation.id, due_at=due)
    job = job_service.enqueue(session, quotation.distributor_id, QUOTATION_FOLLOWUP,
                              {"quotation_id": str(quotation.id), "followup_id": str(follow_up.id)},
                              idempotency_key=follow_up_key(quotation.id), run_at=run_at)
    session.flush()
    follow_up.job_id = job.id
    session.add(follow_up)
    session.flush()
    return follow_up


# --- handlers ------------------------------------------------------------------------------

def send_follow_up(session: Session, distributor_id: UUID, quotation_id: UUID) -> QuotationFollowUp | None:
    """
    Send the quotation's follow-up if it is still appropriate, else mark it
    SKIPPED. One that already left SCHEDULED is returned unchanged, so the
    job and the n8n workflow may both ask. Raises DeferJob in quiet hours.
    """
    d = distributor_id
    quotation = quotation_service.get_quotation(session, d, quotation_id)
    # Same order as message processing: conversation first, then the quotation.
    conversation = conversation_service.find_open_conversation(
        session, d, quotation.retailer_id, ConversationChannel.WHATSAPP, lock=True)
    quotation = quotation_service.get_quotation(session, d, quotation.id, lock=True)
    follow_up = session.exec(
        select(QuotationFollowUp)
        .where(QuotationFollowUp.quotation_id == quotation.id, QuotationFollowUp.sequence == 1)
        .with_for_update().execution_options(populate_existing=True)
    ).first()
    if follow_up is None:
        return None
    if follow_up.status != FollowUpStatus.SCHEDULED:
        return follow_up

    tenant = notification_service.get_settings(session, d)
    reason = (
        f"QUOTATION_{quotation.status.value}" if quotation.status != QuotationStatus.SENT
        else "QUOTATION_EXPIRED" if quotation_service.is_expired(quotation)
        else "FOLLOWUP_DISABLED" if not (settings.QUOTATION_FOLLOWUP_ENABLED and tenant.quotation_followup_enabled)
        else f"CONVERSATION_{conversation.status.value}"  # a person is talking to the retailer
        if conversation is not None and conversation.status != ConversationStatus.ACTIVE
        else None
    )
    if reason is None:
        items = quotation_service.items_of(session, quotation.id)
        notification = notification_service.notify_retailer(
            session, d, retailer_id=quotation.retailer_id, notification_type=NotificationType.QUOTATION_FOLLOWUP,
            context={"quotation_number": quotation.quotation_number, "amount": format_inr(quotation.total_amount),
                     "items": quotation_texts.items_line(items),
                     "valid_until": quotation_service.valid_until_text(session, quotation)},
            idempotency_key=follow_up_key(quotation.id), entity_type="quotation", entity_id=quotation.id, job_id=follow_up.job_id,
            respect_quiet_hours=True, kind=ReplyKind.QUOTATION_FOLLOWUP,
            template_name=settings.KIPPS_FOLLOWUP_TEMPLATE,
            template_parameters=quotation_service.template_parameters(session, quotation))
        if notification.status == NotificationStatus.SKIPPED:
            reason = notification.skip_reason
    if reason is not None:
        follow_up.status, follow_up.skip_reason = FollowUpStatus.SKIPPED, reason[:100]
    else:
        follow_up.status = FollowUpStatus.QUEUED
        follow_up.outbound_delivery_id = notification.outbound_delivery_id
        record_domain_event(session, d, "sales.quotation.followup_due", "quotation", quotation.id, {
            "quotation_id": quotation.id, "quotation_number": quotation.quotation_number,
            "retailer_id": quotation.retailer_id, "followup_id": follow_up.id, "sequence": follow_up.sequence})
    follow_up.updated_at = utc_now()
    session.add(follow_up)
    return follow_up


@default_job_registry.register
class QuotationFollowUpJob:
    job_type = QUOTATION_FOLLOWUP

    def handle(self, session: Session, job: JobContext) -> dict[str, Any]:
        quotation = _scoped(session, SalesQuotation, job.distributor_id, job.payload.get("quotation_id"), "quotation")
        before = session.exec(select(QuotationFollowUp.status).where(
            QuotationFollowUp.id == _uuid(job.payload.get("followup_id"), "followup_id"),
            QuotationFollowUp.quotation_id == quotation.id)).first()
        follow_up = send_follow_up(session, job.distributor_id, quotation.id) if before is not None else None
        if follow_up is None:
            raise PermanentJobError("FOLLOWUP_NOT_FOUND", "follow-up not found for this quotation")
        if before == FollowUpStatus.SCHEDULED and follow_up.status == FollowUpStatus.QUEUED:
            return {"outcome": "followup:QUEUED", "followup_id": str(follow_up.id)}
        return _skipped(follow_up.skip_reason or follow_up.status.value)


@default_job_registry.register
class ExpireQuotationJob:
    job_type = EXPIRE

    def handle(self, session: Session, job: JobContext) -> dict[str, Any]:
        quotation_id = _scoped(session, SalesQuotation, job.distributor_id, job.payload.get("quotation_id"),
                               "quotation").id
        quotation = quotation_service.get_quotation(session, job.distributor_id, quotation_id, lock=True)
        if quotation.status not in LIVE_QUOTATION:
            return _skipped(f"QUOTATION_{quotation.status.value}")
        if not quotation_service.is_expired(quotation):
            raise DeferJob(quotation.valid_until, "VALIDITY_EXTENDED")
        quotation_service.expire_in_tx(session, quotation)
        return {"outcome": "expired"}


# --- CMS ---------------------------------------------------------------------------------------

def _locked_contact(session: Session, distributor_id: UUID, retailer_id: UUID, provider: str) -> CrmContact:
    """One sync per retailer at a time: two could otherwise create the contact twice."""
    session.execute(
        pg_insert(CrmContact)
        .values(**CrmContact(distributor_id=distributor_id, retailer_id=retailer_id, provider=provider).model_dump())
        .on_conflict_do_nothing(constraint="uq_crm_contact_retailer_provider"))
    return session.exec(
        select(CrmContact)
        .where(CrmContact.distributor_id == distributor_id, CrmContact.retailer_id == retailer_id,
               CrmContact.provider == provider)
        .with_for_update().execution_options(populate_existing=True)
    ).one()


def _inquiry_text(inquiry: SalesInquiry) -> str:
    parts = [" ".join(filter(None, [qty(i["quantity"]) if i.get("quantity") else None, i.get("unit"), i.get("product")]))
             for i in inquiry.items]
    return ", ".join(p for p in parts if p)[:500] or "-"


def sync_contact(session: Session, distributor_id: UUID, retailer_id: UUID, provider: CrmProvider) -> dict[str, Any]:
    """
    Write the retailer's latest inquiry, quotation, follow-up and order to
    the CMS. Business data was committed long before: a CMS failure here only
    retries this job.
    """
    retailer = _scoped(session, Retailer, distributor_id, retailer_id, "retailer")
    try:
        phone = normalize_phone(retailer.phone)
    except InvalidPhoneNumber:
        raise PermanentJobError("INVALID_PHONE", "retailer phone is not a valid number") from None
    contact = _locked_contact(session, distributor_id, retailer.id, provider.name)
    first_save = contact.external_contact_id is None

    def latest(model):
        return session.exec(select(model).where(
            model.distributor_id == distributor_id, model.retailer_id == retailer.id,
        ).order_by(model.created_at.desc()).limit(1)).first()

    inquiry: SalesInquiry | None = latest(SalesInquiry)
    quotation: SalesQuotation | None = latest(SalesQuotation)

    ref = provider.upsert_retailer_contact(
        RetailerContact(str(retailer.id), retailer.name, phone), external_id=contact.external_contact_id)
    if inquiry is not None:
        provider.update_sales_interest(ref, SalesInterest(
            intent=inquiry.intent, inquiry=_inquiry_text(inquiry), inquired_at=inquiry.created_at.isoformat()))
    tags = [TAG_INQUIRY] if inquiry is not None else []
    if quotation is not None:
        follow_up = session.exec(
            select(QuotationFollowUp).where(QuotationFollowUp.quotation_id == quotation.id)
            .order_by(QuotationFollowUp.sequence.desc()).limit(1)).first()
        order = session.get(Order, quotation.converted_order_id) if quotation.converted_order_id else None
        provider.update_quotation_status(ref, QuotationState(
            quotation_number=quotation.quotation_number, status=quotation.status.value,
            total=str(quotation.total_amount), valid_until=quotation.valid_until.isoformat(),
            followup_status=follow_up.status.value if follow_up else "",
            order_number=order.order_number if order else ""))
        if quotation.status in STAGE_TAGS:
            tags.append(STAGE_TAGS[quotation.status])
    provider.apply_sales_tags(ref, tags, managed=MANAGED_TAGS)

    contact.external_contact_id, contact.tags, contact.last_synced_at = ref.external_id, tags, utc_now()
    contact.updated_at = utc_now()
    session.add(contact)
    if first_save:
        record_domain_event(session, distributor_id, "sales.retailer.contact_saved", "retailer", retailer.id, {
            "retailer_id": retailer.id, "provider": provider.name, "external_contact_id": ref.external_id,
            "created": ref.created})
    return {"outcome": "synced", "created": ref.created}


@default_job_registry.register
class CrmSyncJob:
    job_type = CRM_SYNC

    def handle(self, session: Session, job: JobContext) -> dict[str, Any]:
        provider = get_crm_provider()
        if provider is None:
            return _skipped("CRM_NOT_CONFIGURED")
        retailer_id = _uuid(job.payload.get("retailer_id"), "retailer_id")
        if since := job.payload.get("unless_synced_since"):
            if session.exec(select(CrmContact.id).where(
                    CrmContact.distributor_id == job.distributor_id, CrmContact.retailer_id == retailer_id,
                    CrmContact.provider == provider.name,
                    CrmContact.last_synced_at >= datetime.fromisoformat(since))).first():
                return _skipped("ALREADY_SYNCED")
        try:
            return sync_contact(session, job.distributor_id, retailer_id, provider)
        except ProviderError as exc:
            if exc.retryable:
                raise RetryableJobError(f"{exc.code}: {exc.message}") from None
            raise PermanentJobError(exc.code, exc.message) from None
