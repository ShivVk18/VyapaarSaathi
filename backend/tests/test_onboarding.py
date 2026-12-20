"""
Sign-up, sign-in without a distributor id, the setup wizard, tenant isolation
of two signed-up distributors, and which distributor a WhatsApp agent belongs
to. No network: Kipps.AI is an in-memory fake.
"""

import json
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlmodel import func, select

from src import cli
from src.core.config import settings
from src.core.passwords import hash_password, verify_password
from src.integrations.kipps.adapter import KippsMessagingProvider
from src.integrations.kipps.client import KippsClient
from src.integrations.messaging import ProviderError
from src.models.audit_log import AuditLog
from src.models.base import utc_now
from src.models.distributor import Distributor
from src.models.notification import NotificationSettings
from src.models.order import Order
from src.models.outbound_delivery import OutboundDelivery
from src.models.quotation import SalesQuotation
from src.models.user import User, UserRole
from src.models.webhook_event import WebhookEvent
from src.schemas.distributor import DistributorUpdate
from src.services import onboarding_service, outbound_message_service, whatsapp_channel_service as channels
from src.services.exceptions import ConflictError, InvalidInputError, NotFoundError
from src.workers.kipps_poller import KippsPoller
from tests.conftest import make_distributor, make_retailer, make_stocked_product, stock_of
from tests.test_automation import A, BASE, n8n, turn_on  # noqa: F401  (fixture)
from tests.test_sales_conversion import drain, wa  # noqa: F401  (fixture)

API = "/api/v1"
PASSWORD = "Choose-a-strong-1"
SHOP = "+919822222222"
INQUIRY = "2 packet Parle-G ka rate batao"


def code(response) -> str:
    return response.json()["detail"]["code"]


def form(**overrides) -> dict:
    n = uuid4().int
    return {"name": "Ravi Sharma", "business_name": "Sharma Traders", "email": f"owner{n % 10**9}@example.com",
            "phone": f"98{n % 10**8:08d}", "password": PASSWORD, **overrides}


def register(client, **overrides):
    return client.post(f"{API}/auth/register", json=form(**overrides))


def bearer(response) -> dict:
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture()
def business(client, session):
    """Creates signed-up distributors: .headers, .id"""
    def make(**overrides) -> SimpleNamespace:
        response = register(client, **overrides)
        assert response.status_code == 201, response.text
        headers = bearer(response)
        did = client.get(f"{API}/distributors/me", headers=headers).json()["id"]
        return SimpleNamespace(headers=headers, id=UUID(did))
    return make


def count(session, model, distributor_id) -> int:
    return session.exec(select(func.count()).select_from(model).where(model.distributor_id == distributor_id)).one()


# --- registration ----------------------------------------------------------------------------

def test_sign_up_creates_a_distributor_its_owner_and_settings(client, session):
    data = form(email="New.Owner@Example.com", phone="98765 43210")
    response = client.post(f"{API}/auth/register", json=data)
    assert response.status_code == 201 and response.headers["cache-control"] == "no-store"
    headers = bearer(response)

    me = client.get(f"{API}/auth/me", headers=headers).json()
    distributor = client.get(f"{API}/distributors/me", headers=headers).json()
    assert me["role"] == "OWNER" and me["distributor_id"] == distributor["id"]
    assert me["email"] == "new.owner@example.com" and distributor["phone"] == "+919876543210"
    assert distributor["business_name"] == "Sharma Traders" and distributor["onboarding_status"] == "NOT_STARTED"

    user = session.get(User, UUID(me["id"]))
    assert user.password_hash.startswith("$argon2id$") and verify_password(PASSWORD, user.password_hash)
    assert session.get(NotificationSettings, user.distributor_id) is not None
    assert PASSWORD not in response.text
    logged = json.dumps([r.new_values for r in session.exec(
        select(AuditLog).where(AuditLog.distributor_id == user.distributor_id)).all()])
    assert PASSWORD not in logged and "argon2" not in logged


def test_every_sign_up_gets_its_own_id(business):
    assert business().id != business().id


