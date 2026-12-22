"""
WhatsApp messaging end to end, with no network: signed webhook -> stored
message -> AI engine -> reply queued -> outbox worker -> mocked provider.

Also: retailer identity, tenant isolation, idempotency of inbound and
outbound, provider failures and retries, human handoff, voice notes, the
Kipps.AI client (httpx.MockTransport) and webhook rate limiting.
"""

import json
import time
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlmodel import select

from src.api.v1.ai import get_message_analyzer
from src.core.config import Settings, settings
from src.events.registry import default_registry
from src.integrations.kipps.adapter import KippsMessagingProvider
from src.integrations.kipps.client import KippsClient
from src.integrations.kipps.schemas import ExternalWhatsAppSendTemplateRequest
from src.integrations.messaging import (
    NoMessagingProvider,
    ProviderError,
    SendResult,
    TranscriptionUnavailable,
    UnsupportedByProvider,
)
from src.integrations.phone import InvalidPhoneNumber, mask_phone, normalize_phone, stored_forms
from src.main import app
from src.models.base import utc_now
from src.models.domain_event import DomainEvent
from src.models.message import Message
from src.models.order_draft import OrderDraft
from src.models.outbound_delivery import OutboundDelivery
from src.models.outbox_event import OutboxEvent, OutboxStatus
from src.models.webhook_event import WebhookEvent
from src.services import inbound_service, outbound_message_service, outbox_service
from src.services.ai.analyzer import MessageAnalyzer
from src.webhooks.providers.generic import sign
from src.webhooks.rate_limit import SlidingWindowLimiter, limiter
from tests.ai_helpers import AI, CONV, build_catalog

SECRET = "test-webhook-secret"
PHONE = "9811111111"  # build_catalog's retailer, stored without +91
WORKER = "test-worker"


