"""
Receiving WhatsApp messages by polling Kipps.AI, with no network: an in-memory
conversation endpoint behind httpx.MockTransport -> poller -> webhook inbox ->
AI engine -> quotation -> order.
"""

import logging
from contextlib import nullcontext
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError

from src.core.config import Settings, settings
from src.integrations.kipps import inbound
from src.integrations.kipps.client import KippsClient
from src.integrations.messaging import ProviderError
from src.models.base import utc_now
from src.models.message import Message, MessageType
from src.models.order import Order
from src.models.webhook_event import WebhookEvent, WebhookEventStatus
from src.webhooks import service
from src.workers import kipps_poller
from src.workers.kipps_poller import KippsPoller
from tests.test_sales_conversion import (  # noqa: F401  (fixtures)
    INQUIRY,
    PHONE,
    drain,
    quotes,
    rows,
    setup,
    shop,
    wa,
)

AGENT = uuid4()
SENDER = PHONE.lstrip("+")  # Kipps sends the country code without "+"


class FakeConversations:
    """GET /integrations/whatsapp-conversation-by-number/, shaped like the live response."""

    def __init__(self) -> None:
        self.conversations: list[dict] = []
        self.errors: list[int] = []
        self.pages: list[int] = []
        self.per_page = 100
        self._next_id = 292091

    def message(self, text, *, role="user", age=timedelta(0), **extra) -> dict:
        self._next_id += 1
        sent = (utc_now() - age).replace(tzinfo=None)  # no offset, as Kipps sends it
        return {"id": self._next_id, "role": role, "content": text, "created_at": sent.isoformat(),
                "images": [], "s3_media_url": None, "media_data": {}, "delivery_status": "read",
                "agent": {"uuid": str(AGENT), "instructions": "AGENT-CONFIG"}, **extra}

    def say(self, text, *, phone=SENDER, agent=AGENT, **extra) -> dict:
        message = self.message(text, **extra)
        for c in self.conversations:
            if (c["phone_number"], c["whatsapp_agent_uuid"]) == (phone, str(agent)):
                c["messages"].append(message)
                return message
        self.conversations.append({"phone_number": phone, "profile_name": "Test Retailer",
                                   "whatsapp_agent_uuid": str(agent), "messages": [message]})
        return message

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"  # polling never writes to Kipps
        assert request.url.path == "/integrations/whatsapp-conversation-by-number/"
        assert request.url.params["agent"] == str(AGENT)
        if self.errors:
            return httpx.Response(self.errors.pop(0), json={"detail": "internal"})
        page = int(request.url.params["page"])
        self.pages.append(page)
        chunk = self.conversations[(page - 1) * self.per_page:page * self.per_page]
        more = page * self.per_page < len(self.conversations)
        return httpx.Response(200, json={"count": len(self.conversations), "previous": None, "results": chunk,
                                         "next": f"https://kipps.test/?page={page + 1}" if more else None})


@pytest.fixture()
def kipps() -> FakeConversations:
    return FakeConversations()


@pytest.fixture()
def api(kipps) -> KippsClient:
    return KippsClient(api_key="k", transport=httpx.MockTransport(kipps))


@pytest.fixture()
def poller(session, headers, api) -> KippsPoller:
    return KippsPoller(api, distributor_id=UUID(headers["X-Distributor-ID"]), agent_uuid=AGENT,
                       session_factory=lambda: nullcontext(session))


def stored(session, poller, model) -> list:
    return rows(session, model, distributor_id=poller.distributor_id)


# --- the sales flow ------------------------------------------------------------

def test_polled_inquiry_becomes_a_quotation_and_an_order(session, shop, wa, kipps, poller):
    kipps.say(INQUIRY)
    assert poller.run_once().accepted == 1
    drain(session)
    [quotation] = quotes(session, shop)
    assert quotation.status.value == "SENT" and len(wa.sent) == 1

    kipps.say("Aapka message mil gaya.", role="assistant")  # the Kipps agent's own reply
    kipps.say("haan")
    assert poller.run_once().accepted == 1
    drain(session)
    [order] = stored(session, poller, Order)
    [quotation] = quotes(session, shop)
    assert quotation.status.value == "CONVERTED" and order.total_amount == quotation.total_amount

    for _ in range(3):  # Kipps returns the whole conversation every time
        result = poller.run_once()
        assert (result.accepted, result.ignored, result.failed) == (0, 0, 0)
    drain(session)
    assert len(stored(session, poller, Order)) == 1


