from uuid import uuid4

import pytest

from src.models.user import UserRole
from tests.conftest import auth_headers, balance_of, make_user, stock_of


URL = "/api/v1/approvals/"
ORDERS = "/api/v1/orders/"


def code(response) -> str:
    return response.json()["detail"]["code"]


@pytest.fixture()
def over_limit_order(client, headers, world) -> dict:
    """A RECEIVED order (total 450) for a retailer already at 9,700 of 10,000."""
    client.post("/api/v1/credit-ledger/", json={
        "retailer_id": world.retailer["id"], "transaction_type": "CREDIT",
        "amount": "9700", "description": "Opening balance"}, headers=headers)
    response = client.post(ORDERS, json={
        "retailer_id": world.retailer["id"],
        "items": [{"product_id": world.cola["id"], "quantity": "10"},
                  {"product_id": world.chips["id"], "quantity": "5"}],
    }, headers=headers)
    order = response.json()
    assert code(client.post(f"{ORDERS}{order['id']}/confirm", headers=headers)) == "CREDIT_LIMIT_EXCEEDED"
    return order


def request(client, headers, order_id, reason="Regular customer, pays weekly"):
    return client.post(URL, json={"order_id": order_id, "reason": reason}, headers=headers)


def order_status(client, headers, order_id) -> str:
    return client.get(f"{ORDERS}{order_id}", headers=headers).json()["status"]


def test_request_approval(client, staff_headers, over_limit_order):
    response = request(client, staff_headers, over_limit_order["id"])
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "PENDING"
    assert body["requested_by"] == staff_headers["X-User-ID"]
    assert body["approved_by"] is None
    assert order_status(client, staff_headers, over_limit_order["id"]) == "PENDING_APPROVAL"


def test_request_requires_authentication(client, headers, over_limit_order):
    assert request(client, {}, over_limit_order["id"]).status_code == 401
    bad = {"Authorization": "Bearer not-a-jwt"}
    assert request(client, bad, over_limit_order["id"]).status_code == 401


def test_user_of_other_distributor_rejected(client, session, other_headers, over_limit_order):
    foreign_user = make_user(session, other_headers["X-Distributor-ID"], UserRole.OWNER)
    # Claims the order's distributor in a header, but the token says otherwise.
    spoofed = {**auth_headers(session, foreign_user), "X-Distributor-ID": over_limit_order["distributor_id"]}
    response = request(client, spoofed, over_limit_order["id"])
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "ORDER_NOT_FOUND"


def test_request_rejects_client_requested_by(client, staff_headers, over_limit_order):
    response = client.post(URL, json={"order_id": over_limit_order["id"], "reason": "x",
                                      "requested_by": str(uuid4())}, headers=staff_headers)
    assert response.status_code == 422


def test_duplicate_request_rejected(client, staff_headers, over_limit_order):
    request(client, staff_headers, over_limit_order["id"])
    response = request(client, staff_headers, over_limit_order["id"])
    assert response.status_code == 409
    assert code(response) == "INVALID_STATUS_TRANSITION"


def test_request_for_other_tenants_order_rejected(client, session, other_headers, over_limit_order):
    other_staff = make_user(session, other_headers["X-Distributor-ID"], UserRole.STAFF)
    response = request(client, auth_headers(session, other_staff), over_limit_order["id"])
    assert response.status_code == 422
    assert code(response) == "ORDER_NOT_FOUND"


