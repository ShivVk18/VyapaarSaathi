"""
One WhatsApp number shared by two distributors that both know the shop: who gets
the message, when the shop is asked, and that nothing reaches the other one.
"""

import json
from datetime import timedelta

import httpx
import pytest
from sqlmodel import select

from src.core.config import settings
from src.integrations.kipps.adapter import KippsMessagingProvider
from src.integrations.kipps.client import KippsClient
from src.integrations.messaging import ProviderError
from src.models.base import utc_now
from src.models.distributor import Distributor
from src.models.message import Message
from src.models.shared_number_message import SharedNumberMessage
from src.models.webhook_event import WebhookEvent
from src.services import outbound_message_service, whatsapp_channel_service as channels
from src.services.exceptions import ConflictError
from tests.test_onboarding import (  # noqa: F401  (fixtures)
    API,
    INQUIRY,
    SHOP,
    business,
    count,
    kipps_api,
    kipps_client,
    orders,
    poll,
    quotations,
    shop,
    two,
)
from tests.test_sales_conversion import drain, wa  # noqa: F401  (fixture)


def add_product(client, b, name, price="30.00"):
    category = client.post(f"{API}/categories/", json={"name": name}, headers=b.headers).json()
    product = client.post(f"{API}/products/", headers=b.headers, json={
        "category_id": category["id"], "name": name, "sku": name.upper().replace(" ", "-"), "unit": "packet",
        "base_price": price}).json()
    client.post(f"{API}/inventory/", headers=b.headers, json={"product_id": product["id"], "available_quantity": "100"})


@pytest.fixture()
def shared(client, session, two):  # noqa: F811
    """Sharma Traders (Parle-G at 10) and Verma Agency (Parle-G at 12) on one number."""
    a, b = two
    for d, name in ((a, "Sharma Traders"), (b, "Verma Agency")):
        row = session.get(Distributor, d.id)
        row.business_name = name
        session.add(row)
    session.commit()
    b.agent = a.agent
    for d in two:
        channels.connect(session, d.id, a.agent, shared=True)
    return two


@pytest.fixture()
def say(session, shared, wa, kipps_api, poll):  # noqa: F811
    def send(text, **kw):
        kipps_api.say(shared[0].agent, text, **kw)
        poll()
        drain(session)
        poll()  # Kipps returns the same conversation again
        drain(session)
    return send


def log(session) -> list[SharedNumberMessage]:
    return session.exec(select(SharedNumberMessage).order_by(SharedNumberMessage.created_at)).all()


def test_the_shop_is_asked_and_the_held_order_goes_to_its_choice(session, shared, wa, say):  # noqa: F811
    a, b = shared
    say(INQUIRY)
    [question] = wa.sent
    assert "1) Sharma Traders, 2) Verma Agency" in question and "2 packet Parle" in question
    assert all(quotations(session, d) == [] and count(session, WebhookEvent, d.id) == 0 for d in shared)

    say("2")
    [quotation] = quotations(session, b)
    assert quotation.total_amount == 24 and quotations(session, a) == []  # B's price
    assert f"{quotation.quotation_number} (Verma Agency)" in wa.sent[-1]

    say("haan")
    assert len(orders(session, b)) == 1 and orders(session, a) == []
    assert count(session, WebhookEvent, a.id) == 0 and count(session, Message, a.id) == 0
    assert all(m.event is None for m in log(session))  # nothing is held any more


@pytest.mark.parametrize("answer, chosen", [("1", 0), ("2)", 1), ("२", 1), ("2 number", 1), ("Verma", 1), ("sharma wala", 0)])
def test_answers(session, shared, say, answer, chosen):
    say(INQUIRY)
    say(answer)
    assert [len(quotations(session, d)) for d in shared] == [int(chosen == 0), int(chosen == 1)]


@pytest.mark.parametrize("answer", ["3", "0", "haan", "dono"])
def test_an_unclear_answer_chooses_nobody_and_is_asked_again(session, shared, wa, say, answer):  # noqa: F811
    say(INQUIRY)
    say(answer)
    assert len(wa.sent) == 2 and wa.sent[0] == wa.sent[1]
    assert all(quotations(session, d) == [] for d in shared)
    say("1")
    assert len(quotations(session, shared[0])) == 1


@pytest.mark.parametrize("text", ["Verma se 2 packet Parle-G ka rate batao", "2 packet Parle-G ka rate batao Verma Agency se"])
def test_a_named_distributor_is_not_asked_about(session, shared, wa, say, text):  # noqa: F811
    a, b = shared
    say(text)
    [quotation] = quotations(session, b)
    assert quotation.total_amount == 24 and quotations(session, a) == [] and len(wa.sent) == 1


def test_only_one_sells_it(client, session, shared, say):
    a, b = shared
    add_product(client, b, "Maggi Noodles")
    say("5 packet Maggi Noodles ka rate batao")
    assert len(quotations(session, b)) == 1 and quotations(session, a) == []


def test_changes_stay_with_the_open_order_and_a_new_one_is_asked(session, shared, wa, say):  # noqa: F811
    a, b = shared
    say(INQUIRY)
    say("2")
    say("5 packet Parle-G bhejo")  # B's quotation is still open
    assert quotations(session, a) == [] and "Verma Agency" in wa.sent[-1]
    say("haan")
    assert len(orders(session, b)) == 1
    say(INQUIRY)
    assert "1) Sharma Traders, 2) Verma Agency" in wa.sent[-1] and quotations(session, a) == []


