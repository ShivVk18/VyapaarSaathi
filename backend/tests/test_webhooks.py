import json
import time
from uuid import UUID, uuid4

import pytest
from sqlmodel import select

from src.core.config import settings
from src.models.conversation import Conversation
from src.models.message import Message
from src.models.webhook_event import WebhookEvent
from src.webhooks import service as webhook_service
from src.webhooks.providers.generic import sign
from tests.conftest import make_retailer


SECRET = "test-webhook-secret"
CONV = "/api/v1/conversations/"


@pytest.fixture(autouse=True)
def webhook_secret(monkeypatch):
    monkeypatch.setattr(settings, "GENERIC_WEBHOOK_SECRET", SECRET)
    # These tests cover ingestion only; the AI step after it is tested in
    # tests/test_whatsapp_integration.py.
    monkeypatch.setattr(settings, "INBOUND_AUTO_PROCESS", False)


@pytest.fixture()
def distributor_id(headers) -> str:
    return headers["X-Distributor-ID"]


@pytest.fixture()
def retailer(client, headers) -> dict:
    return make_retailer(client, headers, phone="9876543210")  # stored without +91


def event_payload(event_id="evt-1", message_id="wamid-1", phone="+919876543210", **message):
    return {
        "event_id": event_id,
        "event_type": "message.received",
        "message": {
            "external_message_id": message_id,
            "from_phone": phone,
            "message_type": "TEXT",
            "content": "5 packet Parle-G",
            **message,
        },
    }


def send(client, distributor_id, payload, *, raw: bytes | None = None, secret=SECRET,
         timestamp: int | None = None, signature: str | None = None, provider="generic"):
    body = raw if raw is not None else json.dumps(payload).encode()
    ts = str(timestamp if timestamp is not None else int(time.time()))
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Timestamp": ts,
        "X-Webhook-Signature": signature or sign(secret, ts, body),
    }
    return client.post(f"/api/v1/webhooks/{provider}/{distributor_id}", content=body, headers=headers)


def stored_events(session, distributor_id) -> list[WebhookEvent]:
    session.expire_all()
    return list(session.exec(
        select(WebhookEvent).where(WebhookEvent.distributor_id == UUID(distributor_id))
        .order_by(WebhookEvent.created_at)
    ).all())


def stored_messages(session, distributor_id) -> list[Message]:
    return list(session.exec(
        select(Message).where(Message.distributor_id == UUID(distributor_id)).order_by(Message.created_at)
    ).all())


# --- happy path ---------------------------------------------------------------

def test_inbound_message_creates_conversation_and_message(client, session, headers, distributor_id, retailer):
    response = send(client, distributor_id, event_payload(external_conversation_id="kc-1"))
    assert response.status_code == 202
    assert response.json()["status"] == "accepted"

    [event] = stored_events(session, distributor_id)
    assert event.status == "PROCESSED"
    assert event.attempts == 1
    assert event.payload["event_id"] == "evt-1"  # original payload kept
    assert str(event.id) == response.json()["event_id"]

    [message] = stored_messages(session, distributor_id)
    assert event.message_id == message.id
    assert message.content == "5 packet Parle-G"
    assert message.direction == "INBOUND" and message.sender_type == "RETAILER"
    assert message.processing_status == "RECEIVED"

    [conversation] = client.get(CONV, headers=headers).json()
    assert conversation["retailer_id"] == retailer["id"]
    assert conversation["external_conversation_id"] == "kc-1"
    assert conversation["last_message_at"] is not None


def test_signature_headers_are_not_stored(client, session, distributor_id, retailer):
    send(client, distributor_id, event_payload())
    [event] = stored_events(session, distributor_id)
    assert "X-Webhook-Signature" not in json.dumps(event.payload)


def test_voice_note_event(client, session, distributor_id, retailer):
    payload = event_payload(message_type="AUDIO", content=None,
                            media_url="https://media.example.com/a.ogg",
                            metadata={"mime_type": "audio/ogg", "duration_seconds": 4})
    assert send(client, distributor_id, payload).status_code == 202
    [message] = stored_messages(session, distributor_id)
    assert message.message_type == "AUDIO"
    assert message.message_metadata == {"mime_type": "audio/ogg", "duration_seconds": 4.0}