@pytest.mark.parametrize("field, value", [
    ("email", "not-an-email"), ("email", "a@b"), ("phone", "12345"), ("phone", "not a phone number"),
    ("name", "  "), ("business_name", ""), ("password", "short"), ("password", "alllowercaseletters"),
    ("distributor_id", str(uuid4())), ("role", "OWNER"),
])
def test_invalid_sign_up_creates_nothing(client, session, field, value):
    before = session.exec(select(func.count()).select_from(Distributor)).one()
    response = register(client, **{field: value})
    assert response.status_code == 422, response.text
    assert session.exec(select(func.count()).select_from(Distributor)).one() == before


def test_duplicate_email_and_phone_are_refused(client, session):
    assert register(client, email="a@example.com", phone="9812345670").status_code == 201
    r = register(client, email="A@Example.com")
    assert (r.status_code, code(r)) == (409, "EMAIL_TAKEN")
    for same in ("9812345670", "+91 98123 45670", "09812345670"):
        r = register(client, phone=same)
        assert (r.status_code, code(r)) == (409, "PHONE_TAKEN")


def test_email_of_an_operator_created_user_is_taken_too(client, session):
    d = make_distributor(session)
    onboarding_service.create_user(session, d.id, name="Asha", email="asha@example.com", password=PASSWORD,
                                   role=UserRole.STAFF)
    assert code(register(client, email="asha@example.com")) == "EMAIL_TAKEN"


def test_a_failure_halfway_leaves_nothing(client, session, monkeypatch):
    before = session.exec(select(func.count()).select_from(Distributor)).one()

    def broken(*args, **kwargs):
        raise InvalidInputError("BROKEN", "x")
    monkeypatch.setattr(onboarding_service, "_new_user", broken)
    assert register(client).status_code == 422
    assert session.exec(select(func.count()).select_from(Distributor)).one() == before