def test_approve_confirms_order_bypassing_credit_limit(client, owner_headers, staff_headers, world, over_limit_order):
    approval = request(client, staff_headers, over_limit_order["id"]).json()

    response = client.post(f"{URL}{approval['id']}/approve", headers=owner_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "APPROVED"
    assert body["approved_by"] == owner_headers["X-User-ID"]

    assert order_status(client, owner_headers, over_limit_order["id"]) == "CONFIRMED"
    assert stock_of(client, owner_headers, world.cola["id"]) == ("90.000", "10.000")
    assert balance_of(client, owner_headers, world.retailer["id"]) == "10150.00"


def test_staff_cannot_approve_or_reject(client, staff_headers, over_limit_order):
    approval = request(client, staff_headers, over_limit_order["id"]).json()
    for action in ("approve", "reject"):
        response = client.post(f"{URL}{approval['id']}/{action}", headers=staff_headers)
        assert response.status_code == 403
        assert code(response) == "PERMISSION_DENIED"
    assert order_status(client, staff_headers, over_limit_order["id"]) == "PENDING_APPROVAL"


def test_reject_rejects_order(client, owner_headers, staff_headers, world, over_limit_order):
    approval = request(client, staff_headers, over_limit_order["id"]).json()

    response = client.post(f"{URL}{approval['id']}/reject", headers=owner_headers)
    assert response.status_code == 200
    assert response.json()["status"] == "REJECTED"
    assert response.json()["approved_by"] == owner_headers["X-User-ID"]

    assert order_status(client, owner_headers, over_limit_order["id"]) == "REJECTED"
    assert stock_of(client, owner_headers, world.cola["id"]) == ("100.000", "0.000")
    assert balance_of(client, owner_headers, world.retailer["id"]) == "9700.00"


def test_decision_cannot_be_repeated(client, owner_headers, staff_headers, over_limit_order):
    approval = request(client, staff_headers, over_limit_order["id"]).json()
    client.post(f"{URL}{approval['id']}/approve", headers=owner_headers)

    for action in ("approve", "reject"):
        response = client.post(f"{URL}{approval['id']}/{action}", headers=owner_headers)
        assert response.status_code == 409
        assert code(response) == "APPROVAL_ALREADY_DECIDED"


def test_approval_still_requires_stock(client, owner_headers, staff_headers, world, over_limit_order):
    approval = request(client, staff_headers, over_limit_order["id"]).json()
    # Stock is sold elsewhere while the request waits.
    inv = client.get(f"/api/v1/inventory/product/{world.chips['id']}", headers=owner_headers).json()
    client.post(f"/api/v1/inventory/{inv['id']}/adjust",
                json={"quantity_delta": "-48", "reason": "Damaged"}, headers=owner_headers)

    response = client.post(f"{URL}{approval['id']}/approve", headers=owner_headers)
    assert response.status_code == 409
    assert code(response) == "INSUFFICIENT_STOCK"

    # Rolled back: approval still pending, order still waiting, nothing reserved.
    pending = client.get(f"{URL}{approval['id']}", headers=owner_headers).json()
    assert pending["status"] == "PENDING"
    assert order_status(client, owner_headers, over_limit_order["id"]) == "PENDING_APPROVAL"
    assert stock_of(client, owner_headers, world.cola["id"]) == ("100.000", "0.000")


def test_pending_order_cannot_be_confirmed_or_cancelled_directly(client, staff_headers, over_limit_order):
    request(client, staff_headers, over_limit_order["id"])
    oid = over_limit_order["id"]
    assert code(client.post(f"{ORDERS}{oid}/confirm", headers=staff_headers)) == "INVALID_STATUS_TRANSITION"
    assert code(client.post(f"{ORDERS}{oid}/cancel", headers=staff_headers)) == "APPROVAL_PENDING"


def test_list_pending_approvals(client, owner_headers, staff_headers, world, over_limit_order):
    first = request(client, staff_headers, over_limit_order["id"]).json()
    second_order = client.post(ORDERS, json={
        "retailer_id": world.retailer["id"],
        "items": [{"product_id": world.chips["id"], "quantity": "1"}]}, headers=staff_headers).json()
    second = request(client, staff_headers, second_order["id"]).json()
    client.post(f"{URL}{first['id']}/reject", headers=owner_headers)

    pending = client.get(URL, headers=staff_headers).json()
    assert [a["id"] for a in pending] == [second["id"]]

    rejected = client.get(URL, params={"status": "REJECTED"}, headers=staff_headers).json()
    assert [a["id"] for a in rejected] == [first["id"]]


def test_get_other_tenants_approval_is_404(client, session, staff_headers, other_headers, over_limit_order):
    approval = request(client, staff_headers, over_limit_order["id"]).json()
    other_owner = make_user(session, other_headers["X-Distributor-ID"], UserRole.OWNER)
    foreign = auth_headers(session, other_owner)
    assert client.get(f"{URL}{approval['id']}", headers=foreign).status_code == 404
    assert client.post(f"{URL}{approval['id']}/approve", headers=foreign).status_code == 404
