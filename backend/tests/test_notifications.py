"""
Notifications and reminders end to end: domain event -> outbox handler ->
job -> NotificationService -> OutboundDelivery -> (fake) provider. No real
WhatsApp provider is called: deliveries go to an in-memory FakeProvider.
"""

import json
import logging
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from sqlmodel import select

from src.core.config import settings as app_settings
from src.core.database import atomic
from src.events.registry import default_registry
from src.integrations.kipps.adapter import KippsMessagingProvider
from src.integrations.kipps.client import KippsClient
from src.integrations.messaging import ProviderError, SendResult, UnsupportedByProvider
from src.models.background_job import BackgroundJob, JobStatus as J
from src.models.base import utc_now
from src.models.conversation import ConversationChannel, ConversationStatus
from src.models.credit_ledger import CreditLedger
from src.models.notification import (
    Notification,
    NotificationLanguage as L,
    NotificationSettings,
    NotificationType as T,
)
from src.models.outbound_delivery import DeliveryStatus, OutboundDelivery
from src.models.user import UserRole
from src.notifications import templates
from src.services import (
    approval_service,
    conversation_service,
    job_service,
    notification_jobs,
    notification_service,
    outbound_message_service,
    outbox_service,
)
from src.services.event_service import record_domain_event
from tests.conftest import auth_headers, make_user

import src.events.handlers  # noqa: F401  (registers event and job handlers)

W = "worker"
IST = ZoneInfo("Asia/Kolkata")


class FakeProvider:
    name = "fake"
    supports_text = True
    supports_delivery_status = False

    def __init__(self, errors=None) -> None:
        self.sent: list[dict] = []
        self.errors = list(errors or [])

    def send_text(self, *, to_phone, text, idempotency_key):
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append({"to": to_phone, "text": text, "key": idempotency_key})
        return SendResult(external_message_id=f"wamid.{len(self.sent)}", provider_status="accepted")

    def send_template(self, **kwargs):
        raise UnsupportedByProvider("not used")


@pytest.fixture()
def provider(monkeypatch) -> FakeProvider:
    fake = FakeProvider()
    monkeypatch.setattr(outbound_message_service, "get_messaging_provider", lambda: fake)
    return fake


@pytest.fixture()
def did(headers) -> UUID:
    return UUID(headers["X-Distributor-ID"])


# --- helpers ------------------------------------------------------------------------

def run_outbox(session) -> int:
    count = 0
    while claimed := outbox_service.claim_batch(session, W, limit=200):
        for event_id in claimed:
            outbox_service.process_claimed(session, event_id, W, registry=default_registry)
        count += len(claimed)
    return count


def run_jobs(session, now=None, job_types=None) -> list:
    results = []
    while claimed := job_service.claim_batch(session, W, limit=100, now=now, job_types=job_types):
        results += [job_service.run_claimed(session, j, W) for j in claimed]
    return results


def drain(session, now=None) -> None:
    """Run the outbox and the job worker until both are idle (due work only)."""
    for _ in range(10):
        if not run_outbox(session) and not run_jobs(session, now=now):
            return


def notifications(session, did, notification_type=None) -> list[Notification]:
    session.expire_all()
    statement = select(Notification).where(Notification.distributor_id == did)
    if notification_type:
        statement = statement.where(Notification.notification_type == notification_type)
    return list(session.exec(statement.order_by(Notification.created_at)).all())


def jobs(session, did, job_type) -> list[BackgroundJob]:
    session.expire_all()
    return list(session.exec(select(BackgroundJob).where(BackgroundJob.distributor_id == did,
                                                         BackgroundJob.job_type == job_type)
                             .order_by(BackgroundJob.run_at)).all())


def delivery(session, notification) -> OutboundDelivery:
    return session.get(OutboundDelivery, notification.outbound_delivery_id)


def place_order(client, headers, world, quantity="2") -> dict:
    order = client.post("/api/v1/orders/", json={
        "retailer_id": world.retailer["id"],
        "items": [{"product_id": world.cola["id"], "quantity": quantity}]}, headers=headers)
    assert order.status_code == 201, order.text
    return order.json()


