"""
Kipps.AI voice agent endpoints (/api/v1/voice): the key decides the
distributor, the caller's number the retailer; prices come from the database;
accepting creates a RECEIVED order through the same path as WhatsApp.
"""

from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from sqlmodel import select

from src import cli
from src.core.config import settings
from src.core.request_context import SYSTEM_ACTOR
from src.models.base import utc_now
from src.models.notification import NotificationLanguage
from src.models.order import Order, OrderStatus
from src.models.quotation import QuotationFollowUp, QuotationStatus, SalesQuotation
from src.models.retailer import Retailer
from src.models.voice_key import VoiceKey
from src.services import voice_service
from src.webhooks.rate_limit import limiter
from tests.test_sales_conversion import API, PHONE, drain, shop, wa  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def rules_only(monkeypatch):
    monkeypatch.setattr(settings, "AI_LLM_PROVIDER", "none")
    limiter.reset()


@pytest.fixture()
def key(session, shop) -> str:
    return voice_service.issue_key(session, shop.did, actor=SYSTEM_ACTOR)


def call(client, key, path, **body):
    r = client.post(f"{API}/voice/{path}", json=body, headers={"X-Voice-Key": key} if key else {})
    assert r.status_code == 200, r.text
    return r.json()


def quotations(session, did) -> list[SalesQuotation]:
    session.expire_all()
    return list(session.exec(select(SalesQuotation).where(SalesQuotation.distributor_id == did)
                             .order_by(SalesQuotation.created_at)).all())


# --- the key -------------------------------------------------------------------------

@pytest.mark.parametrize("header", [None, "", "vsv_wrong", "not-a-voice-key"])
def test_no_valid_key_is_refused(client, session, shop, key, header):
    headers = {"X-Voice-Key": header} if header is not None else {}
    r = client.post(f"{API}/voice/quote", json={"phone": PHONE, "order": "10 coke"}, headers=headers)
    assert r.status_code == 401
    assert quotations(session, shop.did) == []


def test_key_is_stored_only_as_a_digest_and_a_new_key_replaces_the_old(client, session, shop, key):
    row = session.exec(select(VoiceKey).where(VoiceKey.distributor_id == shop.did)).one()
    assert key.startswith("vsv_") and key not in row.key_hash and row.key_hint == key[-4:]

    new = voice_service.issue_key(session, shop.did, actor=SYSTEM_ACTOR)
    assert client.post(f"{API}/voice/quote", json={"phone": PHONE, "order": "1 coke"},
                       headers={"X-Voice-Key": key}).status_code == 401
    assert call(client, new, "quote", phone=PHONE, order="1 coke")["ok"]
    session.expire_all()
    assert session.exec(select(VoiceKey).where(VoiceKey.distributor_id == shop.did)).one().last_used_at is not None

    assert voice_service.revoke_key(session, shop.did, actor=SYSTEM_ACTOR)
    assert client.post(f"{API}/voice/quote", json={"phone": PHONE, "order": "1 coke"},
                       headers={"X-Voice-Key": new}).status_code == 401


def test_user_tokens_do_not_open_the_voice_endpoints(client, shop, headers):
    r = client.post(f"{API}/voice/quote", json={"phone": PHONE, "order": "1 coke"}, headers=headers)
    assert r.status_code == 401


def test_cli_prints_a_working_key(client, session, shop, monkeypatch, capsys):
    from contextlib import nullcontext
    monkeypatch.setattr(cli, "session_scope", lambda: nullcontext(session))
    cli.main(["voice-key", "--distributor-id", str(shop.did)])
    printed = capsys.readouterr().out
    key = printed.split("X-Voice-Key: ", 1)[1].split()[0]
    assert call(client, key, "quote", phone=PHONE, order="1 coke")["ok"]

    cli.main(["voice-key", "--distributor-id", str(shop.did), "--revoke"])
    assert "revoked" in capsys.readouterr().out
    assert client.post(f"{API}/voice/quote", json={"phone": PHONE, "order": "1 coke"},
                       headers={"X-Voice-Key": key}).status_code == 401


# --- quoting -------------------------------------------------------------------------------

def test_quote_uses_the_retailers_prices_and_is_read_out_as_sent(client, session, shop, key):
    body = call(client, key, "quote", phone=PHONE, order="10 coke aur 5 thums up")
    assert body["ok"] and body["status"] == "QUOTED"
    # Coke at this retailer's price 230, Thums Up at base 250.
    assert Decimal(body["total_amount"]) == Decimal("3550.00")
    assert [(i["product"], Decimal(i["quantity"]), Decimal(i["unit_price"])) for i in body["items"]] == [
        ("Coca-Cola 250ml", 10, Decimal("230.00")), ("Thums Up 250ml", 5, Decimal("250.00"))]
    assert "3550 rupaye" in body["say"] and "230 rupaye" in body["say"]

    [quotation] = quotations(session, shop.did)
    assert quotation.quotation_number == body["quotation_number"]
    assert quotation.status == QuotationStatus.SENT and quotation.sent_at is not None
    assert quotation.notes == voice_service.NOTE and quotation.draft_id is None
    assert str(int(quotation.quotation_number.split("-")[1])) in body["say"]  # the short number


def test_a_voice_quotation_gets_the_usual_whatsapp_follow_up(client, session, shop, key, wa):
    call(client, key, "quote", phone=PHONE, order="10 coke")
    drain(session)
    [quotation] = quotations(session, shop.did)
    assert session.exec(select(QuotationFollowUp).where(QuotationFollowUp.quotation_id == quotation.id)).first()