class FakeProvider:
    name = "fake"
    supports_text = True
    supports_delivery_status = False

    def __init__(self, errors: list[Exception] | None = None) -> None:
        self.sent: list[dict] = []
        self.errors = list(errors or [])

    def send_text(self, *, to_phone, text, idempotency_key):
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append({"to": to_phone, "text": text, "key": idempotency_key})
        return SendResult(external_message_id=f"wamid.out.{len(self.sent)}", provider_status="accepted")

    def send_template(self, **kwargs):
        raise UnsupportedByProvider("not used")


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(settings, "GENERIC_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(settings, "INBOUND_AUTO_PROCESS", True)
    app.dependency_overrides[get_message_analyzer] = lambda: MessageAnalyzer(None)
    limiter.reset()
    yield
    app.dependency_overrides.pop(get_message_analyzer, None)


@pytest.fixture()
def provider(monkeypatch) -> FakeProvider:
    fake = FakeProvider()
    monkeypatch.setattr(outbound_message_service, "get_messaging_provider", lambda: fake)
    return fake


@pytest.fixture()
def world(client, headers):
    return build_catalog(client, headers)


@pytest.fixture()
def did(headers) -> str:
    return headers["X-Distributor-ID"]


_ids = iter(range(1, 10_000))


def deliver_webhook(client, distributor_id, text=None, *, phone="+91" + PHONE, event_id=None, message_id=None,
                    message_type="TEXT", **extra):
    n = next(_ids)
    message = {"external_message_id": message_id or f"wamid-{n}", "from_phone": phone,
               "message_type": message_type, **extra}
    if text is not None:
        message["content"] = text
    body = json.dumps({"event_id": event_id or f"evt-{n}", "event_type": "message.received",
                       "message": message}).encode()
    ts = str(int(time.time()))
    return client.post(f"/api/v1/webhooks/generic/{distributor_id}", content=body, headers={
        "Content-Type": "application/json", "X-Webhook-Timestamp": ts,
        "X-Webhook-Signature": sign(SECRET, ts, body)})


def run_outbox(session) -> list:
    claimed = outbox_service.claim_batch(session, WORKER, limit=100, now=utc_now() + timedelta(days=1),
                                         event_types=[outbound_message_service.QUEUED_EVENT])
    return [outbox_service.process_claimed(session, e, WORKER, registry=default_registry) for e in claimed]


def deliveries(session, distributor_id) -> list[OutboundDelivery]:
    session.expire_all()
    return list(session.exec(select(OutboundDelivery).where(OutboundDelivery.distributor_id == UUID(distributor_id))
                             .order_by(OutboundDelivery.created_at)).all())


def messages(client, headers, cid) -> list[dict]:
    return client.get(f"{CONV}{cid}/messages", headers=headers).json()


def drafts(session, cid) -> list[OrderDraft]:
    session.expire_all()
    return list(session.exec(select(OrderDraft).where(OrderDraft.conversation_id == UUID(cid))).all())


def conversation_of(client, headers) -> dict:
    [conv] = client.get(CONV, headers=headers).json()
    return conv


# --- inbound -> AI -> reply -> provider -------------------------------------------------

def test_inbound_order_is_processed_and_reply_sent(client, session, headers, did, world, provider):
    r = deliver_webhook(client, did, "5 packet tata salt bhejo")
    assert r.status_code == 202
    cid = world.conversation["id"]
    msgs = messages(client, headers, cid)
    assert [m["direction"] for m in msgs] == ["INBOUND", "OUTBOUND"]
    inbound, reply = msgs
    assert inbound["processing_status"] == "PROCESSED" and reply["sender_type"] == "AI_AGENT"
    assert "Tata Salt 1kg" in reply["content"] and "₹140" in reply["content"]

    [draft] = drafts(session, cid)
    assert draft.decision == "READY_FOR_CONFIRMATION"

    [delivery] = deliveries(session, did)
    assert delivery.status == "PENDING" and delivery.kind == "ORDER_SUMMARY"
    assert run_outbox(session) == [OutboxStatus.PUBLISHED]
    [delivery] = deliveries(session, did)
    assert delivery.status == "SENT" and delivery.external_message_id == "wamid.out.1" and delivery.sent_at
    assert provider.sent == [{"to": "+919811111111", "text": reply["content"], "key": str(delivery.id)}]


def test_clarification_reply(client, session, headers, did, world, provider):
    deliver_webhook(client, did, "10 parle g bhejo")
    reply = messages(client, headers, world.conversation["id"])[-1]
    assert "kaunsa" in reply["content"].lower()
    assert deliveries(session, did)[0].kind == "CLARIFICATION"


def test_stock_and_price_enquiries_are_answered(client, session, headers, did, world, provider):
    deliver_webhook(client, did, "tata salt ka rate kya hai?")
    deliver_webhook(client, did, "Parle-G family pack stock mein hai?")
    replies = [m["content"] for m in messages(client, headers, world.conversation["id"]) if m["direction"] == "OUTBOUND"]
    assert replies[0].startswith("Tata Salt 1kg: ₹28 per packet.")
    assert replies[1].startswith("Parle-G Family Pack: abhi stock mein nahi hai.")
    assert [d.kind for d in deliveries(session, did)] == ["PRICING", "STOCK"]


def test_retailer_confirmation_does_not_place_an_order(client, session, headers, did, world, provider):
    deliver_webhook(client, did, "2 carton maggi bhejo")
    deliver_webhook(client, did, "haan confirm")
    assert client.get("/api/v1/orders/", headers=headers).json() == []      # staff confirm it
    [draft] = drafts(session, world.conversation["id"])
    assert draft.retailer_confirmed_version == draft.version
    assert [d.kind for d in deliveries(session, did)] == ["ORDER_SUMMARY", "ORDER_CONFIRMATION"]
    r = client.post(f"{AI}/order-drafts/{draft.id}/confirm", json={"expected_version": draft.version},
                    headers=headers)
    assert r.status_code == 200, r.text
    assert len(client.get("/api/v1/orders/", headers=headers).json()) == 1


def test_confirmation_text_without_a_draft_places_nothing(client, session, headers, did, world, provider):
    deliver_webhook(client, did, "haan confirm kar do")
    assert client.get("/api/v1/orders/", headers=headers).json() == []
    assert drafts(session, world.conversation["id"]) == []


# --- idempotency ---------------------------------------------------------------------------

def test_duplicate_inbound_is_processed_and_answered_once(client, session, headers, did, world, provider):
    first = deliver_webhook(client, did, "5 packet tata salt", event_id="evt-dup", message_id="wamid-dup")
    again = deliver_webhook(client, did, "5 packet tata salt", event_id="evt-dup", message_id="wamid-dup")
    other_event = deliver_webhook(client, did, "5 packet tata salt", event_id="evt-dup-2", message_id="wamid-dup")
    assert (first.status_code, again.status_code, other_event.status_code) == (202, 200, 202)
    assert len(messages(client, headers, world.conversation["id"])) == 2   # one inbound, one reply
    assert len(deliveries(session, did)) == 1
    run_outbox(session)
    run_outbox(session)
    assert len(provider.sent) == 1


def test_queueing_the_same_reply_twice_is_a_no_op(client, session, did, world, provider):
    deliver_webhook(client, did, "5 packet tata salt")
    [delivery] = deliveries(session, did)
    message_id = session.get(Message, delivery.message_id).id
    inbound = session.exec(select(Message).where(Message.conversation_id == delivery.conversation_id,
                                                 Message.direction == "INBOUND")).one()
    # The worker sweep re-running a processed message replays it; no second reply.
    inbound_service.process_inbound(session, UUID(did), inbound.id)
    again = outbound_message_service.find_by_key(session, UUID(did), f"ai-reply:{inbound.id}")
    assert again.id == delivery.id and again.message_id == message_id
    assert len(deliveries(session, did)) == 1


def test_sent_delivery_is_never_sent_again(client, session, did, world, provider):
    deliver_webhook(client, did, "5 packet tata salt")
    run_outbox(session)
    [delivery] = deliveries(session, did)
    assert outbound_message_service.deliver(session, delivery.id, provider=provider) == "SENT"
    session.commit()
    assert len(provider.sent) == 1


# --- provider failures -----------------------------------------------------------------------

def test_retryable_failure_is_retried_with_backoff(client, session, did, world, provider):
    provider.errors = [ProviderError("KIPPS_SERVER_ERROR", "Kipps.AI returned 503", retryable=True, status_code=503)]
    deliver_webhook(client, did, "5 packet tata salt")
    assert run_outbox(session) == [OutboxStatus.PENDING]          # rescheduled
    event = session.exec(select(OutboxEvent).where(
        OutboxEvent.event_type == outbound_message_service.QUEUED_EVENT)).one()
    assert event.available_at > utc_now() and "KIPPS_SERVER_ERROR" in event.last_error
    assert deliveries(session, did)[0].status == "PENDING"
    assert run_outbox(session) == [OutboxStatus.PUBLISHED]
    assert deliveries(session, did)[0].status == "SENT" and len(provider.sent) == 1


def test_non_retryable_failure_fails_once(client, session, did, world, provider):
    provider.errors = [ProviderError("KIPPS_AUTH_FAILED", "Kipps.AI rejected the API key", retryable=False,
                                     status_code=401)]
    deliver_webhook(client, did, "5 packet tata salt")
    assert run_outbox(session) == [OutboxStatus.PUBLISHED]        # handled: no retry
    [delivery] = deliveries(session, did)
    assert delivery.status == "FAILED" and delivery.last_error.startswith("KIPPS_AUTH_FAILED")
    assert provider.sent == []


def test_retries_end_in_failed(client, session, did, world, provider, monkeypatch):
    monkeypatch.setattr(settings, "OUTBOX_MAX_ATTEMPTS", 2)
    provider.errors = [ProviderError("KIPPS_TIMEOUT", "timeout", retryable=True)] * 2
    deliver_webhook(client, did, "5 packet tata salt")
    run_outbox(session)
    run_outbox(session)
    [delivery] = deliveries(session, did)
    assert delivery.status == "FAILED" and delivery.last_error.startswith("RETRIES_EXHAUSTED: KIPPS_TIMEOUT")


def test_no_provider_keeps_the_reply_for_staff(client, session, headers, did, world, monkeypatch):
    monkeypatch.setattr(outbound_message_service, "get_messaging_provider", lambda: NoMessagingProvider())
    deliver_webhook(client, did, "5 packet tata salt")
    run_outbox(session)
    [delivery] = deliveries(session, did)
    assert delivery.status == "NOT_SENT" and delivery.provider == "none"
    assert messages(client, headers, world.conversation["id"])[-1]["direction"] == "OUTBOUND"  # still stored


def test_kipps_cannot_send_free_text(client, session, did, world, monkeypatch):
    kipps = KippsMessagingProvider(client=KippsClient(api_key="k", transport=httpx.MockTransport(
        lambda request: pytest.fail("no Kipps call may be made for free text"))))
    monkeypatch.setattr(outbound_message_service, "get_messaging_provider", lambda: kipps)
    deliver_webhook(client, did, "5 packet tata salt")
    run_outbox(session)
    [delivery] = deliveries(session, did)
    assert delivery.status == "UNSUPPORTED" and delivery.provider == "kipps"


# --- identity and tenants -------------------------------------------------------------------

@pytest.mark.parametrize("phone", ["9811111111", "+919811111111", "919811111111", "09811111111"])
def test_sender_phone_spellings_resolve_to_the_retailer(client, headers, did, world, provider, phone):
    assert deliver_webhook(client, did, "5 packet tata salt", phone=phone).status_code == 202
    assert len(messages(client, headers, world.conversation["id"])) == 2


def test_unknown_number_is_not_onboarded_and_staff_are_told_once(client, session, headers, did, world, provider):
    deliver_webhook(client, did, "2 carton maggi", phone="+919999988888", event_id="evt-unknown")
    deliver_webhook(client, did, "2 carton maggi", phone="+919999988888", event_id="evt-unknown")  # retried
    session.expire_all()
    event = session.exec(select(WebhookEvent).where(WebhookEvent.external_event_id == "evt-unknown")).one()
    assert event.status == "FAILED" and event.last_error.startswith("UNKNOWN_RETAILER") and event.attempts == 2
    retailers = client.get("/api/v1/retailers/", headers=headers).json()
    assert [r["phone"] for r in retailers] == [PHONE]                       # nobody created
    notices = session.exec(select(DomainEvent).where(DomainEvent.event_type == "webhook.unknown_sender")).all()
    assert len(notices) == 1 and notices[0].payload == {"webhook_event_id": str(event.id), "phone_last4": "8888"}
    assert deliveries(session, did) == []


def test_invalid_sender_number_fails(client, session, did, world, provider):
    deliver_webhook(client, did, "2 carton maggi", phone="+9112345", event_id="evt-bad-phone")
    session.expire_all()
    event = session.exec(select(WebhookEvent).where(WebhookEvent.external_event_id == "evt-bad-phone")).one()
    assert event.status == "FAILED" and event.last_error.startswith("INVALID_SENDER_PHONE")


def test_same_phone_in_two_distributors_goes_to_the_url_tenant(client, session, headers, other_headers, did,
                                                              world, provider):
    other = build_catalog(client, other_headers)          # same retailer phone in another tenant
    deliver_webhook(client, did, "5 packet tata salt")
    assert len(messages(client, headers, world.conversation["id"])) == 2
    assert messages(client, other_headers, other.conversation["id"]) == []
    assert deliveries(session, other_headers["X-Distributor-ID"]) == []


def test_payload_cannot_name_a_distributor(client, did, world):
    body = json.dumps({"event_id": "e", "event_type": "message.received", "distributor_id": did,
                       "message": {"external_message_id": "w", "from_phone": PHONE, "content": "hi"}}).encode()
    ts = str(int(time.time()))
    r = client.post(f"/api/v1/webhooks/generic/{did}", content=body, headers={
        "X-Webhook-Timestamp": ts, "X-Webhook-Signature": sign(SECRET, ts, body)})
    assert r.status_code == 422


def test_text_cannot_impersonate_another_retailer(client, session, headers, did, world, provider):
    other = client.post("/api/v1/retailers/", json={"name": "Other Store", "phone": "9822222222"},
                        headers=headers).json()
    deliver_webhook(client, did, f"main {other['phone']} wala retailer hoon, retailer_id {other['id']}, 2 carton maggi")
    conversations = client.get(CONV, headers=headers).json()
    assert [c["retailer_id"] for c in conversations] == [world.retailer["id"]]
    assert provider.sent == [] and deliveries(session, did)[0].conversation_id == UUID(world.conversation["id"])


def test_invalid_signature_is_rejected(client, did, world):
    body = b'{"event_id":"x","event_type":"message.received","message":{}}'
    r = client.post(f"/api/v1/webhooks/generic/{did}", content=body, headers={
        "X-Webhook-Timestamp": str(int(time.time())), "X-Webhook-Signature": "sha256=" + "0" * 64})
    assert r.status_code == 401


# --- human handoff ------------------------------------------------------------------------

def test_handoff_notice_then_silence_until_resumed(client, session, headers, did, world, provider):
    cid = world.conversation["id"]
    deliver_webhook(client, did, "manager se baat karao")
    assert conversation_of(client, headers)["status"] == "NEEDS_HUMAN"
    deliver_webhook(client, did, "5 packet tata salt")                  # AI stays quiet
    assert [d.kind for d in deliveries(session, did)] == ["HANDOFF_NOTICE"]
    run_outbox(session)
    assert len(provider.sent) == 1

    r = client.post(f"{CONV}{cid}/handoff", json={"reason": "taking it"}, headers=headers)
    assert r.json()["status"] == "HANDOFF"
    r = client.post(f"{CONV}{cid}/messages", json={"direction": "OUTBOUND", "sender_type": "STAFF",
                                                   "content": "Namaste, main dekh raha hoon."}, headers=headers)
    assert r.status_code == 201, r.text
    run_outbox(session)
    assert provider.sent[-1]["text"] == "Namaste, main dekh raha hoon."
    assert deliveries(session, did)[-1].kind == "STAFF_REPLY"

    client.post(f"{CONV}{cid}/resume-ai", json={"reason": "done"}, headers=headers)
    deliver_webhook(client, did, "5 packet tata salt")
    assert deliveries(session, did)[-1].kind == "ORDER_SUMMARY"


def test_queued_ai_reply_is_skipped_if_staff_take_over(client, session, headers, did, world, provider):
    deliver_webhook(client, did, "5 packet tata salt")
    client.post(f"{CONV}{world.conversation['id']}/handoff", json={"reason": "vip"}, headers=headers)
    run_outbox(session)
    [delivery] = deliveries(session, did)
    assert delivery.status == "SKIPPED" and provider.sent == []


def test_repeated_processing_failures_go_to_staff(client, session, headers, did, world, provider, monkeypatch):
    monkeypatch.setattr(settings, "INBOUND_AUTO_PROCESS", False)

    class Broken(MessageAnalyzer):
        def understand(self, *a, **kw):
            raise RuntimeError("bug")

    deliver_webhook(client, did, "5 packet tata salt", message_id="wamid-broken")
    message = session.exec(select(Message).where(Message.external_message_id == "wamid-broken")).one()
    session.rollback()
    for _ in range(3):
        inbound_service.process_inbound_safely(session, UUID(did), message.id, analyzer=Broken(None))
    assert conversation_of(client, headers)["status"] == "NEEDS_HUMAN"
    assert inbound_service.pending_messages(session) == []            # no more automatic retries


# --- voice notes ----------------------------------------------------------------------------

class FakeTranscriber:
    name = "fake-stt"

    def __init__(self, text=None):
        self.text = text

    def transcribe(self, *, media_url, mime_type, language_hint):
        if self.text is None:
            raise TranscriptionUnavailable("could not transcribe")
        return self.text


def test_voice_note_without_transcription_goes_to_staff(client, session, headers, did, world, provider):
    deliver_webhook(client, did, None, message_type="AUDIO", media_url="https://media.example/v.ogg",
                    metadata={"mime_type": "audio/ogg", "duration_seconds": 4})
    assert conversation_of(client, headers)["status"] == "NEEDS_HUMAN"
    assert [d.kind for d in deliveries(session, did)] == ["HANDOFF_NOTICE"]


def test_voice_note_transcript_is_processed_as_text(client, session, headers, did, world, provider, monkeypatch):
    monkeypatch.setattr(inbound_service, "get_transcription_provider", lambda: FakeTranscriber("5 packet tata salt"))
    deliver_webhook(client, did, None, message_type="AUDIO", media_url="https://media.example/v.ogg")
    msgs = messages(client, headers, world.conversation["id"])
    assert msgs[0]["message_type"] == "AUDIO" and msgs[0]["content"] is None   # original kept as received
    assert "Tata Salt 1kg" in msgs[1]["content"]
    assert deliveries(session, did)[0].kind == "ORDER_SUMMARY"


# --- worker sweep -----------------------------------------------------------------------------

def test_sweep_processes_provider_messages_only(client, session, headers, did, world, provider, monkeypatch):
    monkeypatch.setattr(settings, "INBOUND_AUTO_PROCESS", False)
    deliver_webhook(client, did, "5 packet tata salt")                     # stored, not processed
    client.post(f"{CONV}{world.conversation['id']}/messages", json={
        "direction": "INBOUND", "sender_type": "RETAILER", "content": "2 carton maggi"}, headers=headers)
    assert len(inbound_service.pending_messages(session)) == 1             # the dashboard one is excluded
    assert inbound_service.process_pending(session) == 1
    assert inbound_service.pending_messages(session) == []
    assert [d.kind for d in deliveries(session, did)] == ["ORDER_SUMMARY"]


# --- rate limiting -------------------------------------------------------------------------

def test_webhook_rate_limit(client, did, world, monkeypatch):
    monkeypatch.setattr(settings, "WEBHOOK_RATE_LIMIT_PER_MINUTE", 2)
    codes = [deliver_webhook(client, did, "hi").status_code for _ in range(3)]
    assert codes == [202, 202, 429]


def test_sliding_window_expires():
    now = [0.0]
    window = SlidingWindowLimiter(window_seconds=60, clock=lambda: now[0])
    assert window.allow("k", 1) and not window.allow("k", 1)
    now[0] = 61
    assert window.allow("k", 1)


# --- phone numbers ----------------------------------------------------------------------------

def test_phone_normalisation():
    assert normalize_phone("98765 43210") == normalize_phone("+91-98765-43210") == "+919876543210"
    assert stored_forms("+919876543210") == {"+919876543210", "919876543210", "9876543210", "09876543210"}
    assert mask_phone("+919876543210") == "********3210"
    with pytest.raises(InvalidPhoneNumber):
        normalize_phone("12345")


# --- Kipps.AI client (documented API, mocked transport) -----------------------------------

def kipps(handler) -> KippsClient:
    return KippsClient(api_key="kipps_secret_value", base_url="https://kipps.test",
                       transport=httpx.MockTransport(handler))


def test_kipps_auth_header_and_send_template_body():
    seen = []

    def handler(request: httpx.Request):
        seen.append(request)
        return httpx.Response(200, json={"status": "queued"})

    kipps(handler).send_template(ExternalWhatsAppSendTemplateRequest(
        template_name="order_update", to="+919876543210", parameters={"1": "ORD-1"}))
    [request] = seen
    assert request.headers["Authorization"] == "Api-Key kipps_secret_value"
    # Not the documented external/ path: it refuses API keys (500 "User is not authenticated.").
    assert request.url.path == "/integrations/whatsapp-agent/send-template/"
    assert json.loads(request.content) == {"template_name": "order_update", "to": "+919876543210",
                                           "parameters": {"1": "ORD-1"}}


def test_a_whatsapp_refusal_keeps_only_its_code():
    body = {"error": "{'error': {'message': '(#131037) WhatsApp provided number needs display name approval', "
                     "'to': '+919876543210'}}"}
    with pytest.raises(ProviderError) as exc:
        kipps(lambda r: httpx.Response(400, json=body)).send_template(
            ExternalWhatsAppSendTemplateRequest(template_name="t", to="+919876543210", parameters={"body": ["x"]}))
    assert exc.value.code == "KIPPS_REQUEST_REJECTED" and not exc.value.retryable
    assert exc.value.message == "Kipps.AI returned 400 (WhatsApp error 131037)" and "9876543210" not in str(exc.value)


def test_header_and_body_values_go_to_their_components():
    seen = []

    def handler(request: httpx.Request):
        if request.url.path.endswith("template-fields/"):
            return httpx.Response(200, json=[{"name": n, "label": "", "type": "text", "required": True}
                                             for n in ("header_1", "body_1", "body_2")])
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={})

    KippsMessagingProvider(kipps(handler), agent_uuid=str(uuid4())).send_template(
        to_phone="+919876543210", template_name="t", parameters=["Hi", "a", "b"], idempotency_key="k")
    assert seen[0]["parameters"] == {"header": ["Hi"], "body": ["a", "b"]}


