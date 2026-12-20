"""
The n8n workflow API (src/services/automation_service.py). n8n is played by
the tests (`n8n` fixture records the webhook calls); WhatsApp and the Kipps
CMS are the fakes of test_sales_conversion.
"""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlmodel import Session, select

from src.core.config import Settings, settings
from src.core.database import atomic, engine
from src.models.ai_analysis import AIMessageAnalysis
from src.models.audit_log import AuditLog
from src.models.background_job import BackgroundJob, JobStatus
from src.models.base import utc_now
from src.models.distributor import Distributor
from src.models.message import Message
from src.models.notification import Notification, NotificationType
from src.models.order import Order
from src.models.outbound_delivery import DeliveryStatus, OutboundDelivery
from src.models.quotation import QuotationFollowUp, SalesQuotation
from src.models.retailer import Retailer
from src.models.user import UserRole
from src.services import automation_service, job_service, outbound_message_service, quotation_jobs, quotation_service
from tests.ai_helpers import API, code
from tests.conftest import auth_headers, make_user
from tests.test_sales_conversion import (  # noqa: F401  (fixtures)
    INQUIRY,
    LATER,
    PHONE,
    W,
    drain,
    events,
    expire,
    kipps,
    no_quiet_hours,
    quotes,
    rows,
    run_jobs,
    run_outbox,
    say,
    sent_quote,
    setup,
    shop,
    wa,
)

KEY = "k" * 40
HOOK_SECRET = "s" * 40
HOOK_URL = "http://n8n.test/webhook/quotation-ready"
A = {"X-Automation-Key": KEY}
BASE = f"{API}/automation/quotations"


def turn_on(monkeypatch, distributor_id) -> None:
    for name, value in (("AUTOMATION_MODE", "n8n"), ("AUTOMATION_DISTRIBUTOR_ID", distributor_id),
                        ("AUTOMATION_SERVICE_KEY", SimpleNamespace(get_secret_value=lambda: KEY)),
                        ("N8N_WEBHOOK_URL", HOOK_URL),
                        ("N8N_WEBHOOK_SECRET", SimpleNamespace(get_secret_value=lambda: HOOK_SECRET))):
        monkeypatch.setattr(settings, name, value)


@pytest.fixture()
def n8n(monkeypatch, shop):  # noqa: F811
    """Workflow mode for the shop's distributor. `.answers`: status codes or errors to give first."""
    turn_on(monkeypatch, shop.did)
    fake = SimpleNamespace(calls=[], answers=[])

    def handle(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == HOOK_URL
        fake.calls.append((dict(request.headers), json.loads(request.content)))
        answer = fake.answers.pop(0) if fake.answers else 200
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer, json={})

    monkeypatch.setattr(automation_service, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handle)))
    return fake


def held(client, session, shop, message=INQUIRY) -> SalesQuotation:  # noqa: F811
    say(client, shop, message)
    return quotes(session, shop)[-1]


def save(client, q):
    return client.post(f"{BASE}/{q.id}/save", headers=A)


def send(client, q):
    return client.post(f"{BASE}/{q.id}/send", headers=A)


def state(client, q) -> dict:
    r = client.get(f"{BASE}/{q.id}", headers=A)
    assert r.status_code == 200, r.text
    return r.json()


def follow_up(client, q) -> dict:
    r = client.post(f"{BASE}/{q.id}/follow-up", headers=A)
    assert r.status_code == 200, r.text
    return r.json()


def make_due(session, shop) -> None:  # noqa: F811
    row, = rows(session, QuotationFollowUp, distributor_id=shop.did)
    row.due_at = utc_now() - timedelta(seconds=1)
    session.add(row)
    session.commit()


def jobs(session, shop, kind) -> list[BackgroundJob]:  # noqa: F811
    return rows(session, BackgroundJob, distributor_id=shop.did, job_type=kind)


# --- the whole workflow ---------------------------------------------------------------------