def test_messages_from_same_retailer_share_open_conversation(client, session, headers, distributor_id, retailer):
    send(client, distributor_id, event_payload("evt-1", "wamid-1"))
    send(client, distributor_id, event_payload("evt-2", "wamid-2", phone="9876543210"))
    conversations = client.get(CONV, headers=headers).json()
    assert len(conversations) == 1
    messages = client.get(f"{CONV}{conversations[0]['id']}/messages", headers=headers).json()
    assert len(messages) == 2


# --- idempotency --------------------------------------------------------------

def test_duplicate_delivery_is_acknowledged_once(client, session, distributor_id, retailer):
    first = send(client, distributor_id, event_payload())
    second = send(client, distributor_id, event_payload())
    assert first.status_code == 202
    assert second.status_code == 200
    assert second.json() == {"status": "duplicate", "event_id": first.json()["event_id"]}

    assert len(stored_events(session, distributor_id)) == 1
    assert len(stored_messages(session, distributor_id)) == 1


def test_same_message_under_new_event_id(client, session, distributor_id, retailer):
    send(client, distributor_id, event_payload("evt-1", "wamid-1"))
    response = send(client, distributor_id, event_payload("evt-2", "wamid-1"))
    assert response.status_code == 202

    first, second = stored_events(session, distributor_id)
    assert second.status == "PROCESSED"
    assert second.message_id == first.message_id
    assert len(stored_messages(session, distributor_id)) == 1


def test_failed_event_retried_by_worker(client, session, headers, distributor_id):
    send(client, distributor_id, event_payload(phone="+919999999999"))
    [event] = stored_events(session, distributor_id)
    assert event.status == "FAILED"
    assert event.last_error.startswith("UNKNOWN_RETAILER")
    assert stored_messages(session, distributor_id) == []

    make_retailer(client, headers, phone="+919999999999")
    assert webhook_service.process_pending(session) == 1

    [event] = stored_events(session, distributor_id)
    assert event.status == "PROCESSED"
    assert event.attempts == 2
    assert event.last_error is None
    assert len(stored_messages(session, distributor_id)) == 1


def test_redelivery_of_failed_event_reprocesses(client, session, headers, distributor_id):
    send(client, distributor_id, event_payload(phone="+919999999999"))
    make_retailer(client, headers, phone="9999999999")
    response = send(client, distributor_id, event_payload(phone="+919999999999"))
    assert response.status_code == 200
    [event] = stored_events(session, distributor_id)
    assert event.status == "PROCESSED"


def test_processing_stops_after_max_attempts(client, session, distributor_id):
    send(client, distributor_id, event_payload(phone="+919999999999"))
    [event] = stored_events(session, distributor_id)
    event.attempts = webhook_service.MAX_ATTEMPTS
    session.add(event)
    session.commit()
    assert webhook_service.process_event(session, event.id) is None
    assert webhook_service.process_pending(session) == 0


def test_processed_event_not_reprocessed(client, session, distributor_id, retailer):
    send(client, distributor_id, event_payload())
    [event] = stored_events(session, distributor_id)
    assert webhook_service.process_event(session, event.id) is None
    assert len(stored_messages(session, distributor_id)) == 1


# --- conversation rules from webhooks ------------------------------------------

def test_inbound_does_not_end_human_handoff(client, session, staff_headers, distributor_id, retailer):
    send(client, distributor_id, event_payload("evt-1", "wamid-1"))
    [conv] = client.get(CONV, headers=staff_headers).json()
    client.post(f"{CONV}{conv['id']}/handoff", json={"reason": "Complaint"}, headers=staff_headers)

    send(client, distributor_id, event_payload("evt-2", "wamid-2"))
    after = client.get(f"{CONV}{conv['id']}", headers=staff_headers).json()
    assert after["status"] == "HANDOFF"
    assert after["assigned_user_id"] == staff_headers["X-User-ID"]
    assert len(client.get(f"{CONV}{conv['id']}/messages", headers=staff_headers).json()) == 2


def test_inbound_after_close_opens_new_conversation(client, session, staff_headers, distributor_id, retailer):
    send(client, distributor_id, event_payload("evt-1", "wamid-1"))
    [old] = client.get(CONV, headers=staff_headers).json()
    client.post(f"{CONV}{old['id']}/close", headers=staff_headers)

    send(client, distributor_id, event_payload("evt-2", "wamid-2"))
    conversations = client.get(CONV, headers=staff_headers).json()
    assert len(conversations) == 2
    new = next(c for c in conversations if c["id"] != old["id"])
    assert new["status"] == "ACTIVE"
    assert len(client.get(f"{CONV}{old['id']}/messages", headers=staff_headers).json()) == 1