def test_sign_up_can_be_closed_and_is_rate_limited(client, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT_PER_MINUTE", 1)
    assert [register(client, password="x").status_code for _ in range(4)] == [422, 422, 422, 429]
    monkeypatch.setattr(settings, "REGISTRATION_ENABLED", False)
    assert register(client).status_code == 404


# --- sign-in ----------------------------------------------------------------------------------

def login(client, email, password=PASSWORD, **extra):
    return client.post(f"{API}/auth/login", json={"email": email, "password": password, **extra})


def test_sign_in_needs_no_distributor_id(client, business):
    b = business(email="x@example.com")
    response = login(client, "X@example.com")
    assert response.status_code == 200
    assert client.get(f"{API}/auth/me", headers=bearer(response)).json()["distributor_id"] == str(b.id)
    assert code(login(client, "x@example.com", "Wrong-password-1")) == "INVALID_CREDENTIALS"
    assert code(login(client, "nobody@example.com")) == "INVALID_CREDENTIALS"
    assert login(client, "x@example.com", distributor_id=str(b.id)).status_code == 200  # the old form still works


def test_one_email_at_two_businesses_is_asked_only_with_the_right_password(client, session):
    ids = []
    for password in (PASSWORD, PASSWORD, "Another-strong-2"):
        d = make_distributor(session)
        session.add(User(distributor_id=d.id, name="Asha", email="two@example.com", role=UserRole.STAFF,
                         password_hash=hash_password(password)))
        ids.append(str(d.id))
    session.commit()
    assert login(client, "two@example.com", "Wrong-password-1").status_code == 401
    assert login(client, "two@example.com", "Another-strong-2").status_code == 200
    r = login(client, "two@example.com")
    assert (r.status_code, code(r)) == (409, "ACCOUNT_CHOICE_REQUIRED")
    assert {a["distributor_id"] for a in r.json()["detail"]["accounts"]} == set(ids[:2])
    assert login(client, "two@example.com", distributor_id=ids[0]).status_code == 200


def test_disabled_accounts_cannot_sign_in(client, session, business):
    b = business(email="x@example.com")
    distributor = session.get(Distributor, b.id)
    distributor.is_active = False
    session.add(distributor)
    session.commit()
    assert login(client, "x@example.com").status_code == 401


def test_sign_in_attempts_are_limited_per_email(client, business, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_RATE_LIMIT_PER_MINUTE", 2)
    business(email="x@example.com")
    assert [login(client, "x@example.com", "Wrong-password-1").status_code for _ in range(3)] == [401, 401, 429]
    assert login(client, "other@example.com").status_code == 401


# --- setup wizard --------------------------------------------------------------------------------

ONBOARDING = f"{API}/distributors/me/onboarding"


def test_setup_is_remembered_and_completes_only_with_the_essentials(client, business):
    b = business()
    assert client.get(ONBOARDING, headers=b.headers).json() == {
        "status": "NOT_STARTED", "step": "PROFILE", "products": 0, "stocked_products": 0, "retailers": 0,
        "whatsapp": "NOT_CONNECTED", "missing": ["PRODUCTS", "INVENTORY", "RETAILERS"]}
    saved = client.put(ONBOARDING, json={"step": "PRODUCTS"}, headers=b.headers).json()
    assert (saved["status"], saved["step"]) == ("IN_PROGRESS", "PRODUCTS")
    r = client.post(f"{ONBOARDING}/complete", headers=b.headers)
    assert (r.status_code, code(r)) == (409, "ONBOARDING_INCOMPLETE")

    make_stocked_product(client, b.headers, "PG", "10.00", "5")
    make_retailer(client, b.headers)
    assert client.post(f"{ONBOARDING}/complete", headers=b.headers).json()["status"] == "COMPLETED"
    assert client.put(ONBOARDING, json={"step": "PROFILE"}, headers=b.headers).json()["status"] == "COMPLETED"
    assert client.get(f"{API}/distributors/me", headers=b.headers).json()["onboarding_status"] == "COMPLETED"


def test_staff_can_see_but_not_change_the_setup(client, staff_headers):
    assert client.get(ONBOARDING, headers=staff_headers).status_code == 200
    for method, url, body in (("PUT", ONBOARDING, {"step": "PRODUCTS"}), ("POST", f"{ONBOARDING}/complete", None),
                              ("POST", f"{API}/distributors/me/whatsapp/request", {"phone": SHOP}),
                              ("POST", f"{API}/distributors/me/whatsapp/disconnect", None)):
        assert client.request(method, url, json=body, headers=staff_headers).status_code == 403


def test_business_profile_and_default_credit_limit(client, business):
    b = business()
    body = client.patch(f"{API}/distributors/me", headers=b.headers, json={
        "address": "12 Station Road", "city": "Gwalior", "state": "Madhya Pradesh", "gstin": "23abcde1234f1z5",
        "default_credit_limit": "5000"}).json()
    assert body["gstin"] == "23ABCDE1234F1Z5" and body["city"] == "Gwalior"
    assert client.patch(f"{API}/distributors/me", headers=b.headers, json={"gstin": "123"}).status_code == 422
    assert make_retailer(client, b.headers)["credit_limit"] == "5000.00"
    own = client.post(f"{API}/retailers/", headers=b.headers,
                      json={"name": "Cash only", "phone": "9876500000", "credit_limit": "0"}).json()
    assert own["credit_limit"] == "0.00"
    with pytest.raises(ValidationError):
        DistributorUpdate(onboarding_status="COMPLETED")


# --- two distributors ------------------------------------------------------------------------------

def test_signed_up_distributors_cannot_reach_each_other(client, business):
    a, b = business(), business()
    product = make_stocked_product(client, a.headers, "PG", "10.00", "50")
    retailer = make_retailer(client, a.headers, phone=SHOP)
    order = client.post(f"{API}/orders/", headers=a.headers, json={
        "retailer_id": retailer["id"], "items": [{"product_id": product["id"], "quantity": "1"}]})
    assert order.status_code == 201, order.text

    for path in ("products/", "orders/", "retailers/", "inventory/", "categories/", "quotations/",
                 "conversations/", "approvals/", "retailer-pricing/"):
        assert client.get(f"{API}/{path}", headers=a.headers).status_code == 200, path
        assert client.get(f"{API}/{path}", headers=b.headers).json() == [], path
        # A client-supplied distributor id changes nothing.
        spoofed = client.get(f"{API}/{path}?distributor_id={a.id}", headers={**b.headers, "X-Distributor-ID": str(a.id)})
        assert spoofed.json() == [], path
    for path in (f"products/{product['id']}", f"orders/{order.json()['id']}", f"retailers/{retailer['id']}",
                 f"distributors/{a.id}", f"credit-ledger/retailer/{retailer['id']}/balance"):
        assert client.get(f"{API}/{path}", headers=b.headers).status_code == 404, path
    # B cannot sell A's product to anyone, nor create data in A's name.
    mine = make_retailer(client, b.headers, phone=SHOP)
    assert client.post(f"{API}/orders/", headers=b.headers, json={
        "retailer_id": mine["id"], "items": [{"product_id": product["id"], "quantity": "1"}]}).status_code >= 400
    assert client.post(f"{API}/retailers/", headers=b.headers, json={
        "name": "X", "phone": "9876511111", "distributor_id": str(a.id)}).status_code == 422


@pytest.fixture()
def shop():
    """The n8n fixture asks for one; the test then turns the workflow on for everybody."""
    return SimpleNamespace(did=uuid4())


# --- WhatsApp agent -> distributor -> retailer --------------------------------------------------------

class Kipps:
    """Conversations per agent, as Kipps returns them; template sends are recorded."""

    def __init__(self):
        self.messages, self.down, self.sent, self._id = [], set(), [], 1000

    def say(self, agent, text, phone=SHOP):
        self._id += 1
        self.messages.append((agent, phone, {"id": self._id, "role": "user", "content": text, "images": [],
                                             "created_at": utc_now().isoformat()}))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("template-fields/"):
            return httpx.Response(200, json=[{"name": f"body_{n}", "label": "", "type": "text", "required": True}
                                             for n in range(1, 6)])
        if path.endswith("send-template/"):
            self.sent.append(json.loads(request.content))
            return httpx.Response(200, json={})
        if path.endswith("/agents/"):
            return httpx.Response(200, json=[{"id": a, "name": "x", "template_count": 0} for a in self.agents])
        if request.url.params["agent"] in self.down:
            return httpx.Response(400, json={})
        # Every agent's conversations, whatever was asked: the filter is ours to enforce.
        return httpx.Response(200, json={"count": 1, "next": None, "previous": None, "results": [
            {"phone_number": phone.lstrip("+"), "profile_name": "x", "whatsapp_agent_uuid": str(agent),
             "messages": [m]} for agent, phone, m in self.messages]})


@pytest.fixture()
def kipps_api() -> Kipps:
    return Kipps()


@pytest.fixture()
def kipps_client(kipps_api) -> KippsClient:
    return KippsClient(api_key="k", base_url="https://kipps.test", transport=httpx.MockTransport(kipps_api))


@pytest.fixture()
def poll(session, kipps_client):
    return KippsPoller(kipps_client, session_factory=lambda: nullcontext(session)).run_once


@pytest.fixture()
def two(client, session, business):
    """Two distributors with their own agents, and the same shop as a retailer of both at different prices."""
    made = []
    for price in ("10.00", "12.00"):
        b = business()
        category = client.post(f"{API}/categories/", json={"name": "Biscuits"}, headers=b.headers).json()
        b.product = client.post(f"{API}/products/", headers=b.headers, json={
            "category_id": category["id"], "name": "Parle-G", "sku": "PG", "unit": "packet", "base_price": price}).json()
        client.post(f"{API}/inventory/", headers=b.headers,
                    json={"product_id": b.product["id"], "available_quantity": "100"})
        b.retailer = client.post(f"{API}/retailers/", headers=b.headers, json={
            "name": "Gupta Kirana", "phone": SHOP, "credit_limit": "1000"}).json()
        client.put(f"{API}/notification-settings/", headers=b.headers,
                   json={"quiet_hours_start": None, "quiet_hours_end": None})
        b.agent = uuid4()
        channels.connect(session, b.id, b.agent)
        made.append(b)
    return made


def quotations(session, b) -> list[SalesQuotation]:
    return session.exec(select(SalesQuotation).where(SalesQuotation.distributor_id == b.id)).all()


def orders(session, b) -> list[Order]:
    return session.exec(select(Order).where(Order.distributor_id == b.id)).all()


def test_the_same_shop_is_served_by_the_distributor_it_wrote_to(client, session, two, wa, kipps_api, poll):  # noqa: F811
    a, b = two
    kipps_api.say(b.agent, INQUIRY)
    assert poll().accepted == 1
    drain(session)
    assert quotations(session, a) == []
    [quotation] = quotations(session, b)
    assert quotation.total_amount == 24  # B's price, not A's

    kipps_api.say(a.agent, INQUIRY)
    poll()
    drain(session)
    assert [q.total_amount for q in quotations(session, a)] == [20]

    kipps_api.say(b.agent, "haan")  # accepts B's quotation only
    for _ in range(3):  # Kipps repeats the whole conversation at every poll
        poll()
        drain(session)
    [order] = orders(session, b)
    assert order.status.value == "RECEIVED" and orders(session, a) == []
    assert stock_of(client, b.headers, b.product["id"]) == ("100.000", "0.000")
    assert client.post(f"{API}/orders/{order.id}/confirm", headers=a.headers).status_code == 404
    assert client.post(f"{API}/orders/{order.id}/confirm", headers=b.headers).status_code == 200
    assert stock_of(client, b.headers, b.product["id"])[1] == "2.000"
    assert stock_of(client, a.headers, a.product["id"])[1] == "0.000"


def test_unknown_retailer_creates_no_order_and_is_shown_to_its_distributor(client, session, two, wa, kipps_api, poll):  # noqa: F811
    a, b = two
    stranger = "+919833333333"
    kipps_api.say(a.agent, INQUIRY, phone=stranger)
    kipps_api.say(a.agent, "hello?", phone=stranger)
    poll()
    drain(session)
    assert quotations(session, a) == [] and orders(session, a) == [] and wa.sent == []
    url = f"{API}/distributors/me/whatsapp/unknown-senders"
    [sender] = client.get(url, headers=a.headers).json()
    assert (sender["phone"], sender["message_count"]) == (stranger, 2)
    assert client.get(url, headers=b.headers).json() == []
    make_retailer(client, a.headers, phone="9833333333")
    assert client.get(url, headers=a.headers).json() == []


def test_unmapped_or_disconnected_agent_creates_nothing(session, two, wa, kipps_api, poll):  # noqa: F811
    a, b = two
    channels.disconnect(session, a.id, actor=channels.SYSTEM_ACTOR)
    kipps_api.say(uuid4(), INQUIRY)   # an agent nobody has
    kipps_api.say(a.agent, INQUIRY)   # switched off
    assert poll().accepted == 0
    drain(session)
    for d in two:
        assert quotations(session, d) == [] and orders(session, d) == [] and count(session, WebhookEvent, d.id) == 0


def test_one_unreadable_agent_does_not_stop_the_others(session, two, wa, kipps_api, poll):  # noqa: F811
    a, b = two
    kipps_api.down.add(str(a.agent))
    kipps_api.say(b.agent, INQUIRY)
    with pytest.raises(ProviderError):
        poll()
    assert count(session, WebhookEvent, b.id) == 1


def test_messages_leave_through_the_distributors_own_agent(session, two, kipps_api, kipps_client, poll, monkeypatch):
    a, b = two
    provider = KippsMessagingProvider(kipps_client, agent_uuid=str(uuid4()))
    monkeypatch.setattr(outbound_message_service, "get_messaging_provider", lambda: provider)
    monkeypatch.setattr(settings, "KIPPS_QUOTATION_TEMPLATE", "vs_quotation")
    for d in two:
        kipps_api.say(d.agent, INQUIRY)
    poll()
    drain(session)
    assert {s["agent_uuid"] for s in kipps_api.sent} == {str(a.agent), str(b.agent)}

    kipps_api.say(a.agent, "4 packet Parle-G ka rate batao")
    poll()
    channels.disconnect(session, a.id, actor=channels.SYSTEM_ACTOR)  # before the reply is sent
    drain(session)
    assert len(kipps_api.sent) == 2
    assert "UNSUPPORTED" in {d.status.value for d in session.exec(
        select(OutboundDelivery).where(OutboundDelivery.distributor_id == a.id)).all()}


def test_n8n_acts_for_the_distributor_of_the_quotation(client, session, two, wa, n8n, kipps_api, poll, monkeypatch):  # noqa: F811
    turn_on(monkeypatch, None)  # no single distributor configured
    a, b = two
    for d in two:
        kipps_api.say(d.agent, INQUIRY)
    poll()
    drain(session)
    started = {c[1]["quotation_id"] for c in n8n.calls}
    [qa], [qb] = quotations(session, a), quotations(session, b)
    assert started == {str(qa.id), str(qb.id)}
    assert "distributor_id" not in json.dumps([c[1] for c in n8n.calls])

    sent = client.post(f"{BASE}/{qb.id}/send", headers=A).json()
    assert sent["quotation"]["total_amount"] == "24.00"
    drain(session)
    session.refresh(qa)
    session.refresh(qb)
    assert (qa.status.value, qb.status.value) == ("DRAFT", "SENT")
    # A distributor id from the caller is ignored, and the key is needed for everything.
    assert client.post(f"{BASE}/{qa.id}/send?distributor_id={b.id}", headers=A).json()["quotation"]["total_amount"] == "20.00"
    assert client.post(f"{BASE}/{qa.id}/send", headers=a.headers).status_code == 401
    assert client.get(f"{BASE}/{uuid4()}", headers=A).status_code == 404


# --- managing the connection -------------------------------------------------------------------------

WHATSAPP = f"{API}/distributors/me/whatsapp"


def test_asking_for_a_connection_never_shows_as_connected(client, session, business):
    b = business()
    assert client.get(WHATSAPP, headers=b.headers).json()["status"] == "NOT_CONNECTED"
    r = client.post(f"{WHATSAPP}/request", json={"phone": "9811111111"}, headers=b.headers)
    assert (r.json()["status"], r.json()["phone"], r.json()["sending"]) == ("REQUESTED", "+919811111111", "none")
    assert channels.agent_of(session, b.id) is None and channels.connected(session) == []
    # A distributor cannot link an agent itself.
    assert client.post(f"{WHATSAPP}/request", json={"phone": "9811111111", "agent_uuid": str(uuid4())},
                       headers=b.headers).status_code == 422
    channels.connect(session, b.id, uuid4())
    body = client.get(WHATSAPP, headers=b.headers)
    assert (body.json()["status"], body.json()["phone"]) == ("CONNECTED", "+919811111111")
    assert "agent" not in body.text
    assert code(client.post(f"{WHATSAPP}/request", json={"phone": "9811111111"}, headers=b.headers)) \
        == "WHATSAPP_ALREADY_CONNECTED"
    assert client.post(f"{WHATSAPP}/disconnect", headers=b.headers).json()["status"] == "DISABLED"


def test_an_agent_serves_one_distributor(session, two):
    a, b = two
    with pytest.raises(ConflictError, match="another distributor"):
        channels.connect(session, b.id, a.agent)
    assert channels.agent_of(session, b.id) == b.agent
    channels.disconnect(session, a.id, actor=channels.SYSTEM_ACTOR)
    channels.connect(session, b.id, a.agent)
    assert channels.agent_of(session, b.id) == a.agent
    with pytest.raises(NotFoundError):
        channels.connect(session, uuid4(), uuid4())


def test_the_link_from_the_environment_still_works(session, business, monkeypatch):
    a, b, agent = business(), business(), uuid4()
    monkeypatch.setattr(settings, "KIPPS_POLL_DISTRIBUTOR_ID", a.id)
    monkeypatch.setattr(settings, "KIPPS_WHATSAPP_AGENT_UUID", str(agent))
    assert channels.connected(session) == [(a.id, agent)] and channels.agent_of(session, b.id) is None
    assert channels.view(session, a.id).status == "CONNECTED"
    with pytest.raises(ConflictError):
        channels.connect(session, b.id, agent)
    with pytest.raises(ConflictError):
        channels.request_connection(session, a.id, SHOP, actor=channels.SYSTEM_ACTOR)
    channels.disconnect(session, a.id, actor=channels.SYSTEM_ACTOR)
    assert channels.connected(session) == []
    channels.connect(session, b.id, agent)
    assert channels.connected(session) == [(b.id, agent)]


def test_cli_links_only_agents_of_our_workspace(session, business, kipps_api, kipps_client, monkeypatch, capsys):
    b, agent = business(), uuid4()
    kipps_api.agents = [str(agent)]
    monkeypatch.setattr(KippsClient, "from_settings", classmethod(lambda cls: KippsClient(
        api_key="k", base_url="https://kipps.test", transport=httpx.MockTransport(kipps_api))))
    monkeypatch.setattr(cli, "session_scope", lambda: nullcontext(session))
    with pytest.raises(SystemExit, match="no WhatsApp agent"):
        cli.main(["connect-whatsapp", "--distributor-id", str(b.id), "--agent-uuid", str(uuid4())])
    cli.main(["connect-whatsapp", "--distributor-id", str(b.id), "--agent-uuid", str(agent)])
    assert channels.agent_of(session, b.id) == agent
    cli.main(["whatsapp-channels"])
    assert str(agent) in capsys.readouterr().out
    cli.main(["disconnect-whatsapp", "--distributor-id", str(b.id)])
    assert channels.agent_of(session, b.id) is None