def confirmed_order(client, headers, world) -> dict:
    order = place_order(client, headers, world)
    response = client.post(f"/api/v1/orders/{order['id']}/confirm", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def put_settings(client, headers, **values) -> dict:
    response = client.put("/api/v1/notification-settings/", json=values, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def ledger_rows(session, did) -> int:
    return len(session.exec(select(CreditLedger.id).where(CreditLedger.distributor_id == did)).all())


# --- order events -> retailer WhatsApp ------------------------------------------------------

def test_order_confirmation_is_sent_after_commit_once(client, session, headers, world, did, provider):
    order = confirmed_order(client, headers, world)
    assert provider.sent == []                       # nothing sent inside the business transaction
    assert notifications(session, did) == []

    drain(session)
    [note] = notifications(session, did, T.ORDER_CONFIRMED)
    assert note.status.value == "QUEUED" and note.retailer_id == UUID(world.retailer["id"])
    assert note.body is None                          # the text lives in the conversation, not here
    sent = delivery(session, note)
    assert sent.status == DeliveryStatus.SENT and sent.external_message_id == "wamid.1"
    assert len(provider.sent) == 1 and provider.sent[0]["to"] == "+919876543210"
    text = provider.sent[0]["text"]
    assert order["order_number"] in text and "₹70.00" in text and "confirm ho gaya" in text  # Hinglish default

    # Redelivery of every event and job changes nothing.
    drain(session)
    run_outbox(session)
    assert len(provider.sent) == 1 and len(notifications(session, did, T.ORDER_CONFIRMED)) == 1
    [reminder] = jobs(session, did, notification_jobs.PROCESSING_REMINDER)
    assert reminder.status == J.PENDING and reminder.run_at > utc_now() + timedelta(hours=23)


def test_repeated_event_handling_schedules_one_job_and_one_message(client, session, headers, world, did, provider):
    confirmed_order(client, headers, world)
    run_outbox(session)
    event = session.exec(select(BackgroundJob).where(BackgroundJob.distributor_id == did,
                                                     BackgroundJob.job_type == notification_jobs.NOTIFY)).one()
    # The same scheduling call again (as a redelivered handler would make) returns the same job.
    again = job_service.enqueue(session, did, notification_jobs.NOTIFY, {}, idempotency_key=event.idempotency_key)
    assert again.id == event.id
    # Running the notification step twice (a job retried after a crash) queues one delivery.
    retailer_id = UUID(world.retailer["id"])
    with atomic(session):
        first = notification_service.notify_retailer(
            session, did, retailer_id=retailer_id, notification_type=T.ORDER_REJECTED,
            context={"order_number": "X-1"}, idempotency_key="dup-test")
    with atomic(session):
        second = notification_service.notify_retailer(
            session, did, retailer_id=retailer_id, notification_type=T.ORDER_REJECTED,
            context={"order_number": "X-1"}, idempotency_key="dup-test")
    assert first.id == second.id
    drain(session)
    assert sum("X-1" in m["text"] for m in provider.sent) == 1


def test_status_updates_use_the_retailers_language(client, session, headers, world, did, provider):
    client.patch(f"/api/v1/retailers/{world.retailer['id']}", json={"preferred_language": "HI"}, headers=headers)
    order = confirmed_order(client, headers, world)
    for status in ("PROCESSING", "DISPATCHED"):
        response = client.post(f"/api/v1/orders/{order['id']}/status", json={"status": status}, headers=headers)
        assert response.status_code == 200, response.text
    drain(session)
    updates = notifications(session, did, T.ORDER_STATUS_UPDATED)
    assert [n.language for n in updates] == [L.HI, L.HI]
    texts = [m["text"] for m in provider.sent]
    assert any("तैयार हो रहा" in t for t in texts) and any("रवाना" in t for t in texts)
    assert all("आपका ऑर्डर" in t for t in texts)


def test_cancellation_notifies_only_for_confirmed_orders(client, session, headers, world, did, provider):
    unconfirmed = place_order(client, headers, world)
    client.post(f"/api/v1/orders/{unconfirmed['id']}/cancel", json={"reason": "duplicate"}, headers=headers)
    order = confirmed_order(client, headers, world)
    client.post(f"/api/v1/orders/{order['id']}/cancel", json={"reason": "retailer asked"}, headers=headers)
    drain(session)
    [cancelled] = notifications(session, did, T.ORDER_STATUS_UPDATED)
    assert cancelled.entity_id == order["id"]
    assert any("cancel ho gaya" in m["text"] for m in provider.sent)


def test_opted_out_retailer_gets_nothing(client, session, headers, world, did, provider):
    response = client.patch(f"/api/v1/retailers/{world.retailer['id']}",
                            json={"notifications_opt_out": True}, headers=headers)
    assert response.status_code == 200 and response.json()["notifications_opt_out"] is True
    confirmed_order(client, headers, world)
    drain(session)
    [note] = notifications(session, did, T.ORDER_CONFIRMED)
    assert note.status.value == "SKIPPED" and note.skip_reason == "RETAILER_OPTED_OUT"
    assert provider.sent == [] and note.outbound_delivery_id is None


def test_tenant_can_switch_retailer_notifications_off(client, session, headers, world, did, provider):
    put_settings(client, headers, retailer_notifications_enabled=False)
    confirmed_order(client, headers, world)
    drain(session)
    assert notifications(session, did, T.ORDER_CONFIRMED)[0].skip_reason == "RETAILER_NOTIFICATIONS_DISABLED"
    assert provider.sent == []


# --- approvals -> staff in-app -----------------------------------------------------------------

def request_approval(client, headers, world) -> dict:
    order = place_order(client, headers, world)
    response = client.post("/api/v1/approvals/", json={"order_id": order["id"], "reason": "new retailer"},
                           headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def test_approval_request_notifies_staff_and_reminds_while_pending(client, session, headers, world, did, provider):
    approval = request_approval(client, headers, world)
    drain(session)
    [note] = notifications(session, did, T.APPROVAL_REQUIRED)
    assert note.audience.value == "STAFF" and note.channel.value == "IN_APP" and note.status.value == "DELIVERED"
    assert "Sharma Kirana" in note.body and "new retailer" in note.body
    assert provider.sent == []                                     # staff alerts are not WhatsApp

    [reminder] = jobs(session, did, notification_jobs.APPROVAL_REMINDER)
    assert timedelta(minutes=59) < reminder.run_at - note.created_at < timedelta(minutes=61)
    run_jobs(session, now=reminder.run_at + timedelta(seconds=1))
    notes = notifications(session, did, T.APPROVAL_REQUIRED)
    assert len(notes) == 2 and notes[1].title == "Approval still pending" and notes[1].entity_id == approval["id"]


def test_no_approval_reminder_after_decision_and_rejection_reaches_retailer(client, session, headers, world, did,
                                                                            provider):
    approval = request_approval(client, headers, world)
    drain(session)
    assert client.post(f"/api/v1/approvals/{approval['id']}/reject", headers=headers).status_code == 200
    drain(session)
    [reminder] = jobs(session, did, notification_jobs.APPROVAL_REMINDER)
    run_jobs(session, now=reminder.run_at + timedelta(seconds=1))
    assert jobs(session, did, notification_jobs.APPROVAL_REMINDER)[0].status == J.SUCCEEDED
    assert len(notifications(session, did, T.APPROVAL_REQUIRED)) == 1          # no reminder
    [rejected] = notifications(session, did, T.ORDER_REJECTED)
    assert rejected.status.value == "QUEUED" and "accept nahi ho saka" in provider.sent[0]["text"]


def test_credit_limit_approvals_are_flagged_to_staff(client, session, headers, world, did, provider):
    order = place_order(client, headers, world)
    owner = make_user(session, headers["X-Distributor-ID"], UserRole.OWNER)
    approval_service.request_approval(session, did, order_id=UUID(order["id"]), user=owner,
                                      reason="Credit limit exceeded", reason_code="CREDIT_LIMIT_EXCEEDED")
    drain(session)
    [note] = notifications(session, did, T.CREDIT_LIMIT_EXCEEDED)
    assert "credit limit" in note.body.lower() and notifications(session, did, T.APPROVAL_REQUIRED) == []


def test_processing_reminder_skips_orders_that_moved_on(client, session, headers, world, did, provider):
    order = confirmed_order(client, headers, world)
    drain(session)
    [reminder] = jobs(session, did, notification_jobs.PROCESSING_REMINDER)
    client.post(f"/api/v1/orders/{order['id']}/status", json={"status": "PROCESSING"}, headers=headers)
    drain(session)
    run_jobs(session, now=reminder.run_at + timedelta(seconds=1))
    staff_notes = [n for n in notifications(session, did) if n.audience.value == "STAFF"]
    assert staff_notes == []


def test_processing_reminder_for_a_stuck_order(client, session, headers, world, did, provider):
    order = confirmed_order(client, headers, world)
    drain(session)
    [reminder] = jobs(session, did, notification_jobs.PROCESSING_REMINDER)
    run_jobs(session, now=reminder.run_at + timedelta(seconds=1))
    [note] = [n for n in notifications(session, did, T.ORDER_STATUS_UPDATED) if n.audience.value == "STAFF"]
    assert order["order_number"] in note.body and "abhi tak process nahi hua" in note.body


# --- escalations and stock exceptions -----------------------------------------------------------

def escalate(session, did, retailer_id):
    with atomic(session):
        conversation = conversation_service.get_or_create_open_conversation(
            session, did, retailer_id, ConversationChannel.WHATSAPP)
        conversation_service.escalate_to_human(session, conversation,
                                               reason="HUMAN_INTENT: retailer wants to talk about +919876543210")
    return conversation


def test_escalation_notifies_staff_and_follows_up_until_resolved(client, session, headers, world, did, provider):
    put_settings(client, headers, default_language="EN")
    conversation = escalate(session, did, UUID(world.retailer["id"]))
    drain(session)
    [note] = notifications(session, did, T.STAFF_HANDOFF_REQUIRED)
    assert note.body == "The conversation with Sharma Kirana needs a person: human intent"
    assert "9876543210" not in note.body                       # reason code only, never message text
    [followup] = jobs(session, did, notification_jobs.EXCEPTION_FOLLOWUP)
    assert timedelta(minutes=119) < followup.run_at - note.created_at < timedelta(minutes=121)
    run_jobs(session, now=followup.run_at + timedelta(seconds=1))
    assert [n.title for n in notifications(session, did, T.STAFF_HANDOFF_REQUIRED)][-1] == \
        "Conversation still waiting for a person"

    # Once a person has taken it over, a later follow-up does nothing.
    staff = make_user(session, headers["X-Distributor-ID"], UserRole.STAFF)
    with atomic(session):
        conversation = conversation_service.get_conversation(session, did, conversation.id, lock=True)
        conversation.status = ConversationStatus.HANDOFF
        conversation.assigned_user_id = staff.id
        session.add(conversation)
        notification_jobs.schedule_exception_followup(session, did, conversation.id, conversation.id, utc_now())
    run_jobs(session, now=utc_now() + timedelta(hours=3))
    assert len(notifications(session, did, T.STAFF_HANDOFF_REQUIRED)) == 2


def test_stock_exception_notifies_staff_once_per_draft(client, session, headers, world, did, provider):
    with atomic(session):
        conversation = conversation_service.get_or_create_open_conversation(
            session, did, UUID(world.retailer["id"]), ConversationChannel.WHATSAPP)
    for message in range(2):
        with atomic(session):
            record_domain_event(session, did, "inventory.stock_exception", "conversation", conversation.id, {
                "conversation_id": conversation.id, "retailer_id": conversation.retailer_id,
                "draft_id": "draft-1", "message_id": f"m{message}", "decision": "OUT_OF_STOCK"})
    drain(session)
    [note] = notifications(session, did, T.STOCK_EXCEPTION)
    assert "out of stock" in note.body or "stock mein nahi" in note.body


# --- payment reminders ----------------------------------------------------------------------------

def test_payment_reminders_follow_terms_and_never_touch_the_ledger(client, session, headers, world, did, provider):
    put_settings(client, headers, payment_terms_days=7, payment_reminder_days_before=1,
                 overdue_reminder_interval_days=3, overdue_reminder_max=2, quiet_hours_start=None,
                 quiet_hours_end=None)
    order = confirmed_order(client, headers, world)
    drain(session)
    [due_soon] = jobs(session, did, notification_jobs.PAYMENT_REMINDER)
    due_date = (utc_now().astimezone(IST).date() + timedelta(days=7))
    assert due_soon.payload["due_date"] == due_date.isoformat()
    assert due_soon.run_at == datetime.combine(due_date - timedelta(days=1), time(10), tzinfo=IST)

    ledger_before = ledger_rows(session, did)
    run_jobs(session, now=due_soon.run_at + timedelta(minutes=1))
    [reminder] = notifications(session, did, T.PAYMENT_REMINDER)
    assert reminder.status.value == "QUEUED"
    drain(session)
    assert f"{due_date:%d-%m-%Y} tak due hai" in provider.sent[-1]["text"] and order["order_number"] in \
        provider.sent[-1]["text"]
    assert ledger_rows(session, did) == ledger_before                # read-only on money

    overdue = jobs(session, did, notification_jobs.PAYMENT_REMINDER)[1]
    assert overdue.payload["sequence"] == 1
    assert overdue.run_at == datetime.combine(due_date + timedelta(days=3), time(10), tzinfo=IST)

    # Paid in full: the next reminder finds nothing outstanding and stops the chain.
    paid = client.post("/api/v1/credit-ledger/", json={
        "retailer_id": world.retailer["id"], "transaction_type": "PAYMENT", "amount": "70.00",
        "description": "UPI"}, headers=headers)
    assert paid.status_code == 201, paid.text
    run_jobs(session, now=overdue.run_at + timedelta(minutes=1))
    assert len(notifications(session, did, T.PAYMENT_REMINDER)) == 1
    assert len(jobs(session, did, notification_jobs.PAYMENT_REMINDER)) == 2


def test_payment_reminder_carries_the_template_of_the_retailers_language(client, session, headers, world, did, provider,
                                                                         monkeypatch):
    monkeypatch.setattr(app_settings, "KIPPS_PAYMENT_REMINDER_TEMPLATE", "reminder")
    monkeypatch.setattr(app_settings, "KIPPS_PAYMENT_REMINDER_TEMPLATE_HI", "reminder_hi")
    put_settings(client, headers, payment_terms_days=7, default_language="HI", quiet_hours_start=None,
                 quiet_hours_end=None)
    order = confirmed_order(client, headers, world)
    drain(session)
    [job] = jobs(session, did, notification_jobs.PAYMENT_REMINDER)
    run_jobs(session, now=job.run_at + timedelta(minutes=1))
    [reminder] = notifications(session, did, T.PAYMENT_REMINDER)
    delivery = session.get(OutboundDelivery, reminder.outbound_delivery_id)
    due_date = utc_now().astimezone(IST).date() + timedelta(days=7)
    assert delivery.template_name == "reminder_hi"
    assert delivery.template_parameters == [
        world.retailer["name"], order["order_number"], "₹70.00", f"{due_date:%d-%m-%Y}"]


def test_no_payment_reminder_for_cancelled_orders(client, session, headers, world, did, provider):
    put_settings(client, headers, payment_terms_days=7)
    order = confirmed_order(client, headers, world)
    drain(session)
    client.post(f"/api/v1/orders/{order['id']}/cancel", json={"reason": "x"}, headers=headers)
    drain(session)
    [job] = jobs(session, did, notification_jobs.PAYMENT_REMINDER)
    run_jobs(session, now=job.run_at + timedelta(minutes=1))
    assert notifications(session, did, T.PAYMENT_REMINDER) == []
    assert jobs(session, did, notification_jobs.PAYMENT_REMINDER)[0].status == J.SUCCEEDED


def test_no_payment_terms_no_payment_events(client, session, headers, world, did, provider):
    confirmed_order(client, headers, world)
    drain(session)
    assert jobs(session, did, notification_jobs.PAYMENT_REMINDER) == []


def test_reminders_respect_quiet_hours(client, session, headers, world, did, provider, monkeypatch):
    put_settings(client, headers, payment_terms_days=7, quiet_hours_start="21:00", quiet_hours_end="08:00")
    confirmed_order(client, headers, world)
    drain(session)
    [job] = jobs(session, did, notification_jobs.PAYMENT_REMINDER)
    night = datetime.combine(job.run_at.astimezone(IST).date(), time(22, 30), tzinfo=IST)
    monkeypatch.setattr(notification_service, "utc_now", lambda: night.astimezone(timezone.utc))
    assert run_jobs(session, now=night, job_types=[notification_jobs.PAYMENT_REMINDER]) == [J.PENDING]
    deferred = jobs(session, did, notification_jobs.PAYMENT_REMINDER)[0]
    assert deferred.attempt_count == 0
    assert deferred.run_at == datetime.combine(night.date() + timedelta(days=1), time(8), tzinfo=IST)
    assert notifications(session, did, T.PAYMENT_REMINDER) == []


def test_quiet_hours_window():
    s = NotificationSettings(distributor_id=UUID(int=1), timezone="Asia/Kolkata",
                             quiet_hours_start=time(21), quiet_hours_end=time(8))
    at = lambda h, m=0: datetime(2026, 12, 17, h, m, tzinfo=IST).astimezone(timezone.utc)  # noqa: E731
    assert notification_service.quiet_hours_end(s, at(12)) is None
    assert notification_service.quiet_hours_end(s, at(23)) == datetime(2026, 12, 18, 8, tzinfo=IST)
    assert notification_service.quiet_hours_end(s, at(2)) == datetime(2026, 12, 17, 8, tzinfo=IST)
    assert notification_service.quiet_hours_end(s, at(8)) is None
    s.quiet_hours_start, s.quiet_hours_end = time(13), time(15)          # same-day window
    assert notification_service.quiet_hours_end(s, at(14)) == datetime(2026, 12, 17, 15, tzinfo=IST)
    s.timezone = "Asia/Dubai"                                             # 12:00 IST = 10:30 Dubai
    assert notification_service.quiet_hours_end(s, at(12)) is None
    s.quiet_hours_start = None
    assert notification_service.quiet_hours_end(s, at(14)) is None


# --- provider failures -----------------------------------------------------------------------

def test_provider_failure_is_retried_by_the_outbox_and_visible(client, session, headers, world, did, provider):
    provider.errors = [ProviderError("RATE_LIMITED", "429", retryable=True)]
    confirmed_order(client, headers, world)
    drain(session)
    [note] = notifications(session, did, T.ORDER_CONFIRMED)
    assert delivery(session, note).status == DeliveryStatus.PENDING and provider.sent == []
    body = client.get(f"/api/v1/notifications/{note.id}", headers=headers).json()
    assert body["delivery"]["status"] == "PENDING"

    run_outbox_later = outbox_service.claim_batch(session, W, limit=50, now=utc_now() + timedelta(hours=2))
    for event_id in run_outbox_later:
        outbox_service.process_claimed(session, event_id, W, registry=default_registry)
    session.expire_all()
    assert delivery(session, note).status == DeliveryStatus.SENT and len(provider.sent) == 1


def test_kipps_free_text_limit_is_reported_not_hidden(client, session, headers, world, did, monkeypatch):
    import httpx

    calls = []
    transport = httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(500))
    kipps = KippsMessagingProvider(KippsClient(api_key="test-key-not-real", transport=transport))
    monkeypatch.setattr(outbound_message_service, "get_messaging_provider", lambda: kipps)
    confirmed_order(client, headers, world)
    drain(session)
    [note] = notifications(session, did, T.ORDER_CONFIRMED)
    body = client.get(f"/api/v1/notifications/{note.id}", headers=headers).json()
    assert body["delivery"]["status"] == "UNSUPPORTED" and body["delivery"]["error_code"] == "UNSUPPORTED"
    assert calls == []                                   # no undocumented endpoint was called
    assert "test-key-not-real" not in json.dumps(body)


# --- tenant isolation ---------------------------------------------------------------------------

def test_job_cannot_reach_another_tenants_records(client, session, headers, other_headers, world, did, provider):
    order = confirmed_order(client, headers, world)
    other = UUID(other_headers["X-Distributor-ID"])
    with atomic(session):
        job = notification_jobs.schedule_notification(
            session, other, key="cross-tenant", notification_type=T.ORDER_CONFIRMED,
            audience=notification_jobs.NotificationAudience.RETAILER, entity_type="order",
            entity_id=order["id"], retailer_id=world.retailer["id"])
    run_jobs(session, job_types=[notification_jobs.NOTIFY])
    session.expire_all()
    failed = session.get(BackgroundJob, job.id)
    assert failed.status == J.FAILED and "ORDER_NOT_FOUND" in failed.last_error
    assert notifications(session, other) == []


# --- API --------------------------------------------------------------------------------------------

def test_notification_api_shows_delivery_status_without_provider_data(client, session, headers, world, did,
                                                                        provider):
    confirmed_order(client, headers, world)
    request_approval(client, headers, world)
    drain(session)
    listed = client.get("/api/v1/notifications/", headers=headers).json()
    assert {n["notification_type"] for n in listed} == {"ORDER_CONFIRMED", "APPROVAL_REQUIRED"}
    retailer_note = next(n for n in listed if n["audience"] == "RETAILER")
    assert retailer_note["delivery"] == {
        "status": "SENT", "provider": "fake", "attempts": 1, "external_message_id": "wamid.1",
        "provider_status": "accepted", "error_code": None, "sent_at": retailer_note["delivery"]["sent_at"]}
    only_staff = client.get("/api/v1/notifications/", params={"audience": "STAFF", "unread": True},
                            headers=headers).json()
    assert [n["notification_type"] for n in only_staff] == ["APPROVAL_REQUIRED"]


def test_staff_inbox_and_mark_read(client, session, headers, other_headers, world, did, provider):
    request_approval(client, headers, world)
    drain(session)
    staff = auth_headers(session, make_user(session, headers["X-Distributor-ID"], UserRole.STAFF))
    [note] = client.get("/api/v1/notifications/", params={"unread": True}, headers=staff).json()
    read = client.post(f"/api/v1/notifications/{note['id']}/read", headers=staff)
    assert read.status_code == 200 and read.json()["read_at"] is not None
    assert client.get("/api/v1/notifications/", params={"unread": True}, headers=staff).json() == []
    assert client.get(f"/api/v1/notifications/{note['id']}", headers=other_headers).status_code == 404
    assert client.get("/api/v1/notifications/", headers=other_headers).json() == []


def test_reminders_api_lists_scheduled_reminders(client, session, headers, world, did, provider):
    approval = request_approval(client, headers, world)
    confirmed_order(client, headers, world)
    drain(session)
    staff = auth_headers(session, make_user(session, headers["X-Distributor-ID"], UserRole.STAFF))
    reminders = client.get("/api/v1/reminders/", headers=staff).json()
    assert [(r["reminder_type"], r["entity_type"]) for r in reminders] == [
        ("reminder.approval_pending", "approval"), ("reminder.order_processing", "order")]
    assert reminders[0]["entity_id"] == approval["id"]
    only = client.get("/api/v1/reminders/", params={"reminder_type": "reminder.order_processing"}, headers=staff)
    assert len(only.json()) == 1
    assert client.get("/api/v1/reminders/", params={"reminder_type": "notification.send"}, headers=staff).json() == []
    # The owner can cancel a scheduled reminder.
    cancelled = client.post(f"/api/v1/jobs/{reminders[0]['id']}/cancel", headers=headers)
    assert cancelled.json()["status"] == "CANCELLED"
    assert len(client.get("/api/v1/reminders/", headers=staff).json()) == 1


def test_settings_api(client, session, headers):
    staff = auth_headers(session, make_user(session, headers["X-Distributor-ID"], UserRole.STAFF))
    defaults = client.get("/api/v1/notification-settings/", headers=staff).json()
    assert defaults["timezone"] == "Asia/Kolkata" and defaults["quiet_hours_start"] == "21:00:00"
    assert defaults["payment_terms_days"] is None and defaults["default_language"] == "HINGLISH"
    assert client.put("/api/v1/notification-settings/", json={"payment_terms_days": 7},
                      headers=staff).status_code == 403
    assert client.put("/api/v1/notification-settings/", json={"timezone": "Mars/Base"},
                      headers=headers).status_code == 422
    assert client.put("/api/v1/notification-settings/", json={"timezone": None}, headers=headers).status_code == 422
    assert client.put("/api/v1/notification-settings/", json={"unknown": 1}, headers=headers).status_code == 422
    updated = put_settings(client, headers, timezone="Asia/Dubai", approval_reminder_minutes=None)
    assert updated["timezone"] == "Asia/Dubai" and updated["approval_reminder_minutes"] is None
    assert updated["processing_reminder_hours"] == 24


def test_disabled_reminder_is_not_scheduled(client, session, headers, world, did, provider):
    put_settings(client, headers, approval_reminder_minutes=None)
    request_approval(client, headers, world)
    drain(session)
    assert jobs(session, did, notification_jobs.APPROVAL_REMINDER) == []
    assert len(notifications(session, did, T.APPROVAL_REQUIRED)) == 1


# --- templates and delivery receipts ------------------------------------------------------------------

def test_every_template_has_all_languages_with_the_same_placeholders():
    for key, texts in templates.TEMPLATES.items():
        assert set(texts) == set(L), key
        assert len({frozenset(templates.placeholders(t)) for t in texts.values()}) == 1, key
        assert key in templates.TITLES, key
    for notification_type in T:
        assert any(k[0] == notification_type for k in templates.TEMPLATES), notification_type


def test_render_refuses_missing_values_and_formats_rupees():
    with pytest.raises(templates.TemplateError):
        templates.render(T.ORDER_CONFIRMED, L.EN, {"business_name": "A", "order_number": "1"})
    assert templates.format_inr(Decimal("1234567.5")) == "₹12,34,567.50"
    assert templates.format_inr("70") == "₹70.00" and templates.format_inr("999") == "₹999.00"
    assert templates.status_label("DISPATCHED", L.HINGLISH) == "dispatch ho gaya"


def test_provider_status_receipts_annotate_only_sent_deliveries(client, session, headers, other_headers, world,
                                                                did, provider):
    confirmed_order(client, headers, world)
    drain(session)
    updated = notification_service.record_provider_status(session, did, provider="fake",
                                                          external_message_id="wamid.1", provider_status="read")
    assert updated.provider_status == "read" and updated.status == DeliveryStatus.SENT
    assert notification_service.record_provider_status(
        session, UUID(other_headers["X-Distributor-ID"]), provider="fake", external_message_id="wamid.1",
        provider_status="read") is None
    assert notification_service.record_provider_status(session, did, provider="fake",
                                                       external_message_id="nope", provider_status="read") is None
    assert len(provider.sent) == 1


def test_notification_logs_have_ids_not_text_or_phones(client, session, headers, world, did, provider, caplog):
    with caplog.at_level(logging.INFO, logger="vyapaar.ai.trace"):
        confirmed_order(client, headers, world)
        drain(session)
    records = [json.loads(r.getMessage()) for r in caplog.records if r.name == "vyapaar.ai.trace"]
    notes = [r for r in records if r["event"] == "notification"]
    assert notes and notes[0]["notification_type"] == "ORDER_CONFIRMED" and "notification_id" in notes[0]
    assert "confirm ho gaya" not in caplog.text and "9876543210" not in caplog.text


def test_ai_stock_shortage_reaches_staff(client, session, headers, did, provider):
    from src.api.v1.ai import get_message_analyzer
    from src.main import app
    from src.services.ai.analyzer import MessageAnalyzer
    from tests.ai_helpers import build_catalog, say

    app.dependency_overrides[get_message_analyzer] = lambda: MessageAnalyzer(None)
    try:
        world = build_catalog(client, headers)
        cid = world.conversation["id"]
        assert say(client, headers, cid, "20 carton maggi bhejo")["decision"] in ("OUT_OF_STOCK",
                                                                                  "ALTERNATIVE_AVAILABLE")
        say(client, headers, cid, "25 carton maggi bhejo")       # same draft: still one alert
    finally:
        app.dependency_overrides.pop(get_message_analyzer, None)
    drain(session)
    [note] = notifications(session, did, T.STOCK_EXCEPTION)
    assert note.entity_id == cid and note.audience.value == "STAFF"
