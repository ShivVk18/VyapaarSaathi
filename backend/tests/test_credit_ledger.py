from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from src.models.credit_ledger import CreditLedger
from tests.conftest import balance_of, make_retailer


URL = "/api/v1/credit-ledger/"


@pytest.fixture()
def retailer(client, headers) -> dict:
    return client.post("/api/v1/retailers/", json={
        "name": "Gupta Stores", "phone": "9000000001", "credit_limit": "5000"}, headers=headers).json()


def entry(client, headers, retailer_id, tx, amount, description="test", **extra):
    return client.post(URL, json={"retailer_id": retailer_id, "transaction_type": tx,
                                  "amount": amount, "description": description, **extra},
                       headers=headers)


def test_create_entry(client, headers, retailer):
    response = entry(client, headers, retailer["id"], "PAYMENT", "250.50", "Cash received")
    assert response.status_code == 201
    body = response.json()
    assert (body["transaction_type"], body["amount"], body["description"]) == (
        "PAYMENT", "250.50", "Cash received")
    assert body["distributor_id"] == headers["X-Distributor-ID"]


def test_balance_is_computed_from_entries(client, headers, retailer):
    rid = retailer["id"]
    assert balance_of(client, headers, rid) == "0.00"

    entry(client, headers, rid, "CREDIT", "1000.00")
    entry(client, headers, rid, "CREDIT", "250.25")
    entry(client, headers, rid, "PAYMENT", "400.00")
    entry(client, headers, rid, "ADJUSTMENT", "-50.25")   # discount
    entry(client, headers, rid, "ADJUSTMENT", "10.00")    # late fee

    body = client.get(f"{URL}retailer/{rid}/balance", headers=headers).json()
    # 1000 + 250.25 - 400 - 50.25 + 10 = 810.00
    assert body == {"retailer_id": rid, "outstanding_balance": "810.00",
                    "credit_limit": "5000.00", "available_credit": "4190.00"}


def test_overpayment_gives_negative_balance(client, headers, retailer):
    entry(client, headers, retailer["id"], "PAYMENT", "100")
    assert balance_of(client, headers, retailer["id"]) == "-100.00"


@pytest.mark.parametrize(
    "tx, amount",
    [("CREDIT", "0"), ("CREDIT", "-5"), ("PAYMENT", "-5"), ("ADJUSTMENT", "0"), ("PAYMENT", "1.001")],
)
def test_invalid_amounts_rejected(client, headers, retailer, tx, amount):
    assert entry(client, headers, retailer["id"], tx, amount).status_code == 422


def test_rejects_client_distributor_id_and_bad_type(client, headers, retailer):
    assert entry(client, headers, retailer["id"], "CREDIT", "1",
                 distributor_id=str(uuid4())).status_code == 422
    assert entry(client, headers, retailer["id"], "REFUND", "1").status_code == 422


def test_other_tenants_retailer_rejected(client, headers, other_headers):
    foreign = make_retailer(client, other_headers)
    response = entry(client, headers, foreign["id"], "PAYMENT", "1")
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "RETAILER_NOT_FOUND"
    assert client.get(f"{URL}retailer/{foreign['id']}", headers=headers).status_code == 404
    assert client.get(f"{URL}retailer/{foreign['id']}/balance", headers=headers).status_code == 404


def test_order_link_must_match_retailer(client, headers, world, retailer):
    order = client.post("/api/v1/orders/", json={"retailer_id": world.retailer["id"]}, headers=headers).json()

    ok = entry(client, headers, world.retailer["id"], "PAYMENT", "1", order_id=order["id"])
    assert ok.status_code == 201

    mismatch = entry(client, headers, retailer["id"], "PAYMENT", "1", order_id=order["id"])
    assert mismatch.json()["detail"]["code"] == "ORDER_RETAILER_MISMATCH"

    missing = entry(client, headers, retailer["id"], "PAYMENT", "1", order_id=str(uuid4()))
    assert missing.json()["detail"]["code"] == "ORDER_NOT_FOUND"


def test_list_entries_with_filters_and_pagination(client, headers, retailer):
    rid = retailer["id"]
    for i, tx in enumerate(["CREDIT", "PAYMENT", "CREDIT"]):
        entry(client, headers, rid, tx, "10", f"e{i}")

    url = f"{URL}retailer/{rid}"
    names = lambda r: [e["description"] for e in r.json()]  # noqa: E731
    assert names(client.get(url, headers=headers)) == ["e0", "e1", "e2"]
    assert names(client.get(url, params={"skip": 1, "limit": 1}, headers=headers)) == ["e1"]
    assert names(client.get(url, params={"transaction_type": "CREDIT"}, headers=headers)) == ["e0", "e2"]

    now = datetime.now(timezone.utc)
    future = (now + timedelta(hours=1)).isoformat()
    assert len(client.get(url, params={"created_from": (now - timedelta(hours=1)).isoformat(),
                                       "created_to": future}, headers=headers).json()) == 3
    assert client.get(url, params={"created_from": future}, headers=headers).json() == []


def test_ledger_has_no_update_or_delete_endpoints(client, headers, retailer):
    created = entry(client, headers, retailer["id"], "CREDIT", "10").json()
    for method in ("patch", "put", "delete"):
        response = getattr(client, method)(f"{URL}{created['id']}", headers=headers)
        assert response.status_code in (404, 405)


@pytest.mark.parametrize("statement", [
    "UPDATE credit_ledger SET amount = 1 WHERE id = :id",
    "DELETE FROM credit_ledger WHERE id = :id",
])
def test_database_rejects_ledger_modification(client, session, headers, retailer, statement):
    created = entry(client, headers, retailer["id"], "CREDIT", "10").json()
    with pytest.raises(DBAPIError, match="immutable"):
        with session.begin_nested():
            session.execute(text(statement), {"id": UUID(created["id"])})
    assert session.get(CreditLedger, UUID(created["id"])).amount == 10