def test_save_action_follow_up_order(client, session, headers, shop, wa, kipps, n8n):  # noqa: F811
    no_quiet_hours(client, headers)
    q = held(client, session, shop)
    drain(session)
    assert wa.sent == [] and kipps.requests == []  # everything waits for n8n
    (sent_headers, body), = n8n.calls
    assert sent_headers["x-vyapaarsaathi-key"] == HOOK_SECRET
    assert set(body) == {"event_id", "event_type", "quotation_id", "occurred_at"}
    assert (body["event_type"], body["quotation_id"]) == ("sales.quotation.ready", str(q.id))

    # SAVE
    r = save(client, q)
    assert r.status_code == 200, r.text
    assert r.json() == {"result": "SAVED", "reason": None, "provider": "kipps", "contact_created": True,
                        "inquiry": {"intent": "PRICE_ENQUIRY", "item_count": 2}}
    assert kipps.only["custom_fields"]["vs_quotation_number"] == q.quotation_number

    # ACTION
    sent = send(client, q).json()
    assert (sent["result"], sent["quotation"]["total_amount"]) == ("QUEUED", "3550.00")
    assert [(i["product"], i["subtotal"]) for i in sent["quotation"]["items"]] == [
        ("Coca-Cola 250ml", "2300.00"), ("Thums Up 250ml", "1250.00")]
    assert (state(client, q)["next"], state(client, q)["reason"]) == ("WAIT", "DELIVERY_PENDING")
    drain(session)
    message, = wa.sent
    assert message == session.exec(select(AIMessageAnalysis.suggested_reply).where(
        AIMessageAnalysis.distributor_id == shop.did)).one()

    # FOLLOW-UP
    waiting = state(client, q)
    due = rows(session, QuotationFollowUp, distributor_id=shop.did)[0].due_at
    assert (waiting["next"], waiting["reason"], waiting["quotation_status"]) == ("WAIT", "FOLLOW_UP_NOT_DUE", "SENT")
    assert datetime.fromisoformat(waiting["check_again_at"]) == due
    early = follow_up(client, q)
    assert (early["result"], early["reason"]) == ("DEFERRED", "FOLLOW_UP_NOT_DUE")
    make_due(session, shop)
    assert state(client, q)["next"] == "FOLLOW_UP"
    assert follow_up(client, q) == {"result": "QUEUED", "reason": None, "check_again_at": None}
    drain(session)
    assert len(wa.sent) == 2 and q.quotation_number in wa.sent[1]
    assert state(client, q)["next"] == "DONE"

    say(client, shop, "haan bhej do")
    drain(session)
    assert quotes(session, shop)[0].status.value == "CONVERTED"
    assert len(rows(session, Order, distributor_id=shop.did)) == 1
    assert "order_converted" in kipps.tags()

    # Every fallback comes due afterwards and finds nothing to do.
    before = len(wa.sent)
    drain(session, now=utc_now() + LATER)
    assert len(wa.sent) == before


def test_backend_mode_is_unchanged(client, session, shop, wa):  # noqa: F811
    say(client, shop, INQUIRY)
    drain(session)
    assert len(wa.sent) == 1 and quotes(session, shop)[0].status.value == "SENT"
    assert events(session, shop, "sales.quotation.ready") == []
    follow, = rows(session, QuotationFollowUp, distributor_id=shop.did)
    assert session.get(BackgroundJob, follow.job_id).run_at == follow.due_at


def test_other_distributors_stay_in_backend_mode(client, session, shop, wa, n8n, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "AUTOMATION_DISTRIBUTOR_ID", uuid4())
    say(client, shop, INQUIRY)
    drain(session)
    assert len(wa.sent) == 1 and n8n.calls == []


# --- what starts the workflow ----------------------------------------------------------------

def test_clarified_inquiry_starts_the_workflow(client, session, shop, wa, n8n):  # noqa: F811
    say(client, shop, "3 peti Sprite ka rate batao")
    drain(session)
    assert n8n.calls == [] and len(wa.sent) == 1  # the question goes out as before
    q = held(client, session, shop, "2L wala")
    drain(session)
    assert [c[1]["quotation_id"] for c in n8n.calls] == [str(q.id)] and len(wa.sent) == 1


def test_clarifying_inquiry_is_saved_in_the_cms_at_once(client, session, shop, wa, kipps, n8n):  # noqa: F811
    say(client, shop, "3 peti Sprite ka rate batao")
    drain(session)
    assert kipps.only["custom_fields"]["vs_last_inquiry"]