def test_messages_in_one_poll_are_applied_in_order(session, shop, wa, kipps, poller):
    first, second = kipps.say(INQUIRY), kipps.say("dhanyavaad")
    kipps.conversations[0]["messages"].reverse()
    assert poller.run_once().accepted == 2
    events = sorted(stored(session, poller, WebhookEvent), key=lambda e: e.created_at)
    assert [e.payload["id"] for e in events] == [first["id"], second["id"]]


def test_stored_message_keeps_sender_and_time_but_not_the_agent_configuration(session, shop, wa, kipps, poller):
    kipps.say(INQUIRY)
    poller.run_once()
    [event] = stored(session, poller, WebhookEvent)
    assert event.provider == "kipps" and event.status == WebhookEventStatus.PROCESSED
    assert "AGENT-CONFIG" not in str(event.payload)
    message = session.get(Message, event.message_id)
    assert message.content == INQUIRY and message.external_message_id == event.external_event_id
    assert message.message_metadata["provider_timestamp"].endswith(("Z", "+00:00"))


# --- what must not be acted on -----------------------------------------------------

def test_agent_replies_are_not_customer_messages(session, shop, kipps, poller):
    for role in ("assistant", "system", "human_agent", "USER "):
        kipps.say(INQUIRY, role=role)
    assert poller.run_once().accepted == 0
    assert stored(session, poller, WebhookEvent) == []


def test_conversations_of_another_agent_are_dropped(session, shop, kipps, poller):
    kipps.say(INQUIRY, agent=uuid4())
    assert poller.run_once().accepted == 0
    assert stored(session, poller, WebhookEvent) == []


def test_old_messages_are_recorded_once_and_not_processed(session, shop, kipps, poller, monkeypatch):
    monkeypatch.setattr(settings, "KIPPS_POLL_MAX_AGE_MINUTES", 60)
    kipps.say(INQUIRY, age=timedelta(minutes=61))
    kipps.say(INQUIRY, age=timedelta(minutes=59))
    result = poller.run_once()
    assert (result.accepted, result.ignored) == (1, 1)
    assert poller.run_once().ignored == 0
    by_type = {e.event_type: e.status for e in stored(session, poller, WebhookEvent)}
    assert by_type["message.too_old"] == WebhookEventStatus.IGNORED
    assert len([m for m in stored(session, poller, Message) if m.direction.value == "INBOUND"]) == 1


def test_unknown_sender_creates_no_retailer_and_is_not_retried_by_polling(session, shop, kipps, poller):
    kipps.say(INQUIRY, phone="919833333333")
    poller.run_once()
    poller.run_once()
    [event] = stored(session, poller, WebhookEvent)
    assert event.status == WebhookEventStatus.FAILED and event.attempts == 1
    assert event.last_error.startswith("UNKNOWN_RETAILER")


def test_foreign_number_is_not_mistaken_for_an_indian_one(session, shop, kipps, poller):
    kipps.say(INQUIRY, phone="9822222222")  # +98 22222222, not the shop's +91 9822222222
    poller.run_once()
    [event] = stored(session, poller, WebhookEvent)
    assert event.normalized["from_phone"] == "+9822222222"
    assert event.status == WebhookEventStatus.FAILED and stored(session, poller, Message) == []


# --- odd data ------------------------------------------------------------------------

def test_malformed_entries_do_not_hide_valid_ones(session, shop, kipps, poller):
    kipps.say(INQUIRY)
    kipps.conversations[0]["messages"][:0] = [{"id": "x"}, None]
    kipps.conversations[:0] = [{"unexpected": True}, "text"]
    result = poller.run_once()
    assert (result.accepted, result.malformed) == (1, 4)


def test_invalid_messages_are_recorded_and_ignored(session, shop, kipps, poller):
    kipps.say("x" * 5000)
    kipps.say("hello", phone="not-a-phone")
    result = poller.run_once()
    assert (result.accepted, result.ignored, result.failed) == (0, 2, 0)
    assert {e.event_type for e in stored(session, poller, WebhookEvent)} == {"message.invalid"}


def test_nul_characters_do_not_block_storage(session, shop, kipps, poller):
    kipps.say("hel\x00lo")
    assert poller.run_once().accepted == 1
    [event] = stored(session, poller, WebhookEvent)
    assert event.payload["content"] == "hello"