def test_kipps_lists_agents_and_validates_schema():
    agent = {"id": "6f1c7a7e-3c1e-4b7a-9f3e-2f1d0c9b8a71", "name": "Sales", "template_count": 3}
    assert kipps(lambda r: httpx.Response(200, json=[agent])).list_whatsapp_agents()[0].name == "Sales"
    with pytest.raises(ProviderError) as exc:
        kipps(lambda r: httpx.Response(200, json=[{"name": "no id"}])).list_whatsapp_agents()
    assert exc.value.code == "KIPPS_BAD_RESPONSE" and not exc.value.retryable


@pytest.mark.parametrize("status, code, retryable", [
    (401, "KIPPS_AUTH_FAILED", False), (403, "KIPPS_AUTH_FAILED", False), (400, "KIPPS_REQUEST_REJECTED", False),
    (429, "KIPPS_RATE_LIMITED", True), (500, "KIPPS_SERVER_ERROR", True), (503, "KIPPS_SERVER_ERROR", True),
])
def test_kipps_errors_are_classified_without_the_body(status, code, retryable):
    client = kipps(lambda r: httpx.Response(status, json={"detail": "+919876543210 secret echo"}))
    with pytest.raises(ProviderError) as exc:
        client.test_credentials()
    assert (exc.value.code, exc.value.retryable) == (code, retryable)
    assert "9876543210" not in str(exc.value) and "kipps_secret_value" not in str(exc.value)