def test_staff_quotation_is_not_automated(client, session, headers, shop, wa, n8n):  # noqa: F811
    quote = sent_quote(client, headers, shop)
    drain(session)
    assert n8n.calls == []
    r = client.post(f"{BASE}/{quote['id']}/send", headers=A)
    assert (r.status_code, code(r)) == (409, "QUOTATION_NOT_IN_WORKFLOW")
    follow, = rows(session, QuotationFollowUp, distributor_id=shop.did)
    assert session.get(BackgroundJob, follow.job_id).run_at == follow.due_at  # the job sends it, on time


def test_negotiation_goes_to_staff_not_n8n(client, session, shop, wa, n8n):  # noqa: F811
    say(client, shop, "bahut mehnga hai, rate kam karo")
    drain(session)
    assert n8n.calls == []


@pytest.mark.parametrize("answer", [404, 500, httpx.ConnectError("down")])
def test_start_is_retried(client, session, shop, wa, n8n, answer):  # noqa: F811
    n8n.answers = [answer]
    held(client, session, shop)
    drain(session)
    job, = jobs(session, shop, automation_service.START)
    assert job.status == JobStatus.PENDING and job.last_error.split(":")[0].startswith(("RetryableJobError", "N8N"))
    assert HOOK_SECRET not in job.last_error
    run_jobs(session, now=job.run_at, types=[automation_service.START])
    assert len(n8n.calls) == 2
    assert jobs(session, shop, automation_service.START)[0].status == JobStatus.SUCCEEDED


def test_rejected_secret_is_not_retried(client, session, shop, wa, n8n):  # noqa: F811
    n8n.answers = [403]
    held(client, session, shop)
    drain(session)
    assert jobs(session, shop, automation_service.START)[0].status == JobStatus.FAILED


# --- n8n is down ------------------------------------------------------------------------------

def test_workers_do_everything_when_n8n_never_calls(client, session, headers, shop, wa, kipps, n8n):  # noqa: F811
    no_quiet_hours(client, headers)
    n8n.answers = [httpx.ConnectError("down")] * 50
    held(client, session, shop)
    drain(session)
    assert wa.sent == []
    drain(session, now=utc_now() + timedelta(seconds=settings.AUTOMATION_SEND_FALLBACK_SECONDS + 1))
    assert len(wa.sent) == 1 and quotes(session, shop)[0].status.value == "SENT"
    assert kipps.only["custom_fields"]["vs_quotation_status"] == "SENT"

    follow, = rows(session, QuotationFollowUp, distributor_id=shop.did)
    late = timedelta(minutes=settings.AUTOMATION_FOLLOWUP_FALLBACK_MINUTES)
    assert session.get(BackgroundJob, follow.job_id).run_at == follow.due_at + late
    drain(session, now=follow.due_at + timedelta(seconds=1))
    assert len(wa.sent) == 1
    drain(session, now=follow.due_at + late + timedelta(seconds=1))
    assert len(wa.sent) == 2


def test_fallback_still_sends_after_the_mode_is_switched_off(client, session, shop, wa, n8n, monkeypatch):  # noqa: F811
    held(client, session, shop)
    monkeypatch.setattr(settings, "AUTOMATION_MODE", "backend")
    drain(session, now=utc_now() + timedelta(seconds=settings.AUTOMATION_SEND_FALLBACK_SECONDS + 1))
    assert len(wa.sent) == 1 and n8n.calls == []


def test_cms_fallback_is_skipped_once_n8n_saved(client, session, shop, wa, kipps, n8n):  # noqa: F811
    q = held(client, session, shop)
    run_outbox(session)
    save(client, q)
    before = len(kipps.requests)
    run_jobs(session, now=utc_now() + timedelta(minutes=3), types=[quotation_jobs.CRM_SYNC])
    assert len(kipps.requests) == before
    assert {j.status for j in jobs(session, shop, quotation_jobs.CRM_SYNC)} == {JobStatus.SUCCEEDED}


# --- SAVE -------------------------------------------------------------------------------------

def test_save_failure_is_502_and_can_be_repeated(client, session, shop, wa, kipps, n8n):  # noqa: F811
    q = held(client, session, shop)
    kipps.fail = [500]
    r = save(client, q)
    assert (r.status_code, code(r)) == (502, "KIPPS_SERVER_ERROR")
    assert "internal kipps text" not in r.text
    assert send(client, q).json()["result"] == "QUEUED"  # the workflow goes on without it
    assert save(client, q).json()["result"] == "SAVED"
    assert save(client, q).json()["contact_created"] is False
    assert len(kipps.contacts) == 1


