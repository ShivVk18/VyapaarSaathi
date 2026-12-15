from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.conftest import (
    balance_of,
    make_product,
    make_retailer,
    make_stocked_product,
    stock_of,
)


URL = "/api/v1/orders/"


def order_body(world, cola_qty="10", chips_qty="5", **extra) -> dict:
    items = []
    if cola_qty:
        items.append({"product_id": world.cola["id"], "quantity": cola_qty})
    if chips_qty:
        items.append({"product_id": world.chips["id"], "quantity": chips_qty})
    return {"retailer_id": world.retailer["id"], "items": items, **extra}


def create(client: TestClient, headers: dict, body: dict) -> dict:
    response = client.post(URL, json=body, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def confirm(client, headers, order_id):
    return client.post(f"{URL}{order_id}/confirm", headers=headers)


def set_status(client, headers, order_id, status):
    return client.post(f"{URL}{order_id}/status", json={"status": status}, headers=headers)


def code(response) -> str:
    return response.json()["detail"]["code"]


def movements(client, headers, order_id) -> list[tuple[str, str, str]]:
    rows = client.get(
        "/api/v1/stock-movements/", params={"order_id": order_id}, headers=headers
    ).json()
    return [(m["movement_type"], m["product_id"], m["quantity"]) for m in rows]


def ledger(client, headers, retailer_id) -> list[tuple[str, str]]:
    rows = client.get(
        f"/api/v1/credit-ledger/retailer/{retailer_id}", headers=headers
    ).json()
    return [(e["transaction_type"], e["amount"]) for e in rows]


# --- creation and pricing ----------------------------------------------------

def test_create_order_with_server_side_pricing(client, headers, world):
    order = create(client, headers, order_body(world, "10", "5", notes="Deliver by noon"))

    assert order["status"] == "RECEIVED"
    assert order["order_number"] == "ORD-000001"
    assert order["distributor_id"] == headers["X-Distributor-ID"]
    assert order["notes"] == "Deliver by noon"

    items = {i["product_id"]: i for i in order["items"]}
    cola, chips = items[world.cola["id"]], items[world.chips["id"]]

    # Retailer-specific price for cola, base price fallback for chips.
    assert (cola["unit_price"], cola["subtotal"]) == ("35.00", "350.00")
    assert (chips["unit_price"], chips["subtotal"]) == ("20.00", "100.00")
    assert cola["product_name_snapshot"] == "Product COLA"
    assert order["total_amount"] == "450.00"


def test_order_numbers_are_sequential_per_distributor(client, headers, other_headers, world):
    assert create(client, headers, order_body(world))["order_number"] == "ORD-000001"
    assert create(client, headers, order_body(world))["order_number"] == "ORD-000002"

    other_retailer = make_retailer(client, other_headers)
    other = create(client, other_headers, {"retailer_id": other_retailer["id"]})
    assert other["order_number"] == "ORD-000001"


def test_fractional_quantity_rounds_subtotal_half_up(client, headers, world):
    order = create(client, headers, order_body(world, cola_qty="0.333", chips_qty=None))
    # 0.333 x 35.00 = 11.655 -> 11.66
    assert order["items"][0]["subtotal"] == "11.66"
    assert order["total_amount"] == "11.66"


@pytest.mark.parametrize(
    "extra",
    [
        {"total_amount": "1.00"},
        {"status": "CONFIRMED"},
        {"distributor_id": str(uuid4())},
        {"order_number": "X"},
    ],
)
def test_create_rejects_client_controlled_fields(client, headers, world, extra):
    response = client.post(URL, json=order_body(world, **extra), headers=headers)
    assert response.status_code == 422


def test_create_rejects_client_item_prices(client, headers, world):
    body = order_body(world, chips_qty=None)
    body["items"][0]["unit_price"] = "0.01"
    assert client.post(URL, json=body, headers=headers).status_code == 422


@pytest.mark.parametrize("qty", ["0", "-1", "1.0001"])
def test_create_rejects_invalid_quantity(client, headers, world, qty):
    response = client.post(URL, json=order_body(world, cola_qty=qty, chips_qty=None), headers=headers)
    assert response.status_code == 422


def test_create_rejects_duplicate_products(client, headers, world):
    body = order_body(world, chips_qty=None)
    body["items"].append(dict(body["items"][0]))
    response = client.post(URL, json=body, headers=headers)
    assert response.status_code == 422
    assert code(response) == "DUPLICATE_PRODUCT"


def test_create_with_other_tenants_retailer_rejected(client, headers, other_headers, world):
    foreign = make_retailer(client, other_headers)
    response = client.post(URL, json={"retailer_id": foreign["id"]}, headers=headers)
    assert response.status_code == 422
    assert code(response) == "RETAILER_NOT_FOUND"


def test_create_with_other_tenants_product_rejected(client, headers, other_headers, world):
    foreign = make_product(client, other_headers, sku="FOREIGN")
    body = {"retailer_id": world.retailer["id"],
            "items": [{"product_id": foreign["id"], "quantity": "1"}]}
    response = client.post(URL, json=body, headers=headers)
    assert response.status_code == 422
    assert code(response) == "PRODUCT_NOT_FOUND"
    # Nothing was created.
    assert client.get(URL, headers=headers).json() == []


def test_create_with_inactive_retailer_or_product_rejected(client, headers, world):
    client.delete(f"/api/v1/products/{world.chips['id']}", headers=headers)
    response = client.post(URL, json=order_body(world), headers=headers)
    assert code(response) == "PRODUCT_INACTIVE"

    client.delete(f"/api/v1/retailers/{world.retailer['id']}", headers=headers)
    response = client.post(URL, json=order_body(world, chips_qty=None), headers=headers)
    assert code(response) == "RETAILER_INACTIVE"


# --- idempotency ----------------------------------------------------------------

def test_idempotent_create_returns_original_order(client, headers, world):
    key = {"Idempotency-Key": "whatsapp-msg-123"}
    first = client.post(URL, json=order_body(world), headers={**headers, **key})
    second = client.post(URL, json=order_body(world), headers={**headers, **key})

    assert first.status_code == 201
    assert second.status_code == 200
    assert second.headers["Idempotent-Replayed"] == "true"
    assert second.json() == first.json()
    assert len(client.get(URL, headers=headers).json()) == 1


def test_idempotency_key_reuse_with_different_body_rejected(client, headers, world):
    key = {"Idempotency-Key": "k-1"}
    create(client, {**headers, **key}, order_body(world, cola_qty="10"))
    response = client.post(URL, json=order_body(world, cola_qty="11"), headers={**headers, **key})
    assert response.status_code == 422
    assert code(response) == "IDEMPOTENCY_KEY_REUSED"


def test_same_idempotency_key_is_independent_per_distributor(client, headers, other_headers, world):
    key = {"Idempotency-Key": "shared-key"}
    create(client, {**headers, **key}, order_body(world))
    other_retailer = make_retailer(client, other_headers)
    response = client.post(
        URL, json={"retailer_id": other_retailer["id"]}, headers={**other_headers, **key}
    )
    assert response.status_code == 201


# --- items ----------------------------------------------------------------------

def test_add_update_remove_items_recalculate_total(client, headers, world):
    order = create(client, headers, order_body(world, cola_qty="2", chips_qty=None))
    oid = order["id"]
    assert order["total_amount"] == "70.00"

    added = client.post(f"{URL}{oid}/items",
                        json={"product_id": world.chips["id"], "quantity": "3"}, headers=headers)
    assert added.status_code == 201
    assert added.json()["subtotal"] == "60.00"
    assert client.get(f"{URL}{oid}", headers=headers).json()["total_amount"] == "130.00"

    updated = client.patch(f"{URL}{oid}/items/{added.json()['id']}",
                           json={"quantity": "4"}, headers=headers)
    assert updated.json()["subtotal"] == "80.00"
    assert client.get(f"{URL}{oid}", headers=headers).json()["total_amount"] == "150.00"

    removed = client.delete(f"{URL}{oid}/items/{added.json()['id']}", headers=headers)
    assert removed.status_code == 204
    assert client.get(f"{URL}{oid}", headers=headers).json()["total_amount"] == "70.00"
    assert len(client.get(f"{URL}{oid}/items", headers=headers).json()) == 1


def test_item_price_is_snapshotted(client, headers, world):
    order = create(client, headers, order_body(world, cola_qty=None, chips_qty="1"))
    client.patch(f"/api/v1/products/{world.chips['id']}", json={"base_price": "99"}, headers=headers)
    client.patch(f"/api/v1/products/{world.chips['id']}", json={"name": "Renamed"}, headers=headers)

    item = client.get(f"{URL}{order['id']}/items", headers=headers).json()[0]
    assert (item["unit_price"], item["product_name_snapshot"]) == ("20.00", "Product CHIPS")

    # Changing quantity keeps the snapshot price.
    updated = client.patch(f"{URL}{order['id']}/items/{item['id']}",
                           json={"quantity": "2"}, headers=headers)
    assert updated.json()["subtotal"] == "40.00"


def test_add_duplicate_item_conflicts(client, headers, world):
    order = create(client, headers, order_body(world, chips_qty=None))
    response = client.post(f"{URL}{order['id']}/items",
                           json={"product_id": world.cola["id"], "quantity": "1"}, headers=headers)
    assert response.status_code == 409
    assert code(response) == "ITEM_ALREADY_EXISTS"


def test_add_item_rejects_other_tenants_product_and_client_price(client, headers, other_headers, world):
    order = create(client, headers, order_body(world, chips_qty=None))
    foreign = make_product(client, other_headers, sku="FOREIGN")
    response = client.post(f"{URL}{order['id']}/items",
                           json={"product_id": foreign["id"], "quantity": "1"}, headers=headers)
    assert code(response) == "PRODUCT_NOT_FOUND"

    response = client.post(f"{URL}{order['id']}/items",
                           json={"product_id": world.chips["id"], "quantity": "1",
                                 "unit_price": "0"}, headers=headers)
    assert response.status_code == 422


def test_item_of_other_order_is_404(client, headers, world):
    a = create(client, headers, order_body(world, chips_qty=None))
    b = create(client, headers, order_body(world, chips_qty=None))
    item_of_a = a["items"][0]["id"]
    response = client.patch(f"{URL}{b['id']}/items/{item_of_a}", json={"quantity": "1"}, headers=headers)
    assert response.status_code == 404


# --- confirmation -------------------------------------------------------------

def test_confirm_reserves_stock_posts_credit_and_confirms(client, headers, world):
    order = create(client, headers, order_body(world, "10", "5"))

    response = confirm(client, headers, order["id"])
    assert response.status_code == 200
    assert response.json()["status"] == "CONFIRMED"

    assert stock_of(client, headers, world.cola["id"]) == ("90.000", "10.000")
    assert stock_of(client, headers, world.chips["id"]) == ("45.000", "5.000")
    assert sorted(movements(client, headers, order["id"])) == sorted([
        ("RESERVED", world.cola["id"], "10.000"),
        ("RESERVED", world.chips["id"], "5.000"),
    ])
    assert ledger(client, headers, world.retailer["id"]) == [("CREDIT", "450.00")]
    assert balance_of(client, headers, world.retailer["id"]) == "450.00"


def test_duplicate_confirmation_rejected_without_side_effects(client, headers, world):
    order = create(client, headers, order_body(world))
    assert confirm(client, headers, order["id"]).status_code == 200

    response = confirm(client, headers, order["id"])
    assert response.status_code == 409
    assert code(response) == "ORDER_ALREADY_CONFIRMED"

    # Still only one reservation and one credit entry.
    assert stock_of(client, headers, world.cola["id"]) == ("90.000", "10.000")
    assert len(ledger(client, headers, world.retailer["id"])) == 1
    assert len(movements(client, headers, order["id"])) == 2


def test_insufficient_stock_rolls_back_everything(client, headers, world):
    order = create(client, headers, order_body(world, cola_qty="10", chips_qty="50.001"))

    response = confirm(client, headers, order["id"])
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "INSUFFICIENT_STOCK"
    assert detail["shortages"] == [{
        "product_id": world.chips["id"],
        "product_name": "Product CHIPS",
        "requested": "50.001",
        "available": "50.000",
    }]

    # Cola had enough stock but was not reserved either: all or nothing.
    assert stock_of(client, headers, world.cola["id"]) == ("100.000", "0.000")
    assert movements(client, headers, order["id"]) == []
    assert ledger(client, headers, world.retailer["id"]) == []
    assert client.get(f"{URL}{order['id']}", headers=headers).json()["status"] == "RECEIVED"


def test_product_without_inventory_counts_as_no_stock(client, headers, world):
    unstocked = make_stocked_product(client, headers, "NOSTOCK", "5.00", "0")
    order = create(client, headers, {"retailer_id": world.retailer["id"],
                                     "items": [{"product_id": unstocked["id"], "quantity": "1"}]})
    response = confirm(client, headers, order["id"])
    assert code(response) == "INSUFFICIENT_STOCK"
    assert response.json()["detail"]["shortages"][0]["available"] == "0"


def test_credit_limit_exceeded_rolls_back(client, headers, world):
    # Existing balance 9,700 + order 450 > limit 10,000.
    client.post("/api/v1/credit-ledger/", json={
        "retailer_id": world.retailer["id"], "transaction_type": "CREDIT",
        "amount": "9700", "description": "Opening balance"}, headers=headers)
    order = create(client, headers, order_body(world, "10", "5"))

    response = confirm(client, headers, order["id"])
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "CREDIT_LIMIT_EXCEEDED"
    assert (detail["outstanding_balance"], detail["order_total"], detail["credit_limit"]) == (
        "9700.00", "450.00", "10000.00")

    assert stock_of(client, headers, world.cola["id"]) == ("100.000", "0.000")
    assert balance_of(client, headers, world.retailer["id"]) == "9700.00"
    assert client.get(f"{URL}{order['id']}", headers=headers).json()["status"] == "RECEIVED"


def test_credit_limit_exactly_reached_is_allowed(client, headers, world):
    client.post("/api/v1/credit-ledger/", json={
        "retailer_id": world.retailer["id"], "transaction_type": "CREDIT",
        "amount": "9550", "description": "Opening balance"}, headers=headers)
    order = create(client, headers, order_body(world, "10", "5"))  # 450
    assert confirm(client, headers, order["id"]).status_code == 200
    assert balance_of(client, headers, world.retailer["id"]) == "10000.00"


def test_payment_restores_credit_headroom(client, headers, world):
    for tx, amount in (("CREDIT", "9700"), ("PAYMENT", "500")):
        client.post("/api/v1/credit-ledger/", json={
            "retailer_id": world.retailer["id"], "transaction_type": tx,
            "amount": amount, "description": tx}, headers=headers)
    order = create(client, headers, order_body(world, "10", "5"))  # 9,200 + 450 <= 10,000
    assert confirm(client, headers, order["id"]).status_code == 200


def test_confirm_empty_order_rejected(client, headers, world):
    order = create(client, headers, {"retailer_id": world.retailer["id"]})
    response = confirm(client, headers, order["id"])
    assert response.status_code == 422
    assert code(response) == "ORDER_HAS_NO_ITEMS"


def test_confirm_fails_if_product_deactivated_after_ordering(client, headers, world):
    order = create(client, headers, order_body(world))
    client.delete(f"/api/v1/products/{world.chips['id']}", headers=headers)
    assert code(confirm(client, headers, order["id"])) == "PRODUCT_INACTIVE"


def test_confirmed_order_cannot_be_modified(client, headers, world):
    order = create(client, headers, order_body(world))
    confirm(client, headers, order["id"])
    oid, item = order["id"], order["items"][0]["id"]

    responses = [
        client.patch(f"{URL}{oid}", json={"notes": "changed"}, headers=headers),
        client.post(f"{URL}{oid}/items", json={"product_id": str(uuid4()), "quantity": "1"}, headers=headers),
        client.patch(f"{URL}{oid}/items/{item}", json={"quantity": "1"}, headers=headers),
        client.delete(f"{URL}{oid}/items/{item}", headers=headers),
    ]
    assert [r.status_code for r in responses] == [409] * 4
    assert {code(r) for r in responses} == {"ORDER_NOT_EDITABLE"}


def test_confirm_other_tenants_order_is_404(client, headers, other_headers, world):
    order = create(client, headers, order_body(world))
    assert confirm(client, other_headers, order["id"]).status_code == 404
    assert confirm(client, headers, str(uuid4())).status_code == 404


# --- cancellation ----------------------------------------------------------------

def test_cancel_confirmed_order_releases_stock_and_reverses_credit(client, headers, world):
    order = create(client, headers, order_body(world, "10", "5"))
    confirm(client, headers, order["id"])

    response = client.post(f"{URL}{order['id']}/cancel", json={"reason": "Shop closed"}, headers=headers)
    assert response.status_code == 200
    assert response.json()["status"] == "CANCELLED"

    assert stock_of(client, headers, world.cola["id"]) == ("100.000", "0.000")
    assert stock_of(client, headers, world.chips["id"]) == ("50.000", "0.000")
    assert sorted(t for t, _, _ in movements(client, headers, order["id"])) == [
        "RELEASED", "RELEASED", "RESERVED", "RESERVED"]
    assert ledger(client, headers, world.retailer["id"]) == [
        ("CREDIT", "450.00"), ("ADJUSTMENT", "-450.00")]
    assert balance_of(client, headers, world.retailer["id"]) == "0.00"


def test_cancel_received_order_has_no_side_effects(client, headers, world):
    order = create(client, headers, order_body(world))
    response = client.post(f"{URL}{order['id']}/cancel", headers=headers)
    assert response.json()["status"] == "CANCELLED"
    assert movements(client, headers, order["id"]) == []
    assert ledger(client, headers, world.retailer["id"]) == []


def test_cancel_twice_rejected(client, headers, world):
    order = create(client, headers, order_body(world))
    confirm(client, headers, order["id"])
    client.post(f"{URL}{order['id']}/cancel", headers=headers)

    response = client.post(f"{URL}{order['id']}/cancel", headers=headers)
    assert response.status_code == 409
    assert code(response) == "INVALID_STATUS_TRANSITION"
    assert stock_of(client, headers, world.cola["id"]) == ("100.000", "0.000")  # not released twice


# --- status transitions ------------------------------------------------------

def test_full_lifecycle_dispatch_moves_reserved_stock_out(client, headers, world):
    order = create(client, headers, order_body(world, "10", "5"))
    oid = order["id"]
    confirm(client, headers, oid)

    assert set_status(client, headers, oid, "PROCESSING").json()["status"] == "PROCESSING"
    assert set_status(client, headers, oid, "DISPATCHED").json()["status"] == "DISPATCHED"
    assert stock_of(client, headers, world.cola["id"]) == ("90.000", "0.000")
    assert sorted(t for t, _, _ in movements(client, headers, oid)) == [
        "RESERVED", "RESERVED", "STOCK_OUT", "STOCK_OUT"]

    assert set_status(client, headers, oid, "DELIVERED").json()["status"] == "DELIVERED"


def test_clarification_round_trip(client, headers, world):
    order = create(client, headers, order_body(world))
    oid = order["id"]
    assert set_status(client, headers, oid, "NEEDS_CLARIFICATION").status_code == 200
    # Items stay editable while clarifying, but it can't be confirmed directly.
    assert client.patch(f"{URL}{oid}", json={"notes": "Asked about size"}, headers=headers).status_code == 200
    assert code(confirm(client, headers, oid)) == "INVALID_STATUS_TRANSITION"
    assert set_status(client, headers, oid, "RECEIVED").status_code == 200
    assert confirm(client, headers, oid).status_code == 200


@pytest.mark.parametrize(
    "path, target",
    [
        (["RECEIVED"], "PROCESSING"),
        (["RECEIVED"], "DISPATCHED"),
        (["RECEIVED"], "DELIVERED"),
        (["CONFIRMED"], "RECEIVED"),
        (["CONFIRMED", "DISPATCHED"], "PROCESSING"),
        (["CONFIRMED", "DISPATCHED", "DELIVERED"], "DISPATCHED"),
    ],
)
def test_invalid_transitions_rejected(client, headers, world, path, target):
    order = create(client, headers, order_body(world))
    oid = order["id"]
    for step in path:
        if step == "CONFIRMED":
            assert confirm(client, headers, oid).status_code == 200
        elif step != "RECEIVED":
            assert set_status(client, headers, oid, step).status_code == 200

    response = set_status(client, headers, oid, target)
    assert response.status_code == 409
    assert code(response) == "INVALID_STATUS_TRANSITION"


@pytest.mark.parametrize("target", ["CONFIRMED", "CANCELLED", "PENDING_APPROVAL", "REJECTED"])
def test_status_endpoint_refuses_side_effect_statuses(client, headers, world, target):
    order = create(client, headers, order_body(world))
    response = set_status(client, headers, order["id"], target)
    assert response.status_code == 422
    assert code(response) == "USE_DEDICATED_ENDPOINT"


def test_dispatched_or_delivered_order_cannot_be_cancelled(client, headers, world):
    order = create(client, headers, order_body(world))
    confirm(client, headers, order["id"])
    set_status(client, headers, order["id"], "DISPATCHED")
    assert code(client.post(f"{URL}{order['id']}/cancel", headers=headers)) == "INVALID_STATUS_TRANSITION"


def test_patch_cannot_change_status(client, headers, world):
    order = create(client, headers, order_body(world))
    response = client.patch(f"{URL}{order['id']}", json={"status": "DELIVERED"}, headers=headers)
    assert response.status_code == 422


# --- retrieval and filters ---------------------------------------------------

def test_get_order_includes_items(client, headers, world):
    order = create(client, headers, order_body(world))
    response = client.get(f"{URL}{order['id']}", headers=headers)
    assert response.status_code == 200
    assert response.json() == order


def test_get_other_tenants_order_is_404(client, headers, other_headers, world):
    order = create(client, headers, order_body(world))
    assert client.get(f"{URL}{order['id']}", headers=other_headers).status_code == 404
    assert client.get(f"{URL}{order['id']}/items", headers=other_headers).status_code == 404


def test_list_orders_pagination_and_filters(client, headers, other_headers, world):
    second_retailer = make_retailer(client, headers, phone="9111111111")
    o1 = create(client, headers, order_body(world))
    o2 = create(client, headers, order_body(world))
    o3 = create(client, headers, {"retailer_id": second_retailer["id"]})
    confirm(client, headers, o2["id"])
    create(client, other_headers, {"retailer_id": make_retailer(client, other_headers)["id"]})

    ids = lambda r: [o["id"] for o in r.json()]  # noqa: E731

    # Newest first, scoped to tenant.
    assert ids(client.get(URL, headers=headers)) == [o3["id"], o2["id"], o1["id"]]
    assert ids(client.get(URL, params={"skip": 1, "limit": 1}, headers=headers)) == [o2["id"]]
    assert ids(client.get(URL, params={"retailer_id": world.retailer["id"]}, headers=headers)) == [o2["id"], o1["id"]]
    assert ids(client.get(URL, params={"status": "CONFIRMED"}, headers=headers)) == [o2["id"]]

    now = datetime.now(timezone.utc)
    future = (now + timedelta(days=1)).isoformat()
    past = (now - timedelta(days=1)).isoformat()
    assert len(client.get(URL, params={"created_from": past, "created_to": future}, headers=headers).json()) == 3
    assert client.get(URL, params={"created_from": future}, headers=headers).json() == []
    assert client.get(URL, params={"status": "BOGUS"}, headers=headers).status_code == 422