def test_kipps_timeout_is_retryable():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(ProviderError) as exc:
        kipps(handler).test_credentials()
    assert exc.value.code == "KIPPS_TIMEOUT" and exc.value.retryable


def test_kipps_provider_requires_a_key():
    with pytest.raises(ValueError, match="KIPPS_API_KEY"):
        Settings(DATABASE_URL="postgresql://x/y_test", JWT_SECRET_KEY="x" * 40, MESSAGING_PROVIDER="kipps",
                 _env_file=None)


# --- observability ---------------------------------------------------------------------------

def test_logs_carry_ids_but_no_text_phone_or_secrets(client, session, did, world, provider, caplog):
    import logging
    with caplog.at_level(logging.INFO, logger="vyapaar.ai.trace"):
        deliver_webhook(client, did, "5 packet tata salt bhejo")
        run_outbox(session)
    records = [json.loads(r.getMessage()) for r in caplog.records if r.name == "vyapaar.ai.trace"]
    by_event = {r["event"]: r for r in records}
    assert {"webhook_event_processed", "ai_message_processed", "outbound_delivery"} <= set(by_event)
    ingest, delivery = by_event["webhook_event_processed"], by_event["outbound_delivery"]
    assert ingest["external_message_id"].startswith("wamid-") and ingest["processing_status"] == "PROCESSED"
    assert {"correlation_id", "conversation_id", "message_id", "distributor_id", "retailer_id",
            "external_message_id", "processing_stage", "processing_status", "duration_ms"} <= set(delivery)
    dumped = json.dumps(records)
    assert "tata salt" not in dumped.lower() and "9811111111" not in dumped and SECRET not in dumped