def test_save_without_a_cms(client, session, shop, wa, n8n):  # noqa: F811
    r = save(client, held(client, session, shop)).json()
    assert (r["result"], r["reason"]) == ("SKIPPED", "CRM_NOT_CONFIGURED")


# --- ACTION -----------------------------------------------------------------------------------

def test_send_is_idempotent(client, session, shop, wa, n8n):  # noqa: F811
    q = held(client, session, shop)
    assert [send(client, q).json()["result"] for _ in range(3)] == ["QUEUED", "ALREADY_QUEUED", "ALREADY_QUEUED"]
    drain(session, now=utc_now() + timedelta(minutes=5))
    assert send(client, q).json()["result"] == "ALREADY_QUEUED"
    assert len(wa.sent) == 1 and len(rows(session, OutboundDelivery, distributor_id=shop.did)) == 1
    audits = rows(session, AuditLog, distributor_id=shop.did, action="quotation.send_requested")
    assert len(audits) == 1 and audits[0].new_values["via"] == "automation"


def test_changed_order_supersedes_the_held_quotation(client, session, shop, wa, n8n):  # noqa: F811
    first = held(client, session, shop)
    second = held(client, session, shop, "Coca-Cola 20 peti kar do")
    assert second.id != first.id
    r = send(client, first).json()
    assert (r["result"], r["reason"], r["check_again_at"]) == ("SKIPPED", "SUPERSEDED", None)
    assert send(client, second).json()["result"] == "QUEUED"
    drain(session)
    assert len(wa.sent) == 1 and second.quotation_number in wa.sent[0]
    assert {c[1]["quotation_id"] for c in n8n.calls} == {str(second.id)}


def test_expired_and_rejected_quotations_are_not_sent(client, session, shop, wa, n8n):  # noqa: F811
    q = held(client, session, shop)
    expire(session, q.id)
    r = send(client, q).json()
    assert (r["result"], r["reason"]) == ("SKIPPED", "EXPIRED")
    assert state(client, q)["reason"] == "QUOTATION_EXPIRED"


def test_rejected_before_sending(client, session, shop, wa, n8n):  # noqa: F811
    q = held(client, session, shop)
    say(client, shop, "nahi chahiye")
    assert quotes(session, shop)[0].status.value == "REJECTED"
    assert send(client, q).json()["reason"] == "ALREADY_ANSWERED"
    assert state(client, q)["reason"] == "QUOTATION_REJECTED"


def test_held_quotation_is_not_sent_into_a_staff_conversation(client, session, shop, wa, n8n):  # noqa: F811
    q = held(client, session, shop)
    say(client, shop, "bahut mehnga hai, rate kam karo")
    r = send(client, q).json()
    assert (r["result"], r["reason"]) == ("SKIPPED", "WITH_STAFF")
    drain(session, now=utc_now() + timedelta(minutes=5))
    assert not any(q.quotation_number in m and "Total" in m for m in wa.sent)
    assert len(rows(session, Notification, distributor_id=shop.did,
                    notification_type=NotificationType.QUOTATION_NEEDS_ATTENTION)) >= 1


def test_yes_before_the_quotation_was_sent_accepts_nothing(client, session, shop, wa, n8n):  # noqa: F811
    """The retailer cannot agree to prices they have not seen."""
    q = held(client, session, shop)
    say(client, shop, "haan bhej do")
    assert quotes(session, shop)[0].status.value == "DRAFT"
    assert send(client, q).json()["result"] == "ALREADY_QUEUED"
    drain(session, now=utc_now() + timedelta(minutes=5))
    assert len(wa.sent) == 1 and "₹3,550" in wa.sent[0] and rows(session, Order, distributor_id=shop.did) == []
    say(client, shop, "haan")
    drain(session)
    assert len(rows(session, Order, distributor_id=shop.did)) == 1