@pytest.mark.parametrize("extra, kind", [
    ({"images": [{"url": "https://x.test/a.jpg"}]}, MessageType.IMAGE),
    ({"s3_media_url": "https://x.test/a.ogg"}, MessageType.UNKNOWN),
    ({}, MessageType.UNKNOWN),
])
def test_media_and_empty_messages_are_stored_without_a_quotation(session, shop, wa, kipps, poller, extra, kind):
    kipps.say("", **extra)
    assert poller.run_once().accepted == 1
    [event] = stored(session, poller, WebhookEvent)
    assert session.get(Message, event.message_id).message_type == kind
    drain(session)
    assert quotes(session, shop) == []


def test_all_pages_are_read_up_to_a_limit(session, shop, kipps, poller, monkeypatch, caplog):
    kipps.per_page = 1
    kipps.say("hello", phone="919833333333")
    kipps.say("hello", phone="919844444444")
    kipps.say(INQUIRY)
    assert poller.run_once().accepted == 3 and kipps.pages == [1, 2, 3]
    monkeypatch.setattr(inbound, "MAX_PAGES", 2)
    with caplog.at_level(logging.WARNING):
        poller.run_once()
    assert kipps.pages[3:] == [1, 2] and "more than 2 pages" in caplog.text


# --- failures ------------------------------------------------------------------------

def test_one_message_that_cannot_be_stored_does_not_block_the_rest(session, shop, kipps, poller, monkeypatch):
    bad, _ = kipps.say("hello"), kipps.say(INQUIRY)
    real = service.ingest

    def flaky(session_, distributor_id, provider, event):
        if event.payload["id"] == bad["id"]:
            raise RuntimeError("database hiccup")
        return real(session_, distributor_id, provider, event)

    monkeypatch.setattr(service, "ingest", flaky)
    result = poller.run_once()
    assert (result.accepted, result.failed) == (1, 1)
    monkeypatch.setattr(service, "ingest", real)
    assert poller.run_once().accepted == 1  # picked up at the next poll


def test_outage_backs_off_and_recovers_without_losing_messages(session, shop, kipps, poller, monkeypatch):
    monkeypatch.setattr(settings, "KIPPS_POLL_INTERVAL_SECONDS", 5.0)
    kipps.say(INQUIRY)
    kipps.errors = [503, 429, 401]
    assert [poller.step() for _ in range(3)] == [10, 20, 40]
    assert stored(session, poller, WebhookEvent) == []
    assert poller.step() == 5
    assert len(stored(session, poller, WebhookEvent)) == 1
    poller.failures = 50
    kipps.errors = [503]
    assert poller.step() == kipps_poller.MAX_BACKOFF_SECONDS


def test_unexpected_response_shape_is_an_error():
    client = KippsClient(api_key="k", transport=httpx.MockTransport(lambda r: httpx.Response(200, json=["?"])))
    with pytest.raises(ProviderError) as exc:
        client.list_conversations(str(AGENT))
    assert exc.value.code == "KIPPS_BAD_RESPONSE"


def test_logs_contain_no_text_or_phone_number(session, shop, kipps, poller, caplog):
    kipps.say(INQUIRY)
    kipps.say("purana sandesh", age=timedelta(days=3))
    kipps.say("y" * 5000, phone="919833333333")
    with caplog.at_level(logging.INFO, logger="src"), caplog.at_level(logging.INFO, logger="kipps-poller"):
        poller.run_once()
    assert "Kipps messages: 1 accepted, 2 ignored" in caplog.text
    for secret in ("Coca-Cola", "purana", "yyyy", SENDER, "919833333333"):
        assert secret not in caplog.text


# --- configuration ----------------------------------------------------------------------

def test_polling_is_off_by_default(monkeypatch):
    assert settings.KIPPS_POLL_DISTRIBUTOR_ID is None
    monkeypatch.setattr("sys.argv", ["kipps_poller", "--once"])
    with pytest.raises(SystemExit, match="polling is off"):
        kipps_poller.main()


@pytest.mark.parametrize("missing", ["KIPPS_API_KEY", "KIPPS_WHATSAPP_AGENT_UUID"])
def test_polling_needs_key_and_agent(missing):
    values = {"KIPPS_API_KEY": "k", "KIPPS_WHATSAPP_AGENT_UUID": str(AGENT), "KIPPS_POLL_DISTRIBUTOR_ID": str(uuid4())}
    Settings(**values)
    with pytest.raises(ValidationError, match="KIPPS_POLL_DISTRIBUTOR_ID requires"):
        Settings(**values | {missing: ""})