def test_a_caller_who_is_not_a_retailer_gets_nothing(client, session, shop, key):
    body = call(client, key, "quote", phone="+919811111111", order="10 coke")
    assert body == {**body, "ok": False, "status": "UNKNOWN_CALLER", "quotation_number": None, "items": []}
    assert quotations(session, shop.did) == []


@pytest.mark.parametrize("order, expected", [
    ("coke ka rate batao", "kitna chahiye"),          # no quantity
    ("5 biscuit", "nahi mila"),                       # not sold here
    ("2 sprite", "kaunsa chahiye"),                   # Sprite 1L or 2L
    ("haan", "Kaunsa saman"),                         # no product at all
])
def test_missing_details_are_asked_for_and_nothing_is_issued(client, session, shop, key, order, expected):
    body = call(client, key, "quote", phone=PHONE, order=order)
    assert not body["ok"] and body["status"] == "NEEDS_DETAILS" and expected in body["say"]
    assert quotations(session, shop.did) == []


def test_more_than_the_stock_is_not_quoted(client, session, shop, key):
    body = call(client, key, "quote", phone=PHONE, order="500 coke")
    assert body["status"] == "OUT_OF_STOCK" and "sirf 100 peti" in body["say"]
    assert quotations(session, shop.did) == []


def test_the_answer_is_in_the_retailers_language(client, session, shop, key):
    retailer = session.get(Retailer, UUID(shop.retailer["id"]))
    retailer.preferred_language = NotificationLanguage.EN
    session.add(retailer)
    session.commit()
    body = call(client, key, "quote", phone=PHONE, order="10 coke")
    assert "Total 2300 rupees" in body["say"] and "Shall I place the order?" in body["say"]


def test_spoken_amounts():
    assert voice_service.spoken_amount(Decimal("350"), NotificationLanguage.HINGLISH) == "350 rupaye"
    assert voice_service.spoken_amount(Decimal("350.5"), NotificationLanguage.EN) == "350 rupees 50 paise"
    assert voice_service.spoken_amount(Decimal("12.05"), NotificationLanguage.HI) == "12 रुपये 5 पैसे"


# --- accepting -----------------------------------------------------------------------------

def test_yes_creates_a_received_order_for_staff_to_confirm(client, session, shop, key, wa):
    quoted = call(client, key, "quote", phone=PHONE, order="10 coke")
    short = str(int(quoted["quotation_number"].split("-")[1]))
    body = call(client, key, "accept", phone=PHONE, quotation_number=short)
    assert body["ok"] and body["status"] == "ACCEPTED" and "note ho gaya" in body["say"]
    drain(session)

    [quotation] = quotations(session, shop.did)
    assert quotation.status == QuotationStatus.CONVERTED
    order = session.get(Order, quotation.converted_order_id)
    assert order.status == OrderStatus.RECEIVED and order.total_amount == Decimal("2300.00")

    again = call(client, key, "accept", phone=PHONE, quotation_number=quoted["quotation_number"])
    assert again["status"] == "ACCEPTED"
    drain(session)
    assert len(session.exec(select(Order).where(Order.distributor_id == shop.did)).all()) == 1


def test_an_expired_quotation_cannot_be_accepted(client, session, shop, key):
    quoted = call(client, key, "quote", phone=PHONE, order="10 coke")
    [quotation] = quotations(session, shop.did)
    quotation.valid_until = utc_now() - timedelta(minutes=1)
    session.add(quotation)
    session.commit()
    body = call(client, key, "accept", phone=PHONE, quotation_number=quoted["quotation_number"])
    assert body["status"] == "QUOTATION_EXPIRED" and "validity khatam" in body["say"]
    assert quotations(session, shop.did)[0].status == QuotationStatus.EXPIRED


@pytest.mark.parametrize("number", ["999", "abc", ""])
def test_an_unknown_number_is_not_accepted(client, shop, key, number):
    call(client, key, "quote", phone=PHONE, order="10 coke")
    r = client.post(f"{API}/voice/accept", json={"phone": PHONE, "quotation_number": number},
                    headers={"X-Voice-Key": key})
    if number:
        assert r.json()["status"] == "QUOTATION_NOT_FOUND"
    else:
        assert r.status_code == 422


def test_another_retailer_cannot_accept_my_quotation(client, session, shop, key, headers):
    other = client.post(f"{API}/retailers/", json={"name": "Other", "phone": "9833333333"}, headers=headers)
    assert other.status_code == 201
    quoted = call(client, key, "quote", phone=PHONE, order="10 coke")
    body = call(client, key, "accept", phone="+919833333333", quotation_number=quoted["quotation_number"])
    assert body["status"] == "QUOTATION_NOT_FOUND"
    assert quotations(session, shop.did)[0].status == QuotationStatus.SENT


def test_another_distributors_key_sees_neither_my_retailer_nor_my_quotations(
        client, session, shop, key, other_headers):
    other_did = UUID(other_headers["X-Distributor-ID"])
    other_key = voice_service.issue_key(session, other_did, actor=SYSTEM_ACTOR)
    quoted = call(client, key, "quote", phone=PHONE, order="10 coke")

    assert call(client, other_key, "quote", phone=PHONE, order="10 coke")["status"] == "UNKNOWN_CALLER"
    # The same phone is also the other distributor's retailer: still not my quotation, and not my catalogue.
    assert client.post(f"{API}/retailers/", json={"name": "Gupta", "phone": PHONE[3:]},
                       headers=other_headers).status_code == 201
    assert call(client, other_key, "accept", phone=PHONE,
                quotation_number=quoted["quotation_number"])["status"] == "QUOTATION_NOT_FOUND"
    assert call(client, other_key, "quote", phone=PHONE, order="10 coke")["status"] == "NEEDS_DETAILS"
    assert quotations(session, other_did) == []
    assert quotations(session, shop.did)[0].status == QuotationStatus.SENT