def test_failed_delivery_stops_the_workflow(client, session, shop, wa, n8n):  # noqa: F811
    from src.integrations.messaging import ProviderError
    q = held(client, session, shop)
    wa.errors = [ProviderError("REJECTED", "no", retryable=False)]
    send(client, q)
    drain(session)
    assert (state(client, q)["next"], state(client, q)["reason"]) == ("DONE", "DELIVERY_FAILED")
    assert send(client, q).json()["result"] == "ALREADY_QUEUED"
    assert len(rows(session, OutboundDelivery, distributor_id=shop.did)) == 1


# --- FOLLOW-UP --------------------------------------------------------------------------------

def sent_and_due(client, session, headers, shop, **prefs) -> SalesQuotation:  # noqa: F811
    no_quiet_hours(client, headers, **prefs)
    q = held(client, session, shop)
    send(client, q)
    drain(session)
    if rows(session, QuotationFollowUp, distributor_id=shop.did):
        make_due(session, shop)
    return q


def test_follow_up_is_sent_once(client, session, headers, shop, wa, n8n):  # noqa: F811
    q = sent_and_due(client, session, headers, shop)
    assert [follow_up(client, q)["result"] for _ in range(2)] == ["QUEUED", "ALREADY_QUEUED"]
    drain(session, now=utc_now() + LATER)
    assert follow_up(client, q)["result"] == "ALREADY_QUEUED"
    assert len(wa.sent) == 2


def test_follow_up_after_the_fallback_ran(client, session, headers, shop, wa, n8n):  # noqa: F811
    q = sent_and_due(client, session, headers, shop)
    drain(session, now=utc_now() + LATER)
    assert follow_up(client, q)["result"] == "ALREADY_QUEUED" and len(wa.sent) == 2


@pytest.mark.parametrize("why,reason", [("opt_out", "RETAILER_OPTED_OUT"), ("off", "FOLLOWUP_DISABLED"),
                                        ("staff", "CONVERSATION_NEEDS_HUMAN"), ("answered", "QUOTATION_ACCEPTED"),
                                        ("expired", "QUOTATION_EXPIRED")])
def test_follow_up_is_skipped(client, session, headers, shop, wa, n8n, why, reason):  # noqa: F811
    q = sent_and_due(client, session, headers, shop)
    if why == "opt_out":
        retailer = session.get(Retailer, UUID(shop.retailer["id"]))
        retailer.notifications_opt_out = True
        session.add(retailer)
        session.commit()
    elif why == "off":
        no_quiet_hours(client, headers, quotation_followup_enabled=False)
    elif why == "expired":
        expire(session, q.id)
    else:
        say(client, shop, "haan" if why == "answered" else "bahut mehnga hai, rate kam karo")
    r = follow_up(client, q)
    assert (r["result"], r["reason"]) == ("SKIPPED", reason)
    drain(session, now=utc_now() + LATER)
    assert rows(session, QuotationFollowUp, distributor_id=shop.did)[0].outbound_delivery_id is None
    assert state(client, q)["next"] == "DONE"


def test_follow_up_waits_for_quiet_hours(client, session, headers, shop, wa, n8n):  # noqa: F811
    q = sent_and_due(client, session, headers, shop)
    client.put(f"{API}/notification-settings", json={"quiet_hours_start": "00:01", "quiet_hours_end": "00:00"},
               headers=headers)
    r = follow_up(client, q)
    assert (r["result"], r["reason"]) == ("DEFERRED", "QUIET_HOURS")
    assert datetime.fromisoformat(r["check_again_at"]) > utc_now()
    assert rows(session, QuotationFollowUp, distributor_id=shop.did)[0].status.value == "SCHEDULED"
    no_quiet_hours(client, headers)
    assert follow_up(client, q)["result"] == "QUEUED"


def test_no_follow_up_when_turned_off(client, session, headers, shop, wa, n8n):  # noqa: F811
    q = sent_and_due(client, session, headers, shop, quotation_followup_enabled=False)
    assert state(client, q)["reason"] == "FOLLOW_UP_NOT_SCHEDULED"  # it may still be on its way
    quotation = session.get(SalesQuotation, q.id)
    quotation.sent_at = utc_now() - timedelta(minutes=2)
    session.add(quotation)
    session.commit()
    assert (state(client, q)["next"], state(client, q)["reason"]) == ("DONE", "NO_FOLLOW_UP")
    assert follow_up(client, q)["reason"] == "NO_FOLLOW_UP"