def test_non_message_event_is_stored_and_ignored(client, session, distributor_id, retailer):
    response = send(client, distributor_id, {"event_id": "evt-s", "event_type": "message.status"})
    assert response.status_code == 202
    [event] = stored_events(session, distributor_id)
    assert event.status == "IGNORED"
    assert event.attempts == 0
    assert stored_messages(session, distributor_id) == []


def test_inactive_retailer_event_fails(client, session, headers, distributor_id, retailer):
    client.delete(f"/api/v1/retailers/{retailer['id']}", headers=headers)
    send(client, distributor_id, event_payload())
    [event] = stored_events(session, distributor_id)
    assert event.status == "FAILED" and event.last_error.startswith("RETAILER_INACTIVE")


# --- tenant isolation ----------------------------------------------------------

def test_event_cannot_reach_other_tenants_retailer(client, session, distributor_id, other_headers, retailer):
    # The phone belongs to a retailer of `distributor_id`, not of the other tenant.
    other_id = other_headers["X-Distributor-ID"]
    send(client, other_id, event_payload())
    [event] = stored_events(session, other_id)
    assert event.status == "FAILED" and event.last_error.startswith("UNKNOWN_RETAILER")
    assert stored_messages(session, distributor_id) == []


def test_event_ids_are_scoped_per_tenant(client, session, headers, distributor_id, other_headers, retailer):
    make_retailer(client, other_headers, phone="9876543210")
    assert send(client, distributor_id, event_payload()).status_code == 202
    assert send(client, other_headers["X-Distributor-ID"], event_payload()).status_code == 202


# --- authentication -------------------------------------------------------------

def test_rejects_bad_signatures(client, session, distributor_id, retailer):
    payload = event_payload()
    assert send(client, distributor_id, payload, secret="wrong").status_code == 401
    assert send(client, distributor_id, payload, signature="sha256=deadbeef").status_code == 401
    assert send(client, distributor_id, payload, timestamp=int(time.time()) - 3600).status_code == 401

    body = json.dumps(payload).encode()
    tampered = body.replace(b"Parle-G", b"Parle-X")
    ts = str(int(time.time()))
    response = client.post(f"/api/v1/webhooks/generic/{distributor_id}", content=tampered, headers={
        "X-Webhook-Timestamp": ts, "X-Webhook-Signature": sign(SECRET, ts, body)})
    assert response.status_code == 401

    missing = client.post(f"/api/v1/webhooks/generic/{distributor_id}", content=body)
    assert missing.status_code == 401
    assert missing.json()["detail"]["code"] == "INVALID_SIGNATURE"

    assert stored_events(session, distributor_id) == []


def test_unconfigured_secret_fails_closed(client, monkeypatch, distributor_id):
    monkeypatch.setattr(settings, "GENERIC_WEBHOOK_SECRET", None)
    response = send(client, distributor_id, event_payload())
    assert response.status_code == 503


def test_unknown_provider_and_distributor(client, distributor_id):
    assert send(client, distributor_id, event_payload(), provider="kipps").status_code == 404
    assert send(client, str(uuid4()), event_payload()).status_code == 404


# --- invalid payloads -----------------------------------------------------------

@pytest.mark.parametrize("payload", [
    {"event_type": "message.received"},                                   # no event_id
    {"event_id": "e", "event_type": "message.received"},                  # no message
    {"event_id": "e", "event_type": "message.received", "extra": 1},      # unknown field
    event_payload(message_type="STICKER"),
    event_payload(content=None),                                          # TEXT without content
    event_payload(phone="not-a-phone"),
    event_payload(message_id=""),
    event_payload(metadata={"contact_list": ["+91..."]}),                 # not allow-listed
    event_payload(media_url="ftp://x"),
    [1, 2, 3],
])
def test_invalid_payloads_rejected(client, session, distributor_id, retailer, payload):
    response = send(client, distributor_id, payload)
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "INVALID_PAYLOAD"
    assert stored_events(session, distributor_id) == []


def test_non_json_and_oversized_bodies(client, distributor_id):
    assert send(client, distributor_id, None, raw=b"not json").status_code == 422
    assert send(client, distributor_id, None, raw=b"\xff\xfe").status_code == 422
    assert send(client, distributor_id, None, raw=b"x" * (256 * 1024 + 1)).status_code == 413