def test_yes_with_two_open_quotations_is_asked(session, shared, wa, say):  # noqa: F811
    a, b = shared
    say("Sharma se 2 packet Parle-G ka rate batao")
    say("Verma se 2 packet Parle-G ka rate batao")
    say("haan")
    assert orders(session, a) == [] and orders(session, b) == []
    for d in shared:
        assert quotations(session, d)[0].quotation_number in wa.sent[-1]
    say("1")
    assert len(orders(session, a)) == 1 and orders(session, b) == []
    say("haan")  # only B's is open now
    assert len(orders(session, a)) == 1 and len(orders(session, b)) == 1


def test_a_new_order_replaces_an_unanswered_question(client, session, shared, say):
    a, b = shared
    add_product(client, b, "Maggi Noodles")
    say(INQUIRY)
    say("5 packet Maggi Noodles ka rate batao")
    [quotation] = quotations(session, b)
    assert quotation.total_amount == 150 and quotations(session, a) == []


def test_an_old_question_is_not_answered(session, shared, wa, say):  # noqa: F811
    say(INQUIRY)
    [waiting] = log(session)
    waiting.created_at = utc_now() - timedelta(hours=25)
    session.add(waiting)
    session.commit()
    say("1")
    assert all(quotations(session, d) == [] for d in shared)


def test_retailer_of_one_distributor_is_never_asked(client, session, shared, wa, say):  # noqa: F811
    a, b = shared
    assert client.delete(f"{API}/retailers/{a.retailer['id']}", headers=a.headers).status_code == 204
    say(INQUIRY)
    assert len(quotations(session, b)) == 1 and len(wa.sent) == 1


def test_strangers_create_nothing(session, shared, wa, say):  # noqa: F811
    say(INQUIRY, phone="+919833333333")
    assert wa.sent == [] and [m.status for m in log(session)] == ["UNKNOWN_SENDER"]
    assert all(count(session, WebhookEvent, d.id) == 0 for d in shared)


def test_messages_are_not_replayed_when_sharing_starts_or_ends(session, shared, wa, kipps_api, poll, say):  # noqa: F811
    a, b = shared
    say("Verma se 2 packet Parle-G ka rate batao")
    channels.disconnect(session, b.id, actor=channels.SYSTEM_ACTOR)
    channels.connect(session, a.id, a.agent)  # A's alone
    assert poll().accepted == 0 and count(session, WebhookEvent, a.id) == 0
    kipps_api.say(a.agent, INQUIRY)
    poll()
    for d in shared:
        channels.connect(session, d.id, a.agent, shared=True)
    assert poll().accepted == 0 and count(session, WebhookEvent, b.id) == 1


def test_an_agent_is_shared_only_if_everybody_agreed(session, shared, business):  # noqa: F811
    a, b = shared
    with pytest.raises(ConflictError):
        channels.connect(session, business().id, a.agent)
    with pytest.raises(ConflictError):
        channels.connect(session, b.id, a.agent)  # cannot take it for itself either


@pytest.mark.parametrize("language, name", [("HI", "choose_hi"), ("EN", "choose")])
def test_kipps_sends_the_question_as_a_template(client, session, shared, kipps_api, poll, monkeypatch, language, name):  # noqa: F811
    a, b = shared
    sent, fail = [], [503]

    def api(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("template-fields/"):
            return httpx.Response(200, json=[{"name": f"body_{n}", "label": "", "type": "text", "required": True}
                                             for n in (1, 2, 3)])
        if fail:
            return httpx.Response(fail.pop(), json={})
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={})

    provider = KippsMessagingProvider(KippsClient(api_key="k", base_url="https://kipps.test",
                                                  transport=httpx.MockTransport(api)))
    monkeypatch.setattr(outbound_message_service, "get_messaging_provider", lambda: provider)
    monkeypatch.setattr(settings, "KIPPS_CHOOSE_DISTRIBUTOR_TEMPLATE", "choose")
    monkeypatch.setattr(settings, "KIPPS_CHOOSE_DISTRIBUTOR_TEMPLATE_HI", "choose_hi")
    for d in shared:
        client.put(f"{API}/notification-settings/", headers=d.headers, json={"default_language": language})
    kipps_api.say(a.agent, INQUIRY)
    with pytest.raises(ProviderError):
        poll()
    assert log(session) == []  # an outage loses nothing: the next check asks
    poll()
    poll()
    [body] = sent
    assert (body["template_name"], body["to"], body["agent_uuid"]) == (name, SHOP, str(a.agent))
    assert body["parameters"]["body"][0] == "Gupta Kirana"
    assert body["parameters"]["body"][2] == "1) Sharma Traders, 2) Verma Agency"


def test_a_question_that_cannot_be_sent_is_recorded(session, shared, kipps_api, poll, kipps_client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(outbound_message_service, "get_messaging_provider", lambda: KippsMessagingProvider(kipps_client))
    kipps_api.say(shared[0].agent, INQUIRY)
    poll()
    [message] = log(session)
    assert message.status == "FAILED" and message.last_error.startswith("NO_TEMPLATE")
    assert all(quotations(session, d) == [] for d in shared)