# --- access -----------------------------------------------------------------------------------

STEPS = (("POST", "/save"), ("POST", "/send"), ("GET", ""), ("POST", "/follow-up"))


def test_only_the_service_key_opens_the_workflow_api(client, session, headers, shop, wa, n8n, monkeypatch):  # noqa: F811
    q = held(client, session, shop)
    for bad in ({}, {"X-Automation-Key": ""}, {"X-Automation-Key": KEY + "x"}, headers):
        for method, path in STEPS:
            assert client.request(method, f"{BASE}/{q.id}{path}", headers=bad).status_code == 401
    monkeypatch.setattr(settings, "AUTOMATION_MODE", "backend")
    for method, path in STEPS:
        assert client.request(method, f"{BASE}/{q.id}{path}", headers=A).status_code == 401


def test_the_key_opens_nothing_else(client, shop, n8n):  # noqa: F811
    for path in ("/quotations/", "/retailers/", "/orders/", "/approvals/", "/auth/me"):
        for h in (A, {"Authorization": f"Bearer {KEY}"}):
            assert client.get(f"{API}{path}", headers=h).status_code == 401, path


def test_inactive_distributor_is_refused(client, session, shop, wa, n8n):  # noqa: F811
    q = held(client, session, shop)
    distributor = session.get(Distributor, shop.did)
    distributor.is_active = False
    session.add(distributor)
    session.commit()
    assert send(client, q).status_code == 401


def test_another_distributors_quotation_is_not_found(client, session, shop, wa, n8n, other_headers, monkeypatch):  # noqa: F811
    q = held(client, session, shop)
    monkeypatch.setattr(settings, "AUTOMATION_DISTRIBUTOR_ID", UUID(other_headers["X-Distributor-ID"]))
    for method, path in STEPS:
        r = client.request(method, f"{BASE}/{q.id}{path}", headers=A)
        assert (r.status_code, code(r)) == (404, "QUOTATION_NOT_FOUND")


def test_no_personal_data_or_keys_leave(client, session, headers, shop, wa, kipps, n8n, caplog):  # noqa: F811
    caplog.set_level("DEBUG")
    q = sent_and_due(client, session, headers, shop)
    texts = [save(client, q).text, send(client, q).text, json.dumps(state(client, q)), json.dumps(follow_up(client, q)),
             json.dumps([c[1] for c in n8n.calls])]
    for secret in (PHONE[3:], "Gupta", KEY, HOOK_SECRET):
        assert not any(secret in t for t in texts), secret
    assert KEY not in caplog.text and HOOK_SECRET not in caplog.text


def test_settings_are_checked_at_start():
    good = dict(AUTOMATION_MODE="n8n", AUTOMATION_DISTRIBUTOR_ID=str(uuid4()), AUTOMATION_SERVICE_KEY=KEY,
                N8N_WEBHOOK_URL=HOOK_URL, N8N_WEBHOOK_SECRET=HOOK_SECRET)
    assert Settings(_env_file=None, **good).AUTOMATION_MODE == "n8n"
    assert Settings(_env_file=None, **{**good, "AUTOMATION_DISTRIBUTOR_ID": ""}).workflow_runs_for(uuid4())
    for name, bad in (("AUTOMATION_SERVICE_KEY", "short"),
                      ("N8N_WEBHOOK_URL", ""), ("N8N_WEBHOOK_URL", "n8n:5678"), ("N8N_WEBHOOK_SECRET", "")):
        with pytest.raises(ValidationError, match=name):
            Settings(_env_file=None, **{**good, name: bad})


# --- real concurrency (committed data, one connection per call) --------------------------------

def together(*calls) -> list:
    barrier = Barrier(len(calls))

    def run(call):
        barrier.wait()
        with Session(engine) as own:
            return call(own)

    with ThreadPoolExecutor(len(calls)) as pool:
        return list(pool.map(run, calls))


@pytest.fixture()
def committed(monkeypatch):
    """`shop` with committed data, removed afterwards."""
    from fastapi.testclient import TestClient
    from src.main import app

    with Session(engine) as session:
        distributor = Distributor(name="Concurrency", business_name="Concurrency", phone=f"+92{uuid4().int % 10**10:010d}")
        session.add(distributor)
        session.commit()
        did = distributor.id
        headers = auth_headers(session, make_user(session, str(did), UserRole.OWNER))
    try:
        with TestClient(app) as client, Session(engine) as session:
            yield SimpleNamespace(client=client, session=session, headers=headers, did=did,
                                  shop=shop.__wrapped__(client, headers))
    finally:
        with Session(engine) as session:
            session.execute(text("SET LOCAL session_replication_role = replica"))
            p = {"d": did}
            session.execute(text("DELETE FROM order_items WHERE order_id IN (SELECT id FROM orders WHERE distributor_id = :d)"), p)
            session.execute(text("DELETE FROM sales_quotation_items WHERE quotation_id IN "
                                 "(SELECT id FROM sales_quotations WHERE distributor_id = :d)"), p)
            for table in session.execute(text("SELECT table_name FROM information_schema.columns "
                                              "WHERE column_name = 'distributor_id' AND table_schema = 'public'")).scalars().all():
                session.execute(text(f'DELETE FROM "{table}" WHERE distributor_id = :d'), p)
            session.execute(text("DELETE FROM distributors WHERE id = :d"), p)
            session.commit()


def test_parallel_calls_and_fallbacks_send_once(committed, wa, monkeypatch):  # noqa: F811
    c = committed
    turn_on(monkeypatch, c.did)
    no_quiet_hours(c.client, c.headers)
    q = held(c.client, c.session, c.shop)
    qid = q.id
    message_id = UUID(jobs(c.session, c.shop, automation_service.SEND_FALLBACK)[0].payload["message_id"])
    c.session.rollback()

    def fallback(own):
        with atomic(own):
            return automation_service._send_in_tx(own, c.did, qid, message_id)

    n8n_call = lambda own: automation_service.send_quotation(own, c.did, qid)  # noqa: E731
    results = [s.result for s in together(n8n_call, n8n_call, n8n_call, fallback)]
    assert sorted(results) == ["ALREADY_QUEUED"] * 3 + ["QUEUED"]
    assert len(rows(c.session, OutboundDelivery, distributor_id=c.did)) == 1

    for d in rows(c.session, OutboundDelivery, distributor_id=c.did):  # deliver without the shared outbox queue
        assert outbound_message_service.deliver(c.session, d.id) == DeliveryStatus.SENT
    quotation = quotation_service.get_quotation(c.session, c.did, qid, lock=True)
    quotation_service.mark_sent_in_tx(c.session, quotation)
    follow = quotation_jobs.schedule_follow_up(c.session, quotation)
    follow.due_at = utc_now() - timedelta(seconds=1)
    c.session.add(follow)
    c.session.commit()
    job_id = follow.job_id
    c.session.rollback()

    def follow_fallback(own):
        job = own.get(BackgroundJob, job_id)
        ctx = job_service._context(job)
        own.rollback()
        outcome = quotation_jobs.QuotationFollowUpJob().handle(own, ctx)
        own.commit()
        return outcome

    ask = lambda own: automation_service.send_follow_up(own, c.did, qid)  # noqa: E731
    together(ask, ask, ask, follow_fallback)
    assert len(rows(c.session, OutboundDelivery, distributor_id=c.did)) == 2
    assert len(wa.sent) == 1  # the reminder is queued once; nothing else was delivered


def test_quotations_for_several_retailers_at_once_do_not_deadlock(committed, wa):  # noqa: F811
    """Numbering locks the distributor, whose row every insert of the other transactions references."""
    c = committed
    phones = [PHONE] + [f"+91982222333{n}" for n in range(3)]
    for phone in phones[1:]:
        r = c.client.post(f"{API}/retailers/", json={"name": phone, "phone": phone, "credit_limit": "100000"},
                          headers=c.headers)
        assert r.status_code == 201, r.text
    for _ in range(3):
        together(*[lambda own, p=phone: say(c.client, c.shop, INQUIRY, phone=p) for phone in phones])
    numbers = [q.quotation_number for q in quotes(c.session, c.shop)]
    assert len({q.retailer_id for q in quotes(c.session, c.shop)}) == 4
    assert len(numbers) == len(set(numbers))
    assert {m.processing_status.value for m in rows(c.session, Message, distributor_id=c.did)} == {"PROCESSED"}
